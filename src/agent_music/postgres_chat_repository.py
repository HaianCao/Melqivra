"""PostgreSQL authority for durable chat turns and replayable events."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any, cast

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from agent_music.chat_repository import (
    ActiveChatTurnError,
    ChatConversation,
    ChatEvent,
    ChatEventKind,
    ChatEventPage,
    ChatMessageConflictError,
    ChatRole,
    ChatTurn,
    ChatTurnClaim,
    StaleChatLeaseError,
    _validate_cursor,
    _validate_event,
    _validate_message,
)
from agent_music.domain import JsonObject, JsonValue, ProjectId, UserId, new_identifier
from agent_music.postgres_migrations import PostgresConnection, PostgresMigrator, PostgresPool
from agent_music.project_repository import canonical_json


class PostgresChatRepository:
    """PostgreSQL chat repository preserving the SQLite contract."""

    def __init__(
        self,
        dsn: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 4,
        connection_timeout_seconds: float = 10.0,
        wall_clock: Callable[[], float] = time.time,
        migrate: bool = True,
    ) -> None:
        if not dsn:
            raise ValueError("PostgreSQL DSN must not be empty")
        if min_pool_size < 1 or max_pool_size < min_pool_size:
            raise ValueError("PostgreSQL pool sizes are invalid")
        if connection_timeout_seconds <= 0:
            raise ValueError("PostgreSQL connection timeout must be positive")
        self._wall_clock = wall_clock
        self._pool: PostgresPool = ConnectionPool(
            dsn,
            min_size=min_pool_size,
            max_size=max_pool_size,
            timeout=connection_timeout_seconds,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        try:
            self._pool.wait(timeout=connection_timeout_seconds)
            if migrate:
                PostgresMigrator(self._pool).apply()
        except BaseException:
            self._pool.close()
            raise

    def close(self) -> None:
        """Close all pooled PostgreSQL connections."""

        self._pool.close()

    def get_or_create_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation:
        """Return the project's single durable conversation."""

        timestamp = self._wall_clock()
        with self._pool.connection() as connection, connection.transaction():
            self._require_owned_project(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            row = self._conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            if row is None:
                connection.execute(
                    """
                    INSERT INTO chat_conversations(
                        id, owner_id, project_id, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        new_identifier("cnv"),
                        str(owner_id),
                        str(project_id),
                        timestamp,
                        timestamp,
                    ),
                )
                row = self._conversation_row(
                    connection,
                    owner_id=owner_id,
                    project_id=project_id,
                    for_update=True,
                )
                assert row is not None
        return self._row_to_conversation(row)

    def get_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation:
        """Load an owned conversation without cross-tenant disclosure."""

        with self._pool.connection() as connection:
            row = self._conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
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
        with self._pool.connection() as connection, connection.transaction():
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            row = self._recover_if_expired(connection, row, timestamp)
            existing = connection.execute(
                """
                SELECT * FROM chat_turns
                WHERE conversation_id = %s AND client_message_id = %s
                """,
                (str(row["id"]), client_message_id),
            ).fetchone()
            if existing is not None:
                if str(existing["content"]) != content:
                    raise ChatMessageConflictError(
                        "Client message ID was reused with different content"
                    )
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
            connection.execute(
                """
                INSERT INTO chat_turns(
                    id, conversation_id, sequence, role, content,
                    client_message_id, created_at
                ) VALUES (%s, %s, %s, 'user', %s, %s, %s)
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
                connection,
                conversation_id=str(row["id"]),
                sequence=event_sequence,
                turn_id=turn_id,
                event_type=ChatEventKind.USER_MESSAGE,
                payload={"role": "user", "text": content},
                created_at=timestamp,
            )
            connection.execute(
                """
                UPDATE chat_conversations
                SET next_turn_sequence = %s, next_event_sequence = %s,
                    active_turn_id = %s, active_lease_token = %s,
                    active_lease_expires_at = %s, cancel_requested = FALSE,
                    updated_at = %s
                WHERE id = %s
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
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
            turn_row = connection.execute(
                "SELECT * FROM chat_turns WHERE id = %s",
                (turn_id,),
            ).fetchone()
            assert turn_row is not None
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

        with self._pool.connection() as connection:
            conversation = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
            rows = connection.execute(
                """
                SELECT * FROM chat_turns
                WHERE conversation_id = %s ORDER BY sequence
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
        with self._pool.connection() as connection, connection.transaction():
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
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
                connection.execute(
                    """
                    INSERT INTO chat_turns(
                        id, conversation_id, sequence, role, content,
                        client_message_id, created_at
                    ) VALUES (%s, %s, %s, 'assistant', %s, NULL, %s)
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
                connection,
                conversation_id=str(row["id"]),
                sequence=sequence,
                turn_id=event_turn_id,
                event_type=event_type,
                payload=payload,
                created_at=timestamp,
            )
            connection.execute(
                """
                UPDATE chat_conversations
                SET next_turn_sequence = %s, next_event_sequence = %s,
                    active_lease_expires_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (
                    next_turn_sequence,
                    sequence + 1,
                    timestamp + lease_seconds,
                    timestamp,
                    str(row["id"]),
                ),
            )
            event_row = connection.execute(
                """
                SELECT * FROM chat_events
                WHERE conversation_id = %s AND sequence = %s
                """,
                (str(row["id"]), sequence),
            ).fetchone()
            assert event_row is not None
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
        with self._pool.connection() as connection, connection.transaction():
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            self._require_lease(
                row,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                timestamp=timestamp,
            )
            connection.execute(
                """
                UPDATE chat_conversations
                SET active_turn_id = NULL, active_lease_token = NULL,
                    active_lease_expires_at = NULL, cancel_requested = FALSE,
                    updated_at = %s
                WHERE id = %s
                """,
                (timestamp, str(row["id"])),
            )
            result = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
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
        with self._pool.connection() as connection, connection.transaction():
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            row = self._recover_if_expired(connection, row, timestamp)
            if row["active_turn_id"] != user_turn_id:
                raise KeyError(user_turn_id)
            connection.execute(
                """
                UPDATE chat_conversations
                SET cancel_requested = TRUE, updated_at = %s WHERE id = %s
                """,
                (timestamp, str(row["id"])),
            )
            result = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
        return self._row_to_conversation(result)

    def is_cancel_requested(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> bool:
        """Return cancellation state only for the exact active turn."""

        with self._pool.connection() as connection:
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
        return row["active_turn_id"] == user_turn_id and bool(row["cancel_requested"])

    def recover_expired(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatEvent | None:
        """Turn an expired in-flight response into one durable recovery card."""

        timestamp = self._wall_clock()
        with self._pool.connection() as connection, connection.transaction():
            row = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=True,
            )
            active_turn_id = row["active_turn_id"]
            expires_at = row["active_lease_expires_at"]
            if active_turn_id is None or expires_at is None or float(expires_at) > timestamp:
                return None
            return self._append_recovery(connection, row, timestamp)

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
        with self._pool.connection() as connection:
            conversation = self._required_conversation_row(
                connection,
                owner_id=owner_id,
                project_id=project_id,
                for_update=False,
            )
            rows = connection.execute(
                """
                SELECT * FROM chat_events
                WHERE conversation_id = %s AND sequence > %s
                ORDER BY sequence LIMIT %s
                """,
                (str(conversation["id"]), after_sequence, limit + 1),
            ).fetchall()
        page_rows = rows[:limit]
        next_cursor = str(page_rows[-1]["sequence"]) if len(rows) > limit else None
        return ChatEventPage(
            tuple(self._row_to_event(row) for row in page_rows),
            next_cursor,
        )

    def _recover_if_expired(
        self,
        connection: PostgresConnection,
        row: Mapping[str, Any],
        timestamp: float,
    ) -> Mapping[str, Any]:
        expires_at = row["active_lease_expires_at"]
        if row["active_turn_id"] is not None and (
            expires_at is None or float(expires_at) <= timestamp
        ):
            self._append_recovery(connection, row, timestamp)
            return self._required_conversation_row(
                connection,
                owner_id=UserId(str(row["owner_id"])),
                project_id=ProjectId(str(row["project_id"])),
                for_update=True,
            )
        return row

    def _append_recovery(
        self,
        connection: PostgresConnection,
        row: Mapping[str, Any],
        timestamp: float,
    ) -> ChatEvent:
        active_turn_id = str(row["active_turn_id"])
        sequence = int(row["next_event_sequence"])
        self._insert_event(
            connection,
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
        connection.execute(
            """
            UPDATE chat_conversations
            SET next_event_sequence = %s, active_turn_id = NULL,
                active_lease_token = NULL, active_lease_expires_at = NULL,
                cancel_requested = FALSE, updated_at = %s
            WHERE id = %s
            """,
            (sequence + 1, timestamp, str(row["id"])),
        )
        event_row = connection.execute(
            """
            SELECT * FROM chat_events
            WHERE conversation_id = %s AND sequence = %s
            """,
            (str(row["id"]), sequence),
        ).fetchone()
        assert event_row is not None
        return self._row_to_event(event_row)

    @staticmethod
    def _insert_event(
        connection: PostgresConnection,
        *,
        conversation_id: str,
        sequence: int,
        turn_id: str,
        event_type: ChatEventKind,
        payload: Mapping[str, JsonValue],
        created_at: float,
    ) -> None:
        connection.execute(
            """
            INSERT INTO chat_events(
                conversation_id, sequence, turn_id, event_type,
                payload_json, created_at
            ) VALUES (%s, %s, %s, %s, %s::jsonb, %s)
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

    @staticmethod
    def _require_owned_project(
        connection: PostgresConnection,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        for_update: bool,
    ) -> Mapping[str, Any]:
        lock = " FOR UPDATE" if for_update else ""
        row = connection.execute(
            """
            SELECT * FROM projects
            WHERE id = %s AND owner_id = %s AND deleted_at IS NULL
            """
            + lock,
            (str(project_id), str(owner_id)),
        ).fetchone()
        if row is None:
            raise KeyError(str(project_id))
        return row

    @staticmethod
    def _conversation_row(
        connection: PostgresConnection,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        for_update: bool,
    ) -> Mapping[str, Any] | None:
        lock = " FOR UPDATE" if for_update else ""
        return connection.execute(
            """
            SELECT conversation.*
            FROM chat_conversations AS conversation
            JOIN projects AS project ON project.id = conversation.project_id
            WHERE conversation.project_id = %s AND conversation.owner_id = %s
              AND project.deleted_at IS NULL
            """
            + lock,
            (str(project_id), str(owner_id)),
        ).fetchone()

    def _required_conversation_row(
        self,
        connection: PostgresConnection,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        for_update: bool,
    ) -> Mapping[str, Any]:
        row = self._conversation_row(
            connection,
            owner_id=owner_id,
            project_id=project_id,
            for_update=for_update,
        )
        if row is None:
            raise KeyError(str(project_id))
        return row

    @staticmethod
    def _require_lease(
        row: Mapping[str, Any],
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
    def _row_to_conversation(row: Mapping[str, Any]) -> ChatConversation:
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
    def _row_to_turn(row: Mapping[str, Any]) -> ChatTurn:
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
    def _row_to_event(row: Mapping[str, Any]) -> ChatEvent:
        raw_payload = row["payload_json"]
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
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
