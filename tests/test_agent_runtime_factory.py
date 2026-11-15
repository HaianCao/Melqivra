"""Configured planner composition and owned-resource lifecycle tests."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from unittest import mock

from agent_music.agent_harness import (
    AgentEvent,
    AgentHarness,
    AgentTimeLimitError,
    EventKind,
    HarnessLimits,
    Message,
    Role,
    ToolContext,
)
from agent_music.agent_runtime_factory import (
    ConfiguredChatExecutor,
    build_configured_chat_executor,
)
from agent_music.config import HarnessSettings
from agent_music.domain import ProjectId, UserId
from agent_music.project_repository import SqliteProjectRepository
from agent_music.tool_execution_repository import InMemoryToolExecutionRepository


class _ClosingExecutions(InMemoryToolExecutionRepository):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _DeadlineAfterSavedPlan:
    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages, is_cancelled
        for document_type in ("brief", "blueprint", "lyrics", "generation_plan"):
            yield AgentEvent(
                EventKind.DIFF,
                {
                    "tool_name": f"{document_type}.edit",
                    "document_type": document_type,
                },
            )
        yield AgentEvent(
            EventKind.RESULT,
            {"tool_name": "creative.contract.review", "candidate_count": 1},
        )
        raise AgentTimeLimitError("Agent time limit exceeded")


class _DeadlineWithoutSavedWork:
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
        raise AgentTimeLimitError("Agent time limit exceeded")


class AgentRuntimeFactoryTests(unittest.TestCase):
    def test_saved_plan_deadline_returns_vietnamese_recovery_response(self) -> None:
        executions = _ClosingExecutions()
        executor = ConfiguredChatExecutor(_DeadlineAfterSavedPlan(), executions)
        events = tuple(
            executor.run_stream(
                ToolContext(
                    UserId("usr_deadline"),
                    ProjectId("prj_deadline"),
                    "agent",
                ),
                (Message(Role.USER, "Tạo một bài hát sôi động về tình yêu đôi lứa."),),
            )
        )

        self.assertEqual(EventKind.WARNING, events[-2].kind)
        self.assertEqual("planner_summary_timeout", events[-2].data["code"])
        self.assertEqual(EventKind.TEXT, events[-1].kind)
        self.assertIn("đã được kiểm tra, lưu an toàn", events[-1].data["text"])
        self.assertIn("Chưa có audio", events[-1].data["text"])
        self.assertIn("kiểm tra những lựa chọn backend", events[-1].data["text"])
        self.assertNotIn("đồng ý", events[-1].data["text"])
        self.assertNotIn("time limit exceeded", events[-1].data["text"])

    def test_deadline_without_authoritative_progress_remains_an_error(self) -> None:
        executor = ConfiguredChatExecutor(
            _DeadlineWithoutSavedWork(),
            _ClosingExecutions(),
        )
        with self.assertRaisesRegex(AgentTimeLimitError, "time limit exceeded"):
            tuple(
                executor.run_stream(
                    ToolContext(
                        UserId("usr_deadline"),
                        ProjectId("prj_deadline"),
                        "agent",
                    ),
                    (Message(Role.USER, "Create a song."),),
                )
            )

    def test_unconfigured_planner_stays_explicitly_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = SqliteProjectRepository(Path(temporary) / "projects.db")
            try:
                with mock.patch(
                    "agent_music.agent_runtime_factory.build_tool_execution_repository"
                ) as build_executions:
                    self.assertIsNone(build_configured_chat_executor(HarnessSettings(), repository))
                build_executions.assert_not_called()
            finally:
                repository.close()

    def test_complete_openai_compatible_configuration_builds_and_closes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = SqliteProjectRepository(Path(temporary) / "projects.db")
            executions = _ClosingExecutions()
            settings = HarnessSettings(
                planner_base_url="https://planner.example.test/v1",
                planner_api_key="planner-secret-value",
                planner_model="planner-model-pin",
            )
            settings.validate()
            try:
                with (
                    mock.patch(
                        "agent_music.agent_runtime_factory.build_tool_execution_repository",
                        return_value=executions,
                    ),
                    mock.patch(
                        "agent_music.agent_runtime_factory.AgentHarness",
                        wraps=AgentHarness,
                    ) as build_harness,
                ):
                    executor = build_configured_chat_executor(settings, repository)
                self.assertIsNotNone(executor)
                assert executor is not None
                self.assertEqual(
                    HarnessLimits(
                        max_turns=16,
                        max_tool_calls=24,
                        max_context_tokens=32_000,
                        max_seconds=240.0,
                    ),
                    build_harness.call_args.args[2],
                )
                registry = build_harness.call_args.args[1]
                self.assertNotIn("revision.accept", repr(registry.schemas()))
                executor.close()
                self.assertTrue(executions.closed)
            finally:
                repository.close()

    def test_failed_composition_closes_tool_authority(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = SqliteProjectRepository(Path(temporary) / "projects.db")
            executions = _ClosingExecutions()
            settings = HarnessSettings(
                planner_base_url="https://planner.example.test/v1",
                planner_api_key="planner-secret-value",
                planner_model="planner-model-pin",
            )
            try:
                with (
                    mock.patch(
                        "agent_music.agent_runtime_factory.build_tool_execution_repository",
                        return_value=executions,
                    ),
                    mock.patch(
                        "agent_music.agent_runtime_factory.ProjectToolService.register",
                        side_effect=RuntimeError("registration failed"),
                    ),
                    self.assertRaisesRegex(RuntimeError, "registration failed"),
                ):
                    build_configured_chat_executor(settings, repository)
                self.assertTrue(executions.closed)
            finally:
                repository.close()


if __name__ == "__main__":
    unittest.main()
