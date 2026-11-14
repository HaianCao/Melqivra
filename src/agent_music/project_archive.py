"""Deterministic, bounded project archive export and atomic import."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO, cast

from agent_music.domain import DocumentType, JsonObject, JsonValue, ProjectId, RevisionId, UserId
from agent_music.project_repository import (
    ProjectImport,
    ProjectImportRevision,
    ProjectImportSelection,
    ProjectRepository,
    canonical_json,
    content_checksum,
    validate_project_import,
)

ARCHIVE_VERSION = 1
MANIFEST_NAME = "project.json"
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_REVISIONS = 10_000


class InvalidProjectArchiveError(ValueError):
    """An imported archive violates the portable project contract."""


def export_project_archive(
    repository: ProjectRepository,
    *,
    owner_id: UserId,
    project_id: ProjectId,
    destination: Path,
) -> None:
    """Export project metadata and immutable history to a deterministic ZIP."""

    project = repository.get_project(owner_id=owner_id, project_id=project_id)
    index = repository.get_index(owner_id=owner_id, project_id=project_id)
    revisions: list[JsonObject] = []
    for document_type in DocumentType:
        for revision in repository.list_revisions(
            owner_id=owner_id, project_id=project_id, document_type=document_type
        ):
            revisions.append(
                {
                    "id": str(revision.id),
                    "document_type": revision.document_type.value,
                    "parent_revision_id": (
                        str(revision.parent_revision_id) if revision.parent_revision_id else None
                    ),
                    "payload_json": revision.payload_json,
                    "checksum": revision.checksum,
                    "actor": revision.actor,
                    "reason": revision.reason,
                    "created_at": revision.created_at,
                }
            )
    selections: list[JsonObject] = [
        {
            "document_type": selection.document_type.value,
            "working_revision_id": (
                str(selection.working_revision_id) if selection.working_revision_id else None
            ),
            "accepted_revision_id": (
                str(selection.accepted_revision_id) if selection.accepted_revision_id else None
            ),
        }
        for selection in index.selections
    ]
    manifest: JsonObject = {
        "archive_version": ARCHIVE_VERSION,
        "project": {
            "id": str(project.id),
            "title": project.title,
            "created_at": project.created_at,
        },
        "revisions": cast(list[JsonValue], revisions),
        "selections": cast(list[JsonValue], selections),
    }
    payload = canonical_json(manifest).encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as archive:
        info = zipfile.ZipInfo(MANIFEST_NAME, date_time=(1980, 1, 1, 0, 0, 0))
        info.external_attr = 0o600 << 16
        archive.writestr(info, payload)


def import_project_archive(
    repository: ProjectRepository,
    *,
    owner_id: UserId,
    source: Path,
) -> ProjectId:
    """Import a bounded archive file in one repository transaction."""

    try:
        with source.open("rb") as stream:
            return import_project_archive_stream(repository, owner_id=owner_id, source=stream)
    except OSError as error:
        raise InvalidProjectArchiveError("Unreadable project archive") from error


def import_project_archive_bytes(
    repository: ProjectRepository,
    *,
    owner_id: UserId,
    source: bytes,
) -> ProjectId:
    """Import a bounded archive payload without creating a temporary file."""

    return import_project_archive_stream(
        repository,
        owner_id=owner_id,
        source=io.BytesIO(source),
    )


def import_project_archive_stream(
    repository: ProjectRepository,
    *,
    owner_id: UserId,
    source: BinaryIO,
) -> ProjectId:
    """Parse and validate a portable archive completely before durable mutation."""

    raw_archive = source.read(MAX_ARCHIVE_BYTES + 1)
    if len(raw_archive) > MAX_ARCHIVE_BYTES:
        raise InvalidProjectArchiveError("Project archive is too large")
    project = _parse_project_archive(raw_archive)
    repository.import_project(owner_id=owner_id, project=project)
    return project.project_id


def _parse_project_archive(raw_archive: bytes) -> ProjectImport:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_archive), "r") as archive:
            entries = archive.infolist()
            if len(entries) != 1 or entries[0].filename != MANIFEST_NAME:
                raise InvalidProjectArchiveError("Archive contains unexpected entries")
            manifest_info = entries[0]
            if manifest_info.is_dir() or manifest_info.flag_bits & 0x1:
                raise InvalidProjectArchiveError("Archive manifest is invalid")
            if manifest_info.file_size > MAX_MANIFEST_BYTES:
                raise InvalidProjectArchiveError("Archive manifest is too large")
            raw_manifest = archive.read(manifest_info)
        value = json.loads(raw_manifest, parse_constant=_reject_json_constant)
    except InvalidProjectArchiveError:
        raise
    except (UnicodeDecodeError, zipfile.BadZipFile, json.JSONDecodeError, RuntimeError) as error:
        raise InvalidProjectArchiveError("Unreadable project archive") from error

    try:
        manifest = _exact_object(
            value,
            "archive",
            {"archive_version", "project", "revisions", "selections"},
        )
        if manifest["archive_version"] != ARCHIVE_VERSION:
            raise InvalidProjectArchiveError("Unsupported project archive")
        project_data = _exact_object(
            manifest["project"],
            "project",
            {"id", "title", "created_at"},
        )
        revisions_value = manifest["revisions"]
        if not isinstance(revisions_value, list):
            raise InvalidProjectArchiveError("revisions must be a list")
        if len(revisions_value) > MAX_REVISIONS:
            raise InvalidProjectArchiveError("Archive contains too many revisions")
        revisions = tuple(_parse_revision(item) for item in revisions_value)
        selections_value = manifest["selections"]
        if not isinstance(selections_value, list):
            raise InvalidProjectArchiveError("selections must be a list")
        selections = tuple(_parse_selection(item) for item in selections_value)
        project = ProjectImport(
            project_id=ProjectId(_string(project_data["id"], "project.id")),
            title=_string(project_data["title"], "project.title"),
            created_at=_number(project_data["created_at"], "project.created_at"),
            revisions=revisions,
            selections=selections,
        )
        validate_project_import(project)
    except InvalidProjectArchiveError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidProjectArchiveError("Project archive content is invalid") from error
    return project


def _parse_revision(value: JsonValue) -> ProjectImportRevision:
    revision = _exact_object(
        value,
        "revision",
        {
            "id",
            "document_type",
            "parent_revision_id",
            "payload_json",
            "checksum",
            "actor",
            "reason",
            "created_at",
        },
    )
    payload_json = _string(revision["payload_json"], "payload_json")
    if content_checksum(payload_json) != _string(revision["checksum"], "checksum"):
        raise InvalidProjectArchiveError("Revision checksum mismatch")
    try:
        payload = json.loads(payload_json, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as error:
        raise InvalidProjectArchiveError("Revision payload is invalid") from error
    if not isinstance(payload, dict):
        raise InvalidProjectArchiveError("Revision payload must be an object")
    typed_payload = cast(JsonObject, payload)
    if canonical_json(typed_payload) != payload_json:
        raise InvalidProjectArchiveError("Revision payload is not canonical")
    parent_value = revision["parent_revision_id"]
    parent = (
        None if parent_value is None else RevisionId(_string(parent_value, "parent_revision_id"))
    )
    return ProjectImportRevision(
        id=RevisionId(_string(revision["id"], "revision.id")),
        document_type=DocumentType(_string(revision["document_type"], "document_type")),
        parent_revision_id=parent,
        payload=typed_payload,
        actor=_string(revision["actor"], "actor"),
        reason=_string(revision["reason"], "reason"),
        created_at=_number(revision["created_at"], "created_at"),
    )


def _parse_selection(value: JsonValue) -> ProjectImportSelection:
    selection = _exact_object(
        value,
        "selection",
        {"document_type", "working_revision_id", "accepted_revision_id"},
    )
    accepted_value = selection["accepted_revision_id"]
    return ProjectImportSelection(
        document_type=DocumentType(_string(selection["document_type"], "selection.document_type")),
        working_revision_id=RevisionId(
            _string(selection["working_revision_id"], "working_revision_id")
        ),
        accepted_revision_id=(
            None
            if accepted_value is None
            else RevisionId(_string(accepted_value, "accepted_revision_id"))
        ),
    )


def _exact_object(
    value: object,
    name: str,
    fields: set[str],
) -> Mapping[str, JsonValue]:
    if not isinstance(value, dict) or set(value) != fields:
        raise InvalidProjectArchiveError(f"{name} fields are invalid")
    return cast(Mapping[str, JsonValue], value)


def _string(value: JsonValue, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidProjectArchiveError(f"{name} must be a non-empty string")
    return value


def _number(value: JsonValue, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidProjectArchiveError(f"{name} must be a number")
    return float(value)


def _reject_json_constant(value: str) -> JsonValue:
    raise InvalidProjectArchiveError(f"Non-finite JSON value is invalid: {value}")
