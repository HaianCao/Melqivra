"""Real PostgreSQL durable-chat parity and isolation tests."""

from __future__ import annotations

import os
import unittest

import psycopg

from agent_music.chat_repository import (
    ActiveChatTurnError,
    ChatEventKind,
    ChatMessageConflictError,
    StaleChatLeaseError,
)
from agent_music.domain import ProjectId, UserId
from agent_music.postgres_chat_repository import PostgresChatRepository
from agent_music.postgres_project_repository import PostgresProjectRepository

POSTGRES_DSN = os.getenv("MELQIVRA_TEST_POSTGRES_DSN", "")


class _Clock:
    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


@unittest.skipUnless(POSTGRES_DSN, "MELQIVRA_TEST_POSTGRES_DSN is not configured")
class PostgresChatRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _Clock(10.0)
        self.projects = PostgresProjectRepository(POSTGRES_DSN)
        self.repository = PostgresChatRepository(POSTGRES_DSN, wall_clock=self.clock)
        self.addCleanup(self.repository.close)
        self.addCleanup(self.projects.close)
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(
                """
                TRUNCATE TABLE
                    evaluation_ratings,
                    evaluation_assignments,
                    evaluation_metrics,
                    evaluation_reports,
                    evaluation_candidates,
                    evaluation_experiments,
                    chat_events,
                    chat_turns,
                    chat_conversations,
                    artifacts,
                    artifact_batches,
                    tool_audit_events,
                    tool_executions,
                    approval_requests,
                    project_revision_index,
                    project_revisions,
                    projects
                RESTART IDENTITY
                """
            )
        self.alice = UserId("usr_pg_chat")
        self.project_id = ProjectId("prj_pg_chat")
        self.projects.create_project(
            owner_id=self.alice,
            project_id=self.project_id,
            title="PostgreSQL chat",
            created_at=1.0,
        )
        self.repository.get_or_create_conversation(
            owner_id=self.alice,
            project_id=self.project_id,
        )

    def test_idempotent_turn_and_card_replay_match_sqlite(self) -> None:
        claim = self.repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Prepare a revision-backed diff",
            client_message_id="msg_pg_one",
            lease_seconds=60.0,
        )
        replay = self.repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Prepare a revision-backed diff",
            client_message_id="msg_pg_one",
            lease_seconds=60.0,
        )
        self.assertFalse(replay.created)
        self.assertEqual(claim.turn.id, replay.turn.id)
        with self.assertRaises(ChatMessageConflictError):
            self.repository.begin_user_turn(
                owner_id=self.alice,
                project_id=self.project_id,
                content="Different content",
                client_message_id="msg_pg_one",
                lease_seconds=60.0,
            )
        assert claim.lease_token is not None
        self.repository.append_event(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.DIFF,
            payload={"revision_id": "rev_candidate"},
            lease_seconds=60.0,
        )
        self.repository.append_event(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.TEXT_DELTA,
            payload={"text": "Ready ", "stream_id": claim.turn.id, "index": 1},
            lease_seconds=60.0,
        )
        self.repository.append_event(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.TEXT,
            payload={"text": "Ready for review."},
            lease_seconds=60.0,
            assistant_content="Ready for review.",
        )
        self.repository.finish_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
        )
        events = self.repository.list_events(
            owner_id=self.alice,
            project_id=self.project_id,
            after_sequence=1,
            limit=100,
        ).items
        self.assertEqual(
            [ChatEventKind.DIFF, ChatEventKind.TEXT_DELTA, ChatEventKind.TEXT],
            [event.event_type for event in events],
        )
        self.assertEqual(
            2, len(self.repository.list_turns(owner_id=self.alice, project_id=self.project_id))
        )

    def test_cross_tenant_and_competing_turns_do_not_disclose_state(self) -> None:
        claim = self.repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="First",
            client_message_id="msg_pg_active",
            lease_seconds=60.0,
        )
        self.assertTrue(claim.created)
        with self.assertRaises(ActiveChatTurnError):
            self.repository.begin_user_turn(
                owner_id=self.alice,
                project_id=self.project_id,
                content="Second",
                client_message_id="msg_pg_competing",
                lease_seconds=60.0,
            )
        with self.assertRaises(KeyError):
            self.repository.get_conversation(
                owner_id=UserId("usr_pg_other"),
                project_id=self.project_id,
            )

    def test_expired_turn_recovers_once_and_fences_old_token(self) -> None:
        claim = self.repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Interrupted",
            client_message_id="msg_pg_recovery",
            lease_seconds=5.0,
        )
        assert claim.lease_token is not None
        self.clock.value = 16.0
        recovered = self.repository.recover_expired(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        self.assertIsNotNone(recovered)
        self.assertIsNone(
            self.repository.recover_expired(
                owner_id=self.alice,
                project_id=self.project_id,
            )
        )
        with self.assertRaises(StaleChatLeaseError):
            self.repository.append_event(
                owner_id=self.alice,
                project_id=self.project_id,
                user_turn_id=claim.turn.id,
                lease_token=claim.lease_token,
                event_type=ChatEventKind.TEXT,
                payload={"text": "stale"},
                lease_seconds=5.0,
                assistant_content="stale",
            )


if __name__ == "__main__":
    unittest.main()
