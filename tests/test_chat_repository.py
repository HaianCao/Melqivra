"""SQLite durable-chat, replay, fencing, and tenant-isolation tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_music.chat_repository import (
    ActiveChatTurnError,
    ChatEventKind,
    ChatMessageConflictError,
    SqliteChatRepository,
    StaleChatLeaseError,
)
from agent_music.domain import ProjectId, UserId
from agent_music.project_repository import SqliteProjectRepository


class _Clock:
    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class SqliteChatRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "studio.db"
        self.projects = SqliteProjectRepository(self.database)
        self.addCleanup(self.projects.close)
        self.alice = UserId("usr_alice")
        self.bob = UserId("usr_bob")
        self.project_id = ProjectId("prj_chat_song")
        self.projects.create_project(
            owner_id=self.alice,
            project_id=self.project_id,
            title="Durable conversation",
            created_at=1.0,
        )

    def test_turns_and_every_card_family_replay_after_restart(self) -> None:
        repository = SqliteChatRepository(self.database, wall_clock=_Clock(10.0))
        repository.get_or_create_conversation(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        claim = repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Rewrite the chorus without changing locked lines.",
            client_message_id="msg_first",
            lease_seconds=60.0,
        )
        assert claim.lease_token is not None
        for kind in (
            ChatEventKind.PROPOSAL,
            ChatEventKind.DIFF,
            ChatEventKind.APPROVAL,
            ChatEventKind.RESULT,
            ChatEventKind.WARNING,
            ChatEventKind.ERROR,
        ):
            repository.append_event(
                owner_id=self.alice,
                project_id=self.project_id,
                user_turn_id=claim.turn.id,
                lease_token=claim.lease_token,
                event_type=kind,
                payload={"kind": kind.value},
                lease_seconds=60.0,
            )
        repository.append_event(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.TEXT_DELTA,
            payload={"text": "I prepared ", "stream_id": claim.turn.id, "index": 1},
            lease_seconds=60.0,
        )
        repository.append_event(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.TEXT,
            payload={"text": "I prepared a revision-backed diff."},
            lease_seconds=60.0,
            assistant_content="I prepared a revision-backed diff.",
        )
        repository.finish_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
        )
        repository.close()

        reopened = SqliteChatRepository(self.database, wall_clock=_Clock(20.0))
        self.addCleanup(reopened.close)
        turns = reopened.list_turns(owner_id=self.alice, project_id=self.project_id)
        events = reopened.list_events(
            owner_id=self.alice,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items

        self.assertEqual(["user", "assistant"], [turn.role.value for turn in turns])
        self.assertEqual(
            [
                "user_message",
                "proposal",
                "diff",
                "approval",
                "result",
                "warning",
                "error",
                "text_delta",
                "text",
            ],
            [event.event_type.value for event in events],
        )
        self.assertEqual(list(range(1, 10)), [event.sequence for event in events])
        self.assertIn("locked lines", str(events[0].payload["text"]))

    def test_message_idempotency_active_turn_and_tenant_non_disclosure(self) -> None:
        repository = SqliteChatRepository(self.database)
        self.addCleanup(repository.close)
        repository.get_or_create_conversation(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        first = repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="First request",
            client_message_id="msg_stable",
            lease_seconds=60.0,
        )
        replay = repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="First request",
            client_message_id="msg_stable",
            lease_seconds=60.0,
        )
        self.assertFalse(replay.created)
        self.assertEqual(first.turn.id, replay.turn.id)
        with self.assertRaises(ChatMessageConflictError):
            repository.begin_user_turn(
                owner_id=self.alice,
                project_id=self.project_id,
                content="Different content",
                client_message_id="msg_stable",
                lease_seconds=60.0,
            )
        self.assertEqual(
            1,
            len(
                repository.list_events(
                    owner_id=self.alice,
                    project_id=self.project_id,
                    after_sequence=0,
                    limit=100,
                ).items
            ),
        )
        with self.assertRaises(ActiveChatTurnError):
            repository.begin_user_turn(
                owner_id=self.alice,
                project_id=self.project_id,
                content="Competing request",
                client_message_id="msg_competing",
                lease_seconds=60.0,
            )
        for operation in (
            lambda: repository.get_conversation(
                owner_id=self.bob,
                project_id=self.project_id,
            ),
            lambda: repository.list_turns(
                owner_id=self.bob,
                project_id=self.project_id,
            ),
            lambda: repository.list_events(
                owner_id=self.bob,
                project_id=self.project_id,
                after_sequence=0,
                limit=10,
            ),
        ):
            with self.subTest(operation=operation), self.assertRaises(KeyError):
                operation()

    def test_expired_lease_recovers_once_and_fences_stale_worker(self) -> None:
        clock = _Clock(10.0)
        repository = SqliteChatRepository(self.database, wall_clock=clock)
        self.addCleanup(repository.close)
        repository.get_or_create_conversation(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        claim = repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Interrupted request",
            client_message_id="msg_interrupted",
            lease_seconds=5.0,
        )
        assert claim.lease_token is not None
        clock.value = 16.0
        recovery = repository.recover_expired(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        self.assertIsNotNone(recovery)
        assert recovery is not None
        self.assertEqual(ChatEventKind.RECOVERY, recovery.event_type)
        self.assertIsNone(
            repository.recover_expired(owner_id=self.alice, project_id=self.project_id)
        )
        with self.assertRaises(StaleChatLeaseError):
            repository.append_event(
                owner_id=self.alice,
                project_id=self.project_id,
                user_turn_id=claim.turn.id,
                lease_token=claim.lease_token,
                event_type=ChatEventKind.TEXT,
                payload={"text": "stale"},
                lease_seconds=5.0,
                assistant_content="stale",
            )

    def test_cancellation_is_scoped_to_the_exact_active_turn(self) -> None:
        repository = SqliteChatRepository(self.database)
        self.addCleanup(repository.close)
        repository.get_or_create_conversation(
            owner_id=self.alice,
            project_id=self.project_id,
        )
        claim = repository.begin_user_turn(
            owner_id=self.alice,
            project_id=self.project_id,
            content="Stop when asked",
            client_message_id="msg_cancel",
            lease_seconds=60.0,
        )
        with self.assertRaises(KeyError):
            repository.request_cancel(
                owner_id=self.alice,
                project_id=self.project_id,
                user_turn_id="turn_other",
            )
        cancelled = repository.request_cancel(
            owner_id=self.alice,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
        )
        self.assertTrue(cancelled.cancel_requested)
        self.assertTrue(
            repository.is_cancel_requested(
                owner_id=self.alice,
                project_id=self.project_id,
                user_turn_id=claim.turn.id,
            )
        )


if __name__ == "__main__":
    unittest.main()
