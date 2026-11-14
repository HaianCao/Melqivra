"""Durable tenant-scoped chat turns and replayable studio events."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, cast

from agent_music.domain import JsonObject, JsonValue, ProjectId, UserId, new_identifier
from agent_music.project_repository import canonical_json


class ChatRole(StrEnum):
    """Immutable participant roles stored in conversation history."""

    USER = "user"
    ASSISTANT = "assistant"


class ChatEventKind(StrEnum):
    """Stable browser card families for the studio conversation stream."""

    USER_MESSAGE = "user_message"
    TEXT_DELTA = "text_delta"
    TEXT = "text"
    PROPOSAL = "proposal"
    DIFF = "diff"
    APPROVAL = "approval"
    RESULT = "result"
    WARNING = "warning"
    ERROR = "error"
    RECOVERY = "recovery"


class ActiveChatTurnError(RuntimeError):
    """A different turn already owns the conversation execution lease."""


class ChatMessageConflictError(RuntimeError):
    """A client message ID was reused with different content."""


class StaleChatLeaseError(RuntimeError):
    """A worker tried to append after losing its conversation lease."""


class InvalidChatCursorError(ValueError):
    """A replay cursor is malformed or outside the supported range."""


@dataclass(frozen=True, slots=True)
class ChatConversation:
    """One durable project conversation; it never replaces project state."""

    id: str
    owner_id: UserId
    project_id: ProjectId
    active_turn_id: str | None
    cancel_requested: bool
    last_event_sequence: int
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class ChatTurn:
    """One immutable user or assistant utterance."""

    id: str
    conversation_id: str
    sequence: int
    role: ChatRole
    content: str
    client_message_id: str | None
    created_at: float


@dataclass(frozen=True, slots=True)
class ChatEvent:
    """One ordered, replayable browser event."""

    conversation_id: str
    sequence: int
    turn_id: str
    event_type: ChatEventKind
    payload: JsonObject
    created_at: float


@dataclass(frozen=True, slots=True)
class ChatEventPage:
    """One stable page from a conversation event cursor."""

    items: tuple[ChatEvent, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ChatTurnClaim:
    """Idempotent user-turn append and its fenced execution ownership."""

    conversation: ChatConversation
    turn: ChatTurn
    lease_token: str | None
    created: bool


class ChatRepository(Protocol):
    """Durable conversation history and event replay authority."""

    def close(self) -> None: ...

    def get_or_create_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation: ...

    def get_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation: ...

    def begin_user_turn(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        content: str,
        client_message_id: str,
        lease_seconds: float,
    ) -> ChatTurnClaim: ...

    def list_turns(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> tuple[ChatTurn, ...]: ...

    def append_event(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
        event_type: ChatEventKind,
        payload: Mapping[str, JsonValue],
        lease_seconds: float,
        assistant_content: str | None = None,
    ) -> ChatEvent: ...

    def finish_turn(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
    ) -> ChatConversation: ...

    def request_cancel(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> ChatConversation: ...

    def is_cancel_requested(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> bool: ...

    def recover_expired(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatEvent | None: ...

    def list_events(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        after_sequence: int,
        limit: int,
    ) -> ChatEventPage: ...


class SqliteChatRepository:
    """SQLite conversation store sharing the project authority database."""

    def __init__(
        self,
        database_path: Path,
        *,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._wall_clock = wall_clock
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
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_conversations (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    project_id TEXT NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE,
                    next_turn_sequence INTEGER NOT NULL DEFAULT 1 CHECK(next_turn_sequence > 0),
                    next_event_sequence INTEGER NOT NULL DEFAULT 1 CHECK(next_event_sequence > 0),
                    active_turn_id TEXT,
                    active_lease_token TEXT,
                    active_lease_expires_at REAL,
                    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0, 1)),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_turns (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES chat_conversations(id)
                        ON DELETE CASCADE,
                    sequence INTEGER NOT NULL CHECK(sequence > 0),
                    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    client_message_id TEXT,
                    created_at REAL NOT NULL,
                    UNIQUE(conversation_id, sequence),
                    UNIQUE(conversation_id, client_message_id)
                );
                CREATE TABLE IF NOT EXISTS chat_events (
                    conversation_id TEXT NOT NULL REFERENCES chat_conversations(id)
                        ON DELETE CASCADE,
                    sequence INTEGER NOT NULL CHECK(sequence > 0),
                    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(conversation_id, sequence)
                );
                CREATE INDEX IF NOT EXISTS ix_chat_turns_conversation_created
                    ON chat_turns(conversation_id, sequence);
                CREATE INDEX IF NOT EXISTS ix_chat_events_conversation_created
                    ON chat_events(conversation_id, sequence);
                CREATE TRIGGER IF NOT EXISTS immutable_chat_turns_update
                BEFORE UPDATE ON chat_turns
                BEGIN
                    SELECT RAISE(ABORT, 'chat turns are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS immutable_chat_turns_delete
                BEFORE DELETE ON chat_turns
                BEGIN
                    SELECT RAISE(ABORT, 'chat turns are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS immutable_chat_events_update
                BEFORE UPDATE ON chat_events
                BEGIN
                    SELECT RAISE(ABORT, 'chat events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS immutable_chat_events_delete
                BEFORE DELETE ON chat_events
                BEGIN
                    SELECT RAISE(ABORT, 'chat events are immutable');
                END;
                """
            )

    def close(self) -> None:
        """Close the repository connection."""

        with self._lock:
            self._connection.close()

    def get_or_create_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation:
        """Return the project's single durable conversation."""

        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_project(owner_id=owner_id, project_id=project_id)
                row = self._conversation_row(owner_id=owner_id, project_id=project_id)
                if row is None:
                    conversation_id = new_identifier("cnv")
                    self._connection.execute(
                        """
                        INSERT INTO chat_conversations(
                            id, owner_id, project_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            conversation_id,
                            str(owner_id),
                            str(project_id),
                            timestamp,
                            timestamp,
                        ),
                    )
                    row = self._conversation_row(owner_id=owner_id, project_id=project_id)
                    assert row is not None
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self._row_to_conversation(row)

    def get_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation:
        """Load an owned conversation without cross-tenant disclosure."""

        with self._lock:
            row = self._conversation_row(owner_id=owner_id, project_id=project_id)
        if row is None:
            raise KeyError(str(project_id))
        return self._row_to_conversation(row)

    def begin_user_turn(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        content: str,
        client_message_id: str,
        lease_seconds: float,
    ) -> ChatTurnClaim:
        """Atomically append an idempotent user turn and claim execution."""

        _validate_message(content, client_message_id, lease_seconds)
        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
                row = self._recover_if_expired(row, timestamp)
                existing = self._connection.execute(
                    """
                    SELECT * FROM chat_turns
                    WHERE conversation_id = ? AND client_message_id = ?
                    """,
                    (str(row["id"]), client_message_id),
                ).fetchone()
                if existing is not None:
                    if str(existing["content"]) != content:
                        raise ChatMessageConflictError(
                            "Client message ID was reused with different content"
                        )
                    self._connection.execute("COMMIT")
                    return ChatTurnClaim(
                        self._row_to_conversation(row),
                        self._row_to_turn(existing),
                        None,
                        False,
                    )
                if row["active_turn_id"] is not None:
                    raise ActiveChatTurnError("A conversation turn is already running")

                turn_id = new_identifier("turn")
                lease_token = new_identifier("lease")
                turn_sequence = int(row["next_turn_sequence"])
                event_sequence = int(row["next_event_sequence"])
                self._connection.execute(
                    """
                    INSERT INTO chat_turns(
                        id, conversation_id, sequence, role, content,
                        client_message_id, created_at
                    ) VALUES (?, ?, ?, 'user', ?, ?, ?)
                    """,
                    (
                        turn_id,
                        str(row["id"]),
                        turn_sequence,
                        content,
                        client_message_id,
                        timestamp,
                    ),
                )
                self._insert_event(
                    conversation_id=str(row["id"]),
                    sequence=event_sequence,
                    turn_id=turn_id,
                    event_type=ChatEventKind.USER_MESSAGE,
                    payload={"role": "user", "text": content},
                    created_at=timestamp,
                )
                self._connection.execute(
                    """
                    UPDATE chat_conversations
                    SET next_turn_sequence = ?, next_event_sequence = ?,
                        active_turn_id = ?, active_lease_token = ?,
                        active_lease_expires_at = ?, cancel_requested = 0,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        turn_sequence + 1,
                        event_sequence + 1,
                        turn_id,
                        lease_token,
                        timestamp + lease_seconds,
                        timestamp,
                        str(row["id"]),
                    ),
                )
                conversation_row = self._required_conversation_row(
                    owner_id=owner_id,
                    project_id=project_id,
                )
                turn_row = self._connection.execute(
                    "SELECT * FROM chat_turns WHERE id = ?",
                    (turn_id,),
                ).fetchone()
                assert turn_row is not None
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return ChatTurnClaim(
            self._row_to_conversation(conversation_row),
            self._row_to_turn(turn_row),
            lease_token,
            True,
        )

    def list_turns(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> tuple[ChatTurn, ...]:
        """Return immutable conversation text in stable order."""

        with self._lock:
            conversation = self._required_conversation_row(
                owner_id=owner_id,
                project_id=project_id,
            )
            rows = self._connection.execute(
                """
                SELECT * FROM chat_turns
                WHERE conversation_id = ? ORDER BY sequence
                """,
                (str(conversation["id"]),),
            ).fetchall()
        return tuple(self._row_to_turn(row) for row in rows)

    def append_event(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
        event_type: ChatEventKind,
        payload: Mapping[str, JsonValue],
        lease_seconds: float,
        assistant_content: str | None = None,
    ) -> ChatEvent:
        """Append one fenced agent event and optionally an assistant turn."""

        _validate_event(event_type, payload, lease_seconds, assistant_content)
        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
                self._require_lease(
                    row,
                    user_turn_id=user_turn_id,
                    lease_token=lease_token,
                    timestamp=timestamp,
                )
                event_turn_id = user_turn_id
                next_turn_sequence = int(row["next_turn_sequence"])
                if assistant_content is not None:
                    event_turn_id = new_identifier("turn")
                    self._connection.execute(
                        """
                        INSERT INTO chat_turns(
                            id, conversation_id, sequence, role, content,
                            client_message_id, created_at
                        ) VALUES (?, ?, ?, 'assistant', ?, NULL, ?)
                        """,
                        (
                            event_turn_id,
                            str(row["id"]),
                            next_turn_sequence,
                            assistant_content,
                            timestamp,
                        ),
                    )
                    next_turn_sequence += 1
                sequence = int(row["next_event_sequence"])
                self._insert_event(
                    conversation_id=str(row["id"]),
                    sequence=sequence,
                    turn_id=event_turn_id,
                    event_type=event_type,
                    payload=payload,
                    created_at=timestamp,
                )
                self._connection.execute(
                    """
                    UPDATE chat_conversations
                    SET next_turn_sequence = ?, next_event_sequence = ?,
                        active_lease_expires_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_turn_sequence,
                        sequence + 1,
                        timestamp + lease_seconds,
                        timestamp,
                        str(row["id"]),
                    ),
                )
                event_row = self._connection.execute(
                    """
                    SELECT * FROM chat_events
                    WHERE conversation_id = ? AND sequence = ?
                    """,
                    (str(row["id"]), sequence),
                ).fetchone()
                assert event_row is not None
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self._row_to_event(event_row)

    def finish_turn(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
    ) -> ChatConversation:
        """Release an exact execution lease after durable event publication."""

        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
                self._require_lease(
                    row,
                    user_turn_id=user_turn_id,
                    lease_token=lease_token,
                    timestamp=timestamp,
                )
                self._connection.execute(
                    """
                    UPDATE chat_conversations
                    SET active_turn_id = NULL, active_lease_token = NULL,
                        active_lease_expires_at = NULL, cancel_requested = 0,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (timestamp, str(row["id"])),
                )
                result = self._required_conversation_row(
                    owner_id=owner_id,
                    project_id=project_id,
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self._row_to_conversation(result)

    def request_cancel(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> ChatConversation:
        """Request cooperative cancellation for the exact active user turn."""

        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
                row = self._recover_if_expired(row, timestamp)
                if row["active_turn_id"] != user_turn_id:
                    raise KeyError(user_turn_id)
                self._connection.execute(
                    """
                    UPDATE chat_conversations
                    SET cancel_requested = 1, updated_at = ? WHERE id = ?
                    """,
                    (timestamp, str(row["id"])),
                )
                result = self._required_conversation_row(
                    owner_id=owner_id,
                    project_id=project_id,
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self._row_to_conversation(result)

    def is_cancel_requested(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> bool:
        """Return cancellation state only for the exact active turn."""

        with self._lock:
            row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
        return row["active_turn_id"] == user_turn_id and bool(row["cancel_requested"])

    def recover_expired(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatEvent | None:
        """Turn an expired in-flight response into one durable recovery card."""

        timestamp = self._wall_clock()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._required_conversation_row(owner_id=owner_id, project_id=project_id)
                active_turn_id = row["active_turn_id"]
                expires_at = row["active_lease_expires_at"]
                if active_turn_id is None or expires_at is None or float(expires_at) > timestamp:
                    self._connection.execute("COMMIT")
                    return None
                event = self._append_recovery(row, timestamp)
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return event

    def list_events(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        after_sequence: int,
        limit: int,
    ) -> ChatEventPage:
        """Replay tenant-scoped events after an exclusive sequence cursor."""

        _validate_cursor(after_sequence, limit)
        with self._lock:
            conversation = self._required_conversation_row(
                owner_id=owner_id,
                project_id=project_id,
            )
            rows = self._connection.execute(
                """
                SELECT * FROM chat_events
                WHERE conversation_id = ? AND sequence > ?
                ORDER BY sequence LIMIT ?
                """,
                (str(conversation["id"]), after_sequence, limit + 1),
            ).fetchall()
        page_rows = rows[:limit]
        next_cursor = str(page_rows[-1]["sequence"]) if len(rows) > limit else None
        return ChatEventPage(
            tuple(self._row_to_event(row) for row in page_rows),
            next_cursor,
        )

    def _recover_if_expired(self, row: sqlite3.Row, timestamp: float) -> sqlite3.Row:
        expires_at = row["active_lease_expires_at"]
        if row["active_turn_id"] is not None and (
            expires_at is None or float(expires_at) <= timestamp
        ):
            self._append_recovery(row, timestamp)
            return self._required_conversation_row(
                owner_id=UserId(str(row["owner_id"])),
                project_id=ProjectId(str(row["project_id"])),
            )
        return row

    def _append_recovery(self, row: sqlite3.Row, timestamp: float) -> ChatEvent:
        active_turn_id = str(row["active_turn_id"])
        sequence = int(row["next_event_sequence"])
        self._insert_event(
            conversation_id=str(row["id"]),
            sequence=sequence,
            turn_id=active_turn_id,
            event_type=ChatEventKind.RECOVERY,
            payload={
                "code": "response_interrupted",
                "message": (
                    "The prior response was interrupted. Durable project revisions remain "
                    "authoritative; resend the request to continue."
                ),
            },
            created_at=timestamp,
        )
        self._connection.execute(
            """
            UPDATE chat_conversations
            SET next_event_sequence = ?, active_turn_id = NULL,
                active_lease_token = NULL, active_lease_expires_at = NULL,
                cancel_requested = 0, updated_at = ?
            WHERE id = ?
            """,
            (sequence + 1, timestamp, str(row["id"])),
        )
        event_row = self._connection.execute(
            """
            SELECT * FROM chat_events
            WHERE conversation_id = ? AND sequence = ?
            """,
            (str(row["id"]), sequence),
        ).fetchone()
        assert event_row is not None
        return self._row_to_event(event_row)

    def _insert_event(
        self,
        *,
        conversation_id: str,
        sequence: int,
        turn_id: str,
        event_type: ChatEventKind,
        payload: Mapping[str, JsonValue],
        created_at: float,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO chat_events(
                conversation_id, sequence, turn_id, event_type,
                payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                conversation_id,
                sequence,
                turn_id,
                event_type.value,
                canonical_json(payload),
                created_at,
            ),
        )

    def _require_owned_project(self, *, owner_id: UserId, project_id: ProjectId) -> None:
        row = self._connection.execute(
            """
            SELECT 1 FROM projects
            WHERE id = ? AND owner_id = ? AND deleted_at IS NULL
            """,
            (str(project_id), str(owner_id)),
        ).fetchone()
        if row is None:
            raise KeyError(str(project_id))

    def _conversation_row(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> sqlite3.Row | None:
        row = self._connection.execute(
            """
            SELECT conversation.*
            FROM chat_conversations AS conversation
            JOIN projects AS project ON project.id = conversation.project_id
            WHERE conversation.project_id = ? AND conversation.owner_id = ?
              AND project.deleted_at IS NULL
            """,
            (str(project_id), str(owner_id)),
        ).fetchone()
        return cast(sqlite3.Row | None, row)

    def _required_conversation_row(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> sqlite3.Row:
        row = self._conversation_row(owner_id=owner_id, project_id=project_id)
        if row is None:
            raise KeyError(str(project_id))
        return row

    @staticmethod
    def _require_lease(
        row: sqlite3.Row,
        *,
        user_turn_id: str,
        lease_token: str,
        timestamp: float,
    ) -> None:
        expires_at = row["active_lease_expires_at"]
        if (
            row["active_turn_id"] != user_turn_id
            or row["active_lease_token"] != lease_token
            or expires_at is None
            or float(expires_at) <= timestamp
        ):
            raise StaleChatLeaseError("Conversation execution lease is stale")

    @staticmethod
    def _row_to_conversation(row: sqlite3.Row) -> ChatConversation:
        return ChatConversation(
            id=str(row["id"]),
            owner_id=UserId(str(row["owner_id"])),
            project_id=ProjectId(str(row["project_id"])),
            active_turn_id=(
                str(row["active_turn_id"]) if row["active_turn_id"] is not None else None
            ),
            cancel_requested=bool(row["cancel_requested"]),
            last_event_sequence=max(0, int(row["next_event_sequence"]) - 1),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _row_to_turn(row: sqlite3.Row) -> ChatTurn:
        return ChatTurn(
            id=str(row["id"]),
            conversation_id=str(row["conversation_id"]),
            sequence=int(row["sequence"]),
            role=ChatRole(str(row["role"])),
            content=str(row["content"]),
            client_message_id=(
                str(row["client_message_id"]) if row["client_message_id"] is not None else None
            ),
            created_at=float(row["created_at"]),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> ChatEvent:
        payload = json.loads(str(row["payload_json"]))
        if not isinstance(payload, dict):
            raise RuntimeError("Stored chat event payload is invalid")
        return ChatEvent(
            conversation_id=str(row["conversation_id"]),
            sequence=int(row["sequence"]),
            turn_id=str(row["turn_id"]),
            event_type=ChatEventKind(str(row["event_type"])),
            payload=cast(JsonObject, payload),
            created_at=float(row["created_at"]),
        )


def _validate_message(content: str, client_message_id: str, lease_seconds: float) -> None:
    if not content.strip() or len(content) > 8_000:
        raise ValueError("Chat message must contain 1 to 8000 characters")
    if not client_message_id or len(client_message_id) > 128:
        raise ValueError("Client message ID must contain 1 to 128 characters")
    if not math.isfinite(lease_seconds) or lease_seconds <= 0:
        raise ValueError("Chat lease duration must be positive")


def _validate_event(
    event_type: ChatEventKind,
    payload: Mapping[str, JsonValue],
    lease_seconds: float,
    assistant_content: str | None,
) -> None:
    if event_type is ChatEventKind.USER_MESSAGE:
        raise ValueError("User-message events are created with user turns")
    if len(canonical_json(payload).encode("utf-8")) > 65_536:
        raise ValueError("Chat event payload exceeds 65536 bytes")
    if not math.isfinite(lease_seconds) or lease_seconds <= 0:
        raise ValueError("Chat lease duration must be positive")
    if assistant_content is not None and (
        event_type is not ChatEventKind.TEXT
        or not assistant_content.strip()
        or len(assistant_content) > 32_000
    ):
        raise ValueError("Assistant content requires one bounded text event")


def _validate_cursor(after_sequence: int, limit: int) -> None:
    if after_sequence < 0 or after_sequence > 9_223_372_036_854_775_807:
        raise InvalidChatCursorError("Chat event cursor is invalid")
    if limit < 1 or limit > 100:
        raise InvalidChatCursorError("Chat event page size is invalid")
