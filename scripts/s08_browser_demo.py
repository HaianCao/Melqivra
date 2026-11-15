"""Local no-provider S08 browser acceptance server with deterministic planning."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from agent_music.agent_harness import AgentEvent, EventKind, Message, ToolContext
from agent_music.api import create_app
from agent_music.approval_repository import SqliteApprovalRepository
from agent_music.chat_repository import SqliteChatRepository
from agent_music.config import HarnessSettings
from agent_music.creative import (
    BackendCapabilities,
    BriefRequest,
    build_brief,
    compile_generation_plan,
    plan_blueprint,
)
from agent_music.domain import DocumentId, DocumentType, to_json_object
from agent_music.project_repository import ProjectRepository, SqliteProjectRepository
from agent_music.scheduler import GpuHarness


class DeterministicStudioExecutor:
    """Create reviewable working revisions for one synthetic instrumental demo."""

    def __init__(self, repository: ProjectRepository) -> None:
        self._repository = repository

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del messages
        if is_cancelled is not None and is_cancelled():
            return
        index = self._repository.get_index(
            owner_id=context.user_id,
            project_id=context.project_id,
        )
        if index.selections:
            yield AgentEvent(
                EventKind.TEXT,
                {
                    "text": (
                        "This acceptance project already has structured revisions. Review and "
                        "accept the pending cards in chat or use Documents for manual review."
                    ),
                    "finish_reason": "stop",
                },
            )
            return

        yield AgentEvent(
            EventKind.PROPOSAL,
            {
                "tool_name": "demo.plan_synthetic_instrumental",
                "tool_call_id": f"call_{context.turn_id}",
            },
        )
        brief = build_brief(
            DocumentId("doc_s08_demo_brief"),
            BriefRequest(
                concept="A short luminous instrumental for browser acceptance testing",
                audience="developers",
                language="und",
                genres=("ambient", "test tone"),
                moods=("hopeful",),
                tempo_bpm=96,
                duration_seconds=20.0,
                vocal="instrumental",
                exclusions=("vocals",),
                style_description="soft pulses and a clear two-part contrast",
            ),
        )
        brief_revision = self._repository.commit_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            document_type=DocumentType.BRIEF,
            payload=to_json_object(brief),
            expected_working_revision_id=None,
            actor=context.actor,
            reason="deterministic S08 browser acceptance brief",
        )
        blueprint = plan_blueprint(DocumentId("doc_s08_demo_blueprint"), brief)
        blueprint_revision = self._repository.commit_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            document_type=DocumentType.BLUEPRINT,
            payload=to_json_object(blueprint),
            expected_working_revision_id=None,
            actor=context.actor,
            reason="deterministic S08 browser acceptance blueprint",
        )
        compiled = compile_generation_plan(
            DocumentId("doc_s08_demo_plan"),
            brief_revision_id=brief_revision.id,
            blueprint_revision_id=blueprint_revision.id,
            lyrics_revision_id=None,
            brief=brief,
            blueprint=blueprint,
            operation="text_to_music",
            take_count=2,
            base_seed=808,
            capabilities=BackendCapabilities(
                operations=frozenset({"text_to_music"}),
                max_duration_seconds=30.0,
                supported_languages=frozenset({"und"}),
                supports_vocals=False,
                supports_instrumental=True,
            ),
        )
        plan_revision = self._repository.commit_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            document_type=DocumentType.GENERATION_PLAN,
            payload=to_json_object(compiled.plan),
            expected_working_revision_id=None,
            actor=context.actor,
            reason="deterministic S08 browser acceptance generation plan",
        )
        for revision in (brief_revision, blueprint_revision, plan_revision):
            yield AgentEvent(
                EventKind.DIFF,
                {
                    "revision_id": str(revision.id),
                    "document_type": revision.document_type.value,
                    "tool_name": "demo.plan_synthetic_instrumental",
                    "tool_call_id": f"call_{context.turn_id}",
                },
            )
        for revision in (brief_revision, blueprint_revision, plan_revision):
            yield AgentEvent(
                EventKind.APPROVAL,
                {
                    "tool_name": "revision.accept",
                    "tool_call_id": f"call_s08_accept_{revision.document_type.value}",
                    "action": "revision.accept",
                    "error": "Tool requires approval",
                    "document_type": revision.document_type.value,
                    "revision_id": str(revision.id),
                },
            )
        yield AgentEvent(
            EventKind.RESULT,
            {
                "working_revision_ids": [
                    str(brief_revision.id),
                    str(blueprint_revision.id),
                    str(plan_revision.id),
                ],
                "tool_name": "demo.plan_synthetic_instrumental",
                "tool_call_id": f"call_{context.turn_id}",
            },
        )
        yield AgentEvent(
            EventKind.WARNING,
            {
                "code": "synthetic_demo_only",
                "message": (
                    "This local acceptance flow uses deterministic CPU tones and makes no model "
                    "quality or provider claim."
                ),
            },
        )
        yield AgentEvent(
            EventKind.TEXT,
            {
                "text": (
                    "I created **a brief, blueprint, and generation plan** "
                    "as working revisions.\n\n"
                    "- Use each **Accept** button here, or review in **Documents**.\n"
                    "- A plain `accept` works only when exactly one decision remains.\n"
                    "- Audio generation still needs its own explicit approval.\n\n"
                    "Trace: `revision_contract_" + "x" * 120 + "`"
                ),
                "finish_reason": "stop",
            },
        )


def build_demo_app(state_root: Path) -> FastAPI:
    """Build the disposable same-origin API used by interactive S08 evidence."""

    state_root = state_root.resolve()
    settings = HarnessSettings(
        database_path=state_root / "service.db",
        artifact_root=state_root / "artifacts",
        transfer_root=state_root / "transfers",
        colab_cli_config=state_root / "colab" / "sessions.json",
        runner="fake",
        fake_job_seconds=0.02,
        scheduler_poll_seconds=0.01,
        idle_timeout_seconds=30.0,
        api_rate_limit_requests=int(os.getenv("API_RATE_LIMIT_REQUESTS", "1000")),
    )
    settings.validate()
    settings.ensure_directories()
    repository = SqliteProjectRepository(settings.database_path)
    chat = SqliteChatRepository(settings.database_path)
    approvals = SqliteApprovalRepository(settings.database_path)
    harness = GpuHarness(settings)
    app = create_app(
        settings,
        harness,
        project_repository=repository,
        chat_repository=chat,
        chat_executor=DeterministicStudioExecutor(repository),
        approval_repository=approvals,
    )
    app.state.s08_demo_resources = (repository, chat, approvals)
    return app


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8018)
    parser.add_argument("--state-root", type=Path, required=True)
    arguments = parser.parse_args()
    app = build_demo_app(arguments.state_root)
    resources = app.state.s08_demo_resources
    try:
        uvicorn.run(app, host=arguments.host, port=arguments.port, log_level="warning")
    finally:
        for resource in resources:
            resource.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
