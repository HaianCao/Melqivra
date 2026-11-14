"""SQLite repository for immutable song-project revisions."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from agent_music.domain import (
    DocumentType,
    JsonObject,
    JsonValue,
    Project,
    ProjectId,
    ProjectIndex,
    Revision,
    RevisionId,
    RevisionSelection,
    UserId,
    new_identifier,
    validate_identifier,
)

SCHEMA_VERSION = 3


class RevisionConflictError(RuntimeError):
    """The caller edited a stale working revision."""


class CorruptRevisionError(RuntimeError):
    """Stored revision content no longer matches its checksum."""


class InvalidProjectCursorError(ValueError):
    """A project cursor is missing or does not belong to the tenant."""


class ProjectImportConflictError(RuntimeError):
    """An archive conflicts with existing durable project identifiers."""


class ProjectBusyError(RuntimeError):
    """A project cannot be deleted while an agent turn is active."""


@dataclass(frozen=True, slots=True)
class ProjectPage:
    """One stable tenant-scoped project page."""

    items: tuple[Project, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ProjectImportRevision:
    """One checksum-validated revision prepared for atomic import."""

    id: RevisionId
    document_type: DocumentType
    parent_revision_id: RevisionId | None
    payload: JsonObject
    actor: str
    reason: str
    created_at: float


@dataclass(frozen=True, slots=True)
class ProjectImportSelection:
    """Imported working and accepted pointers for one document family."""

    document_type: DocumentType
    working_revision_id: RevisionId
    accepted_revision_id: RevisionId | None


@dataclass(frozen=True, slots=True)
class ProjectImport:
    """Fully validated project history committed as one repository transaction."""

    project_id: ProjectId
    title: str
    created_at: float
    revisions: tuple[ProjectImportRevision, ...]
    selections: tuple[ProjectImportSelection, ...]


class ProjectRepository(Protocol):
    """Tenant-scoped authority for projects and immutable document revisions."""

    def close(self) -> None: ...

    def create_project(
        self,
        *,
        owner_id: UserId,
        title: str,
        project_id: ProjectId | None = None,
        created_at: float | None = None,
    ) -> Project: ...

    def get_project(self, *, owner_id: UserId, project_id: ProjectId) -> Project: ...

    def rename_project(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        title: str,
    ) -> Project: ...

    def delete_project(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        deleted_at: float | None = None,
    ) -> None: ...

    def list_projects(
        self,
        *,
        owner_id: UserId,
        limit: int,
        cursor: str | None = None,
    ) -> ProjectPage: ...

    def import_project(self, *, owner_id: UserId, project: ProjectImport) -> Project: ...

    def commit_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
        payload: Mapping[str, JsonValue],
        expected_working_revision_id: RevisionId | None,
        actor: str,
        reason: str,
        revision_id: RevisionId | None = None,
        created_at: float | None = None,
    ) -> Revision: ...

    def accept_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
        revision_id: RevisionId,
        expected_working_revision_id: RevisionId,
    ) -> ProjectIndex: ...

    def get_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        revision_id: RevisionId,
    ) -> Revision: ...

    def revision_payload(self, revision: Revision) -> JsonObject: ...

    def list_revisions(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
    ) -> tuple[Revision, ...]: ...

    def get_index(self, *, owner_id: UserId, project_id: ProjectId) -> ProjectIndex: ...


def canonical_json(payload: Mapping[str, JsonValue]) -> str:
    """Serialize a finite JSON object deterministically."""

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError("Revision payload must be an object")
    return encoded


def content_checksum(payload_json: str) -> str:
    """Return the revision content checksum."""

    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()


def validate_project_import(project: ProjectImport) -> None:
    """Validate a complete archive graph before any repository mutation."""

    validate_identifier(str(project.project_id))
    if not project.title.strip() or len(project.title.strip()) > 200:
        raise ValueError("Imported project title must contain 1 to 200 characters")
    if not math.isfinite(project.created_at) or project.created_at < 0:
        raise ValueError("Imported project timestamp is invalid")

    current: dict[DocumentType, RevisionId | None] = {kind: None for kind in DocumentType}
    known: dict[DocumentType, set[RevisionId]] = {kind: set() for kind in DocumentType}
    all_ids: set[RevisionId] = set()
    for revision in project.revisions:
        validate_identifier(str(revision.id))
        if revision.id in all_ids:
            raise ValueError("Imported revision IDs must be unique")
        all_ids.add(revision.id)
        if revision.parent_revision_id != current[revision.document_type]:
            raise ValueError("Imported revision ancestry is not linear")
        if not revision.actor.strip() or not revision.reason.strip():
            raise ValueError("Imported revision actor and reason are required")
        if not math.isfinite(revision.created_at) or revision.created_at < 0:
            raise ValueError("Imported revision timestamp is invalid")
        canonical_json(revision.payload)
        known[revision.document_type].add(revision.id)
        current[revision.document_type] = revision.id

    selection_types: set[DocumentType] = set()
    for selection in project.selections:
        if selection.document_type in selection_types:
            raise ValueError("Imported document selections must be unique")
        selection_types.add(selection.document_type)
        if selection.working_revision_id != current[selection.document_type]:
            raise ValueError("Imported working revision does not match history")
        if selection.accepted_revision_id is not None and (
            selection.accepted_revision_id not in known[selection.document_type]
        ):
            raise ValueError("Imported accepted revision is unavailable")
    populated_types = {kind for kind, revision_id in current.items() if revision_id is not None}
    if selection_types != populated_types:
        raise ValueError("Imported selections do not cover every document history")


class SqliteProjectRepository:
    """Tenant-scoped project and immutable revision repository."""

    def __init__(self, database_path: Path) -> None:
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            database_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._initialize()
        except BaseException:
            self._connection.close()
            raise

    def _initialize(self) -> None:
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"Unsupported project schema version: {version}")
            if version == 0:
                self._apply_v1()
                version = 1
            if version == 1:
                self._apply_v2()
                version = 2
            if version == 2:
                self._apply_v3()

    def _apply_v1(self) -> None:
        self._connection.executescript(
            """
            BEGIN IMMEDIATE;
            CREATE TABLE projects (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE revisions (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                document_type TEXT NOT NULL,
                parent_revision_id TEXT REFERENCES revisions(id),
                payload_json TEXT NOT NULL,
                actor TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE project_index (
                project_id TEXT NOT NULL REFERENCES projects(id),
                document_type TEXT NOT NULL,
                working_revision_id TEXT REFERENCES revisions(id),
                accepted_revision_id TEXT REFERENCES revisions(id),
                PRIMARY KEY(project_id, document_type)
            );
            CREATE INDEX ix_revisions_project_type_created
                ON revisions(project_id, document_type, created_at);
            PRAGMA user_version = 1;
            COMMIT;
            """
        )

    def _apply_v2(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            self._connection.execute(
                "ALTER TABLE revisions ADD COLUMN reason TEXT NOT NULL DEFAULT 'migrated'"
            )
            self._connection.execute(
                "ALTER TABLE revisions ADD COLUMN checksum TEXT NOT NULL DEFAULT ''"
            )
            rows = self._connection.execute("SELECT id, payload_json FROM revisions").fetchall()
            for row in rows:
                self._connection.execute(
                    "UPDATE revisions SET checksum = ? WHERE id = ?",
                    (content_checksum(str(row["payload_json"])), str(row["id"])),
                )
            self._connection.execute(
                """
                CREATE TRIGGER immutable_revisions_update
                BEFORE UPDATE ON revisions
                BEGIN
                    SELECT RAISE(ABORT, 'revisions are immutable');
                END
                """
            )
            self._connection.execute(
                """
                CREATE TRIGGER immutable_revisions_delete
                BEFORE DELETE ON revisions
                BEGIN
                    SELECT RAISE(ABORT, 'revisions are immutable');
                END
                """
            )
            self._connection.execute("PRAGMA user_version = 2")
            self._connection.execute("COMMIT")
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise

    def _apply_v3(self) -> None:
        self._connection.executescript(
            """
            BEGIN IMMEDIATE;
            ALTER TABLE projects ADD COLUMN deleted_at REAL;
            CREATE INDEX ix_projects_owner_active_created
                ON projects(owner_id, deleted_at, created_at, id);
            PRAGMA user_version = 3;
            COMMIT;
            """
        )

    def close(self) -> None:
        """Close the repository connection."""

        with self._lock:
            self._connection.close()

    def create_project(
        self,
        *,
        owner_id: UserId,
        title: str,
        project_id: ProjectId | None = None,
        created_at: float | None = None,
    ) -> Project:
        """Create a tenant-owned project root."""

        validate_identifier(str(owner_id))
        normalized_title = validated_project_title(title)
        resolved_id = project_id or ProjectId(new_identifier("prj"))
        validate_identifier(str(resolved_id))
        timestamp = time.time() if created_at is None else created_at
        with self._lock:
            self._connection.execute(
                "INSERT INTO projects(id, owner_id, title, created_at) VALUES (?, ?, ?, ?)",
                (str(resolved_id), str(owner_id), normalized_title, timestamp),
            )
        return Project(resolved_id, owner_id, normalized_title, timestamp)

    def get_project(self, *, owner_id: UserId, project_id: ProjectId) -> Project:
        """Return an owned project without leaking cross-tenant existence."""

        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM projects
                WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
                """,
                (str(project_id), str(owner_id)),
            ).fetchone()
        if row is None:
            raise KeyError(str(project_id))
        return self._row_to_project(row)

    def rename_project(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        title: str,
    ) -> Project:
        """Rename one active tenant-owned project without changing its identity."""

        normalized_title = validated_project_title(title)
        with self._lock:
            cursor = self._connection.execute(
                """
                UPDATE projects SET title = ?
                WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
                """,
                (normalized_title, str(project_id), str(owner_id)),
            )
        if cursor.rowcount != 1:
            raise KeyError(str(project_id))
        return self.get_project(owner_id=owner_id, project_id=project_id)

    def delete_project(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        deleted_at: float | None = None,
    ) -> None:
        """Tombstone a project while preserving immutable audit and revision records."""

        timestamp = time.time() if deleted_at is None else deleted_at
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Project deletion timestamp is invalid")
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                project = self._connection.execute(
                    """
                    SELECT 1 FROM projects
                    WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
                    """,
                    (str(project_id), str(owner_id)),
                ).fetchone()
                if project is None:
                    raise KeyError(str(project_id))
                chat_table = self._connection.execute(
                    """
                    SELECT 1 FROM sqlite_master
                    WHERE type = 'table' AND name = 'chat_conversations'
                    """
                ).fetchone()
                if chat_table is not None:
                    active_turn = self._connection.execute(
                        """
                        SELECT 1 FROM chat_conversations
                        WHERE project_id = ? AND owner_id = ? AND active_turn_id IS NOT NULL
                        """,
                        (str(project_id), str(owner_id)),
                    ).fetchone()
                    if active_turn is not None:
                        raise ProjectBusyError("Stop the active agent response before deletion")
                self._connection.execute(
                    """
                    UPDATE projects SET deleted_at = ?
                    WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
                    """,
                    (timestamp, str(project_id), str(owner_id)),
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise

    def list_projects(
        self,
        *,
        owner_id: UserId,
        limit: int,
        cursor: str | None = None,
    ) -> ProjectPage:
        """List a stable project page without accepting another tenant's cursor."""

        validate_identifier(str(owner_id))
        if limit < 1 or limit > 100:
            raise ValueError("Project page limit must be between 1 and 100")
        after_created_at = -1.0
        after_id = ""
        with self._lock:
            if cursor is not None:
                cursor_row = self._connection.execute(
                    """
                    SELECT created_at, id FROM projects
                    WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
                    """,
                    (cursor, str(owner_id)),
                ).fetchone()
                if cursor_row is None:
                    raise InvalidProjectCursorError("Project cursor is invalid")
                after_created_at = float(cursor_row["created_at"])
                after_id = str(cursor_row["id"])
            rows = self._connection.execute(
                """
                SELECT * FROM projects
                WHERE owner_id = ? AND deleted_at IS NULL AND (
                    created_at > ? OR (created_at = ? AND id > ?)
                )
                ORDER BY created_at ASC, id ASC
                LIMIT ?
                """,
                (
                    str(owner_id),
                    after_created_at,
                    after_created_at,
                    after_id,
                    limit + 1,
                ),
            ).fetchall()
        page_rows = rows[:limit]
        next_cursor = str(page_rows[-1]["id"]) if len(rows) > limit else None
        return ProjectPage(tuple(self._row_to_project(row) for row in page_rows), next_cursor)

    def import_project(self, *, owner_id: UserId, project: ProjectImport) -> Project:
        """Commit a validated archive atomically without exposing partial history."""

        validate_identifier(str(owner_id))
        validate_project_import(project)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    "INSERT INTO projects(id, owner_id, title, created_at) VALUES (?, ?, ?, ?)",
                    (
                        str(project.project_id),
                        str(owner_id),
                        project.title.strip(),
                        project.created_at,
                    ),
                )
                for revision in project.revisions:
                    payload_json = canonical_json(revision.payload)
                    self._connection.execute(
                        """
                        INSERT INTO revisions(
                            id, project_id, document_type, parent_revision_id,
                            payload_json, actor, created_at, reason, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(revision.id),
                            str(project.project_id),
                            revision.document_type.value,
                            (
                                str(revision.parent_revision_id)
                                if revision.parent_revision_id is not None
                                else None
                            ),
                            payload_json,
                            revision.actor.strip(),
                            revision.created_at,
                            revision.reason.strip(),
                            content_checksum(payload_json),
                        ),
                    )
                for selection in project.selections:
                    self._connection.execute(
                        """
                        INSERT INTO project_index(
                            project_id, document_type,
                            working_revision_id, accepted_revision_id
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            str(project.project_id),
                            selection.document_type.value,
                            str(selection.working_revision_id),
                            (
                                str(selection.accepted_revision_id)
                                if selection.accepted_revision_id is not None
                                else None
                            ),
                        ),
                    )
                self._connection.execute("COMMIT")
            except sqlite3.IntegrityError as error:
                self._connection.execute("ROLLBACK")
                raise ProjectImportConflictError(
                    "Project archive conflicts with stored data"
                ) from error
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self.get_project(owner_id=owner_id, project_id=project.project_id)

    def commit_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
        payload: Mapping[str, JsonValue],
        expected_working_revision_id: RevisionId | None,
        actor: str,
        reason: str,
        revision_id: RevisionId | None = None,
        created_at: float | None = None,
    ) -> Revision:
        """Append a revision if the caller's working pointer is current."""

        self.get_project(owner_id=owner_id, project_id=project_id)
        if not actor.strip() or not reason.strip():
            raise ValueError("Revision actor and reason are required")
        payload_json = canonical_json(payload)
        checksum = content_checksum(payload_json)
        resolved_id = revision_id or RevisionId(new_identifier("rev"))
        validate_identifier(str(resolved_id))
        timestamp = time.time() if created_at is None else created_at

        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    """
                    SELECT working_revision_id FROM project_index
                    WHERE project_id = ? AND document_type = ?
                    """,
                    (str(project_id), document_type.value),
                ).fetchone()
                current = (
                    RevisionId(str(row["working_revision_id"]))
                    if row is not None and row["working_revision_id"] is not None
                    else None
                )
                if current != expected_working_revision_id:
                    raise RevisionConflictError(
                        f"Working revision changed: expected {expected_working_revision_id}, "
                        f"found {current}"
                    )
                self._connection.execute(
                    """
                    INSERT INTO revisions(
                        id, project_id, document_type, parent_revision_id,
                        payload_json, actor, created_at, reason, checksum
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(resolved_id),
                        str(project_id),
                        document_type.value,
                        str(current) if current else None,
                        payload_json,
                        actor.strip(),
                        timestamp,
                        reason.strip(),
                        checksum,
                    ),
                )
                self._connection.execute(
                    """
                    INSERT INTO project_index(
                        project_id, document_type, working_revision_id, accepted_revision_id
                    ) VALUES (?, ?, ?, NULL)
                    ON CONFLICT(project_id, document_type) DO UPDATE SET
                        working_revision_id = excluded.working_revision_id
                    """,
                    (str(project_id), document_type.value, str(resolved_id)),
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self.get_revision(
            owner_id=owner_id,
            project_id=project_id,
            revision_id=resolved_id,
        )

    def accept_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
        revision_id: RevisionId,
        expected_working_revision_id: RevisionId,
    ) -> ProjectIndex:
        """Move only the accepted pointer after an optimistic working check."""

        self.get_project(owner_id=owner_id, project_id=project_id)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    """
                    SELECT working_revision_id FROM project_index
                    WHERE project_id = ? AND document_type = ?
                    """,
                    (str(project_id), document_type.value),
                ).fetchone()
                current = str(row["working_revision_id"]) if row else None
                if current != str(expected_working_revision_id):
                    raise RevisionConflictError("Working revision changed before acceptance")
                target = self._connection.execute(
                    """
                    SELECT 1 FROM revisions
                    WHERE id = ? AND project_id = ? AND document_type = ?
                    """,
                    (str(revision_id), str(project_id), document_type.value),
                ).fetchone()
                if target is None:
                    raise KeyError(str(revision_id))
                self._connection.execute(
                    """
                    UPDATE project_index SET accepted_revision_id = ?
                    WHERE project_id = ? AND document_type = ?
                    """,
                    (str(revision_id), str(project_id), document_type.value),
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self.get_index(owner_id=owner_id, project_id=project_id)

    def get_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        revision_id: RevisionId,
    ) -> Revision:
        """Load and checksum-verify one tenant-owned revision."""

        self.get_project(owner_id=owner_id, project_id=project_id)
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM revisions WHERE id = ? AND project_id = ?",
                (str(revision_id), str(project_id)),
            ).fetchone()
        if row is None:
            raise KeyError(str(revision_id))
        revision = self._row_to_revision(row)
        if content_checksum(revision.payload_json) != revision.checksum:
            raise CorruptRevisionError(str(revision.id))
        return revision

    def revision_payload(self, revision: Revision) -> JsonObject:
        """Decode a verified revision to a fresh mutable object."""

        if content_checksum(revision.payload_json) != revision.checksum:
            raise CorruptRevisionError(str(revision.id))
        payload = json.loads(revision.payload_json)
        if not isinstance(payload, dict):
            raise CorruptRevisionError(str(revision.id))
        return cast(JsonObject, payload)

    def list_revisions(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
    ) -> tuple[Revision, ...]:
        """List one document lineage in creation order."""

        self.get_project(owner_id=owner_id, project_id=project_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM revisions
                WHERE project_id = ? AND document_type = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (str(project_id), document_type.value),
            ).fetchall()
        revisions = tuple(self._row_to_revision(row) for row in rows)
        for revision in revisions:
            if content_checksum(revision.payload_json) != revision.checksum:
                raise CorruptRevisionError(str(revision.id))
        return revisions

    def get_index(self, *, owner_id: UserId, project_id: ProjectId) -> ProjectIndex:
        """Return working and accepted pointers for every document family."""

        self.get_project(owner_id=owner_id, project_id=project_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM project_index
                WHERE project_id = ? ORDER BY document_type
                """,
                (str(project_id),),
            ).fetchall()
        selections = tuple(
            RevisionSelection(
                document_type=DocumentType(str(row["document_type"])),
                working_revision_id=(
                    RevisionId(str(row["working_revision_id"]))
                    if row["working_revision_id"] is not None
                    else None
                ),
                accepted_revision_id=(
                    RevisionId(str(row["accepted_revision_id"]))
                    if row["accepted_revision_id"] is not None
                    else None
                ),
            )
            for row in rows
        )
        return ProjectIndex(project_id=project_id, selections=selections)

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(
            id=ProjectId(str(row["id"])),
            owner_id=UserId(str(row["owner_id"])),
            title=str(row["title"]),
            created_at=float(row["created_at"]),
        )

    @staticmethod
    def _row_to_revision(row: sqlite3.Row) -> Revision:
        return Revision(
            id=RevisionId(str(row["id"])),
            project_id=ProjectId(str(row["project_id"])),
            document_type=DocumentType(str(row["document_type"])),
            parent_revision_id=(
                RevisionId(str(row["parent_revision_id"]))
                if row["parent_revision_id"] is not None
                else None
            ),
            payload_json=str(row["payload_json"]),
            checksum=str(row["checksum"]),
            actor=str(row["actor"]),
            reason=str(row["reason"]),
            created_at=float(row["created_at"]),
        )


def validated_project_title(title: str) -> str:
    normalized = title.strip()
    if not normalized or len(normalized) > 200:
        raise ValueError("Project title must contain 1 to 200 characters")
    return normalized
