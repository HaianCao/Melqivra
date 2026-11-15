"""Exact English/Vietnamese chat confirmation tests."""

from __future__ import annotations

import tempfile
import time
import unittest
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from agent_music.agent_harness import AgentEvent, EventKind, Message, ToolContext
from agent_music.approval_repository import InMemoryApprovalRepository, RiskClass
from agent_music.backend_routing import BackendOption, BackendReleaseStatus
from agent_music.chat_actions import PendingChatActionResolver
from agent_music.chat_repository import ChatEvent, ChatEventKind, SqliteChatRepository
from agent_music.chat_service import ChatService
from agent_music.creative import ApprovedGenerationContract
from agent_music.domain import DocumentType, ProjectId, RevisionId, UserId
from agent_music.generation import MusicGenerationRequest, TakeSpec, VocalMode
from agent_music.generation_service import (
    GenerationCandidate,
    generation_approval_action,
    generation_request_checksum,
)
from agent_music.models import GpuJob, JobState
from agent_music.project_repository import SqliteProjectRepository


class _RecordingExecutor:
    def __init__(self) -> None:
        self.calls = 0

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages, is_cancelled
        self.calls += 1
        yield AgentEvent(EventKind.TEXT, {"text": "Planner handled the message."})


class _RecordingJobs:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def enqueue(
        self,
        *,
        user_id: str,
        kind: str,
        payload: dict[str, object],
        idempotency_key: str | None = None,
        max_active_jobs: int | None = None,
    ) -> GpuJob:
        self.calls.append(
            {
                "user_id": user_id,
                "kind": kind,
                "payload": payload,
                "idempotency_key": idempotency_key,
                "max_active_jobs": max_active_jobs,
            }
        )
        now = time.time()
        return GpuJob("job_chat_action", user_id, kind, payload, JobState.QUEUED, now, now)


class PendingChatActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        database = Path(self.temporary.name) / "studio.db"
        self.projects = SqliteProjectRepository(database)
        self.addCleanup(self.projects.close)
        self.chats = SqliteChatRepository(database)
        self.addCleanup(self.chats.close)
        self.approvals = InMemoryApprovalRepository()
        self.jobs = _RecordingJobs()
        self.owner = UserId("usr_chat_actions")
        self.project_id = ProjectId("prj_chat_actions")
        self.projects.create_project(
            owner_id=self.owner,
            project_id=self.project_id,
            title="Exact confirmations",
            created_at=1.0,
        )
        self.chats.get_or_create_conversation(
            owner_id=self.owner,
            project_id=self.project_id,
        )
        self.executor = _RecordingExecutor()

    def test_exact_english_and_vietnamese_confirmations_skip_planner(self) -> None:
        first = self._working_revision(DocumentType.BRIEF, "rev_brief_one")
        self._approval_event(DocumentType.BRIEF, first)
        self._execute("accept brief", "msg_accept_en")
        self.assertEqual(first, self._accepted(DocumentType.BRIEF))

        second = self.projects.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BRIEF,
            payload={"concept": "second"},
            expected_working_revision_id=first,
            actor="agent",
            reason="second proposal",
            revision_id=RevisionId("rev_brief_two"),
            created_at=2.0,
        ).id
        self._approval_event(DocumentType.BRIEF, second)
        self._execute("Chấp nhận brief!", "msg_accept_vi")
        self.assertEqual(second, self._accepted(DocumentType.BRIEF))
        self._execute("accept brief", "msg_accept_repeated")
        self.assertEqual(second, self._accepted(DocumentType.BRIEF))
        self.assertEqual(0, self.executor.calls)

    def test_multiple_and_stale_confirmations_do_not_mutate(self) -> None:
        brief = self._working_revision(DocumentType.BRIEF, "rev_brief_pending")
        blueprint = self._working_revision(DocumentType.BLUEPRINT, "rev_blueprint_pending")
        self._approval_event(DocumentType.BRIEF, brief)
        self._approval_event(DocumentType.BLUEPRINT, blueprint)
        self._execute("đồng ý", "msg_ambiguous")
        self.assertIsNone(self._accepted(DocumentType.BRIEF))
        self.assertIsNone(self._accepted(DocumentType.BLUEPRINT))

        self.projects.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BRIEF,
            payload={"concept": "newest"},
            expected_working_revision_id=brief,
            actor="agent",
            reason="superseded",
            revision_id=RevisionId("rev_brief_newest"),
            created_at=3.0,
        )
        self.projects.accept_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BLUEPRINT,
            revision_id=blueprint,
            expected_working_revision_id=blueprint,
        )
        self._execute("đồng ý", "msg_stale")
        self.assertIsNone(self._accepted(DocumentType.BRIEF))
        self.assertEqual(0, self.executor.calls)
        texts = [
            str(event.payload.get("text", ""))
            for event in self._events()
            if event.event_type is ChatEventKind.TEXT
        ]
        self.assertTrue(any("chưa có engine" in text.lower() for text in texts))

    def test_targeted_revision_button_command_resolves_one_of_multiple(self) -> None:
        brief = self._working_revision(DocumentType.BRIEF, "rev_brief_targeted")
        lyrics = self._working_revision(DocumentType.LYRICS, "rev_lyrics_targeted")
        self._approval_event(DocumentType.BRIEF, brief)
        self._approval_event(DocumentType.LYRICS, lyrics)

        self._execute("accept lyrics", "msg_accept_targeted")

        self.assertIsNone(self._accepted(DocumentType.BRIEF))
        self.assertEqual(lyrics, self._accepted(DocumentType.LYRICS))
        self.assertEqual(0, self.executor.calls)

    def test_natural_language_outside_exact_vocabulary_reaches_planner(self) -> None:
        self._execute("I think the plan is acceptable after one more review", "msg_normal")
        self.assertEqual(1, self.executor.calls)

    def test_explicit_generation_approval_queues_exact_durable_job(self) -> None:
        candidate = self._candidate("heartmula_3b", "a")
        self._execute(
            "đồng ý",
            "msg_generate_vi",
            candidates=(candidate,),
        )
        self.assertEqual(0, self.executor.calls)
        self.assertEqual(1, len(self.jobs.calls))
        self.assertEqual("music.generate", self.jobs.calls[0]["kind"])
        self.assertEqual(2, self.jobs.calls[0]["max_active_jobs"])
        approval = self.approvals.latest_for_action(
            user_id=self.owner,
            project_id=self.project_id,
            action=generation_approval_action(candidate.request_checksum),
            risk=RiskClass.GPU,
        )
        self.assertIsNotNone(approval)
        assert approval is not None
        self.assertEqual(
            f"generation:{approval.approval_id}",
            self.jobs.calls[0]["idempotency_key"],
        )
        results = [event for event in self._events() if event.event_type is ChatEventKind.RESULT]
        self.assertEqual("job_chat_action", results[-1].payload["job_id"])
        text = next(
            str(event.payload["text"])
            for event in reversed(self._events())
            if event.event_type is ChatEventKind.TEXT
        )
        self.assertIn("Đã duyệt", text)
        self.assertNotIn("job_chat_action", text)

    def test_vietnamese_confirmation_ignores_legacy_document_decisions(self) -> None:
        for document_type, revision_id in (
            (DocumentType.BRIEF, "rev_brief_legacy"),
            (DocumentType.BLUEPRINT, "rev_blueprint_legacy"),
            (DocumentType.LYRICS, "rev_lyrics_legacy"),
            (DocumentType.GENERATION_PLAN, "rev_plan_legacy"),
        ):
            revision = self._working_revision(document_type, revision_id)
            self._approval_event(document_type, revision)

        self._execute(
            "đồng ý",
            "msg_generate_after_plan_vi",
            candidates=(self._candidate("heartmula_3b", "c"),),
        )

        self.assertEqual(1, len(self.jobs.calls))
        self.assertEqual("music.generate", self.jobs.calls[0]["kind"])
        self.assertTrue(
            all(self._accepted(document_type) is None for document_type in DocumentType)
        )
        text = next(
            str(event.payload["text"])
            for event in reversed(self._events())
            if event.event_type is ChatEventKind.TEXT
        )
        self.assertIn("Đã duyệt đúng kế hoạch hiện tại", text)
        self.assertNotIn("revisions waiting", text)
        self.assertEqual(0, self.executor.calls)

    def test_generation_requires_one_exact_candidate(self) -> None:
        first = self._candidate("heartmula_3b", "a")
        second = self._candidate("ace_step", "b")
        self._execute(
            "generate",
            "msg_generate_ambiguous",
            candidates=(first, second),
        )
        self.assertEqual([], self.jobs.calls)
        self.assertEqual(0, self.executor.calls)
        text = next(
            event.payload["text"]
            for event in reversed(self._events())
            if event.event_type is ChatEventKind.TEXT
        )
        self.assertIn("More than one", str(text))

    def test_targeted_generation_command_selects_exact_backend(self) -> None:
        first = self._candidate("heartmula_3b", "a")
        second = self._candidate("ace_step", "b")

        self._execute(
            "generate with ace_step",
            "msg_generate_targeted",
            candidates=(first, second),
        )

        self.assertEqual(1, len(self.jobs.calls))
        payload = self.jobs.calls[0]["payload"]
        self.assertIsInstance(payload, dict)
        assert isinstance(payload, dict)
        request = payload["generation_request"]
        self.assertIsInstance(request, dict)
        assert isinstance(request, dict)
        self.assertEqual("ace_step", request["backend_id"])
        self.assertEqual(0, self.executor.calls)

    def _execute(
        self,
        content: str,
        message_id: str,
        *,
        candidates: tuple[GenerationCandidate, ...] = (),
    ) -> None:
        def candidate_builder(*args: object, **kwargs: object) -> tuple[GenerationCandidate, ...]:
            del args, kwargs
            return candidates

        resolver = PendingChatActionResolver(
            chats=self.chats,
            projects=self.projects,
            approvals=self.approvals,
            jobs=self.jobs,
            max_active_jobs=2,
            candidate_builder=candidate_builder,
        )
        service = ChatService(
            self.chats,
            self.executor,
            action_resolver=resolver,
            stream_interval_seconds=0,
        )
        claim = service.submit(
            owner_id=self.owner,
            project_id=self.project_id,
            content=content,
            client_message_id=message_id,
        )
        service.execute_turn(owner_id=self.owner, project_id=self.project_id, claim=claim)

    def _working_revision(self, document_type: DocumentType, revision_id: str) -> RevisionId:
        return self.projects.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=document_type,
            payload={"document": document_type.value},
            expected_working_revision_id=None,
            actor="agent",
            reason="proposal",
            revision_id=RevisionId(revision_id),
            created_at=1.0,
        ).id

    def _approval_event(self, document_type: DocumentType, revision_id: RevisionId) -> None:
        claim = self.chats.begin_user_turn(
            owner_id=self.owner,
            project_id=self.project_id,
            content=f"prepare {document_type.value}",
            client_message_id=f"msg_prepare_{document_type.value}_{revision_id}",
            lease_seconds=30,
        )
        assert claim.lease_token is not None
        self.chats.append_event(
            owner_id=self.owner,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
            event_type=ChatEventKind.APPROVAL,
            payload={
                "action": "revision.accept",
                "document_type": document_type.value,
                "revision_id": str(revision_id),
                "tool_name": "revision.accept",
                "tool_call_id": f"call_{revision_id}",
            },
            lease_seconds=30,
        )
        self.chats.finish_turn(
            owner_id=self.owner,
            project_id=self.project_id,
            user_turn_id=claim.turn.id,
            lease_token=claim.lease_token,
        )

    def _accepted(self, document_type: DocumentType) -> RevisionId | None:
        for selection in self.projects.get_index(
            owner_id=self.owner,
            project_id=self.project_id,
        ).selections:
            if selection.document_type is document_type:
                return selection.accepted_revision_id
        return None

    def _events(self) -> list[ChatEvent]:
        return list(
            self.chats.list_events(
                owner_id=self.owner,
                project_id=self.project_id,
                after_sequence=0,
                limit=100,
            ).items
        )

    def _candidate(self, backend_id: str, checksum_prefix: str) -> GenerationCandidate:
        contract = ApprovedGenerationContract(
            self.project_id,
            RevisionId("rev_gen_brief"),
            RevisionId("rev_gen_blueprint"),
            RevisionId("rev_gen_lyrics"),
            RevisionId("rev_gen_plan"),
            checksum_prefix * 64,
        )
        assert contract.lyrics_revision_id is not None
        request = MusicGenerationRequest(
            1,
            f"gen_{backend_id}",
            self.project_id,
            contract.checksum,
            (
                contract.brief_revision_id,
                contract.blueprint_revision_id,
                contract.lyrics_revision_id,
                contract.plan_revision_id,
            ),
            backend_id,
            "source_pin",
            "text2music",
            "vi",
            VocalMode.VOCAL,
            "Vietnamese acoustic pop",
            "[Verse]\nMột câu hát",
            30.0,
            (
                TakeSpec("take_one", "faithful", 1, {}),
                TakeSpec("take_two", "expressive", 2, {}),
            ),
        )
        return GenerationCandidate(
            contract,
            request,
            generation_request_checksum(request),
            BackendOption(
                backend_id,
                "source_pin",
                BackendReleaseStatus.VERIFIED_CANDIDATE,
                "test candidate",
            ),
        )


if __name__ == "__main__":
    unittest.main()
