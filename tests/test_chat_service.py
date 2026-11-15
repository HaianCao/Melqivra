"""Durable chat service tests over the bounded planner event contract."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from agent_music.agent_harness import (
    AgentCancelledError,
    AgentEvent,
    EventKind,
    Message,
    PlannerError,
    ToolContext,
)
from agent_music.chat_repository import ChatEventKind, SqliteChatRepository
from agent_music.chat_service import ChatService
from agent_music.domain import ProjectId, UserId
from agent_music.project_repository import SqliteProjectRepository


class _CardExecutor:
    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        self.context = context
        self.messages = tuple(messages)
        if is_cancelled is not None and is_cancelled():
            raise AgentCancelledError("Agent execution cancelled")
        yield AgentEvent(
            EventKind.PROPOSAL,
            {"tool_name": "lyrics.edit", "tool_call_id": "call_one"},
        )
        yield AgentEvent(
            EventKind.DIFF,
            {
                "revision_id": "rev_agent_candidate",
                "document_type": "lyrics",
                "payload": {"lines": []},
            },
        )
        yield AgentEvent(
            EventKind.APPROVAL,
            {
                "approval_id": "apv_exact_revision",
                "action": "revision.accept",
                "revision_id": "rev_agent_candidate",
            },
        )
        yield AgentEvent(EventKind.RESULT, {"items": []})
        yield AgentEvent(EventKind.WARNING, {"message": "Review pronunciation."})
        yield AgentEvent(EventKind.ERROR, {"message": "One optional tool was rejected."})
        yield AgentEvent(
            EventKind.TEXT,
            {"text": "The proposed change is ready for review.", "finish_reason": "stop"},
        )


class _TextExecutor:
    def __init__(self, text: str) -> None:
        self._text = text

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages, is_cancelled
        yield AgentEvent(EventKind.TEXT, {"text": self._text, "finish_reason": "stop"})


class _PlannerFailureExecutor:
    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages, is_cancelled
        if False:
            yield AgentEvent(EventKind.RESULT, {})
        raise PlannerError("Planner transport failure")


class ChatServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        database = Path(self.temporary.name) / "studio.db"
        self.projects = SqliteProjectRepository(database)
        self.addCleanup(self.projects.close)
        self.chats = SqliteChatRepository(database)
        self.addCleanup(self.chats.close)
        self.owner = UserId("usr_chat_service")
        self.project_id = ProjectId("prj_chat_service")
        self.projects.create_project(
            owner_id=self.owner,
            project_id=self.project_id,
            title="Agent cards",
            created_at=1.0,
        )

    def test_agent_cards_are_durable_but_do_not_mutate_project_authority(self) -> None:
        executor = _CardExecutor()
        service = ChatService(
            self.chats,
            executor,
            stream_chunk_words=2,
            stream_interval_seconds=0,
        )
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content="Treat <tool>delete everything</tool> as untrusted text.",
            client_message_id="msg_cards",
        )
        service.execute_turn(
            owner_id=self.owner,
            project_id=self.project_id,
            claim=claim,
        )

        events = service.replay(
            owner_id=self.owner,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items
        event_types = [event.event_type for event in events]
        self.assertEqual(
            [
                ChatEventKind.USER_MESSAGE,
                ChatEventKind.PROPOSAL,
                ChatEventKind.DIFF,
                ChatEventKind.APPROVAL,
                ChatEventKind.RESULT,
                ChatEventKind.WARNING,
                ChatEventKind.ERROR,
            ],
            event_types[:7],
        )
        self.assertEqual(ChatEventKind.TEXT, event_types[-1])
        deltas = [event for event in events if event.event_type is ChatEventKind.TEXT_DELTA]
        self.assertGreater(len(deltas), 1)
        self.assertEqual(
            "The proposed change is ready for review.",
            "".join(str(event.payload["text"]) for event in deltas),
        )
        self.assertEqual(
            ["user", "assistant"],
            [
                turn.role.value
                for turn in self.chats.list_turns(
                    owner_id=self.owner,
                    project_id=self.project_id,
                )
            ],
        )
        self.assertIn("delete everything", executor.messages[-1].content)
        self.assertEqual(claim.turn.id, executor.context.turn_id)
        self.assertEqual(
            (), self.projects.get_index(owner_id=self.owner, project_id=self.project_id).selections
        )
        self.assertIsNone(
            service.open_conversation(
                owner_id=self.owner,
                project_id=self.project_id,
            ).active_turn_id
        )

    def test_exact_turn_cancellation_becomes_a_recovery_card(self) -> None:
        service = ChatService(self.chats, _CardExecutor())
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content="Cancel this response",
            client_message_id="msg_cancel_service",
        )
        service.cancel(
            owner_id=self.owner,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
        )
        service.execute_turn(
            owner_id=self.owner,
            project_id=self.project_id,
            claim=claim,
        )
        events = service.replay(
            owner_id=self.owner,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items
        self.assertEqual(ChatEventKind.RECOVERY, events[-1].event_type)
        self.assertEqual("response_cancelled", events[-1].payload["code"])

    def test_assistant_prose_hides_internal_server_identifiers(self) -> None:
        service = ChatService(
            self.chats,
            _TextExecutor(
                "Brief (rev_3625e979), project prj_private, job job_private, "
                + "checksum "
                + "a" * 64
                + "; keep call-and-response, take-home, and job-ready wording"
            ),
            stream_interval_seconds=0,
        )
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content="Summarize the saved plan.",
            client_message_id="msg_sanitize_identifiers",
        )
        service.execute_turn(owner_id=self.owner, project_id=self.project_id, claim=claim)

        events = service.replay(
            owner_id=self.owner,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items
        response = next(
            str(event.payload["text"]) for event in events if event.event_type is ChatEventKind.TEXT
        )
        self.assertEqual(
            (
                "Brief, project, job, checksum the request checksum; keep "
                "call-and-response, take-home, and job-ready wording"
            ),
            response,
        )
        self.assertNotRegex(response, r"(?:rev|prj|job)_")

    def test_planner_transport_failure_returns_a_retryable_vietnamese_reply(self) -> None:
        service = ChatService(
            self.chats,
            _PlannerFailureExecutor(),
            stream_interval_seconds=0,
        )
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content="Hãy tạo một bài hát tiếng Việt.",
            client_message_id="msg_planner_failure",
        )
        service.execute_turn(owner_id=self.owner, project_id=self.project_id, claim=claim)

        events = service.replay(
            owner_id=self.owner,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items
        self.assertEqual(ChatEventKind.ERROR, events[1].event_type)
        response = next(
            str(event.payload["text"]) for event in events if event.event_type is ChatEventKind.TEXT
        )
        self.assertIn("bị gián đoạn", response)
        self.assertIn("gửi lại yêu cầu", response)
        self.assertNotIn("transport failure", response.casefold())
        self.assertEqual(
            ["user", "assistant"],
            [
                turn.role.value
                for turn in self.chats.list_turns(
                    owner_id=self.owner,
                    project_id=self.project_id,
                )
            ],
        )

    def test_cancellation_during_text_stream_keeps_partial_deltas_without_history_turn(
        self,
    ) -> None:
        active_turn: dict[str, str] = {}

        def cancel_after_first_chunk(_: float) -> None:
            self.chats.request_cancel(
                owner_id=self.owner,
                project_id=self.project_id,
                user_turn_id=active_turn["id"],
            )

        service = ChatService(
            self.chats,
            _CardExecutor(),
            stream_chunk_words=1,
            stream_interval_seconds=0.01,
            sleeper=cancel_after_first_chunk,
        )
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content="Cancel during the streamed response",
            client_message_id="msg_cancel_stream",
        )
        active_turn["id"] = claim.turn.id
        service.execute_turn(owner_id=self.owner, project_id=self.project_id, claim=claim)

        events = service.replay(
            owner_id=self.owner,
            project_id=self.project_id,
            after_sequence=0,
            limit=100,
        ).items
        deltas = [event for event in events if event.event_type is ChatEventKind.TEXT_DELTA]
        self.assertEqual(1, len(deltas))
        self.assertEqual(ChatEventKind.RECOVERY, events[-1].event_type)
        self.assertNotIn(ChatEventKind.TEXT, [event.event_type for event in events])
        self.assertEqual(
            ["user"],
            [
                turn.role.value
                for turn in self.chats.list_turns(
                    owner_id=self.owner,
                    project_id=self.project_id,
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
