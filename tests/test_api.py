"""S07 authentication, error, quota, pagination, and tenant-isolation tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tempfile
import unittest
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

import httpx

from agent_music.agent_harness import AgentEvent, EventKind, Message, ToolContext
from agent_music.api import create_app
from agent_music.approval_repository import SqliteApprovalRepository
from agent_music.artifact_service import ArtifactDownload
from agent_music.authentication import (
    BrowserSession,
    StaticBearerAuthenticator,
    StaticCookieSessionAuthenticator,
)
from agent_music.chat_repository import SqliteChatRepository
from agent_music.config import HarnessSettings
from agent_music.creative import (
    BackendCapabilities,
    BriefRequest,
    LyricsRights,
    build_brief,
    compile_generation_plan,
    create_lyrics,
    plan_blueprint,
)
from agent_music.domain import (
    ArtifactId,
    DocumentId,
    DocumentType,
    ProjectId,
    RevisionId,
    UserId,
    to_json_object,
)
from agent_music.evaluation_repository import SqliteEvaluationRepository
from agent_music.evaluation_telemetry import (
    PrivacyControlledEvaluationTelemetry,
    SqliteEvaluationTelemetrySink,
)
from agent_music.job_store import SqliteJobStore
from agent_music.object_store import ObjectIntegrityError
from agent_music.observability import InMemoryServiceTelemetry
from agent_music.project_archive import export_project_archive
from agent_music.project_repository import SqliteProjectRepository
from agent_music.rate_limit import InMemoryRateLimiter
from agent_music.runners.fake import FakeRunner
from agent_music.scheduler import GpuHarness


def _sse_values(body: str, field: str) -> list[str]:
    prefix = f"{field}: "
    return [line.removeprefix(prefix) for line in body.splitlines() if line.startswith(prefix)]


class _ApiChatExecutor:
    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages
        if is_cancelled is not None and is_cancelled():
            return
        yield AgentEvent(
            EventKind.PROPOSAL,
            {"tool_name": "brief.edit", "tool_call_id": "call_api"},
        )
        yield AgentEvent(
            EventKind.DIFF,
            {"revision_id": "rev_api_candidate", "document_type": "brief"},
        )
        yield AgentEvent(
            EventKind.APPROVAL,
            {"approval_id": "apv_api", "action": "revision.accept"},
        )
        yield AgentEvent(EventKind.RESULT, {"items": []})
        yield AgentEvent(EventKind.WARNING, {"message": "Review the proposed diff."})
        yield AgentEvent(EventKind.ERROR, {"message": "Optional lookup failed safely."})
        yield AgentEvent(
            EventKind.TEXT,
            {"text": "The revision-backed proposal is ready.", "finish_reason": "stop"},
        )


class ApiServiceBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.root = root
        self.settings = HarnessSettings(
            database_path=root / "jobs.db",
            artifact_root=root / "artifacts",
            transfer_root=root / "transfers",
            colab_cli_config=root / "colab" / "sessions.json",
            runner="fake",
            fake_job_seconds=5.0,
            api_max_active_jobs_per_user=3,
            api_max_job_payload_bytes=64,
            api_max_page_size=2,
        )
        self.harness = GpuHarness(self.settings)
        project_database = root / "projects.db"
        self.project_repository = SqliteProjectRepository(project_database)
        self.chat_repository = SqliteChatRepository(project_database)
        self.approval_repository = SqliteApprovalRepository(project_database)
        self.evaluation_repository = SqliteEvaluationRepository(project_database)
        self.evaluation_telemetry = PrivacyControlledEvaluationTelemetry(
            SqliteEvaluationTelemetrySink(project_database),
            enabled=False,
        )
        await self.harness.start()
        app = create_app(
            self.settings,
            self.harness,
            project_repository=self.project_repository,
            chat_repository=self.chat_repository,
            chat_executor=_ApiChatExecutor(),
            approval_repository=self.approval_repository,
            evaluation_repository=self.evaluation_repository,
            evaluation_product_telemetry=self.evaluation_telemetry,
        )
        app.state.harness = self.harness
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.harness.close()
        self.evaluation_telemetry.close()
        self.evaluation_repository.close()
        self.approval_repository.close()
        self.chat_repository.close()
        self.project_repository.close()
        self.temporary.cleanup()

    @staticmethod
    def _headers(user_id: str, *, request_id: str | None = None) -> dict[str, str]:
        headers = {"X-User-Id": user_id}
        if request_id is not None:
            headers["X-Request-ID"] = request_id
        return headers

    async def _submit(
        self,
        user_id: str,
        *,
        idempotency_key: str | None = None,
        payload: dict[str, object] | None = None,
    ) -> httpx.Response:
        body: dict[str, object] = {
            "kind": "harness.healthcheck",
            "payload": payload or {},
        }
        if idempotency_key is not None:
            body["idempotency_key"] = idempotency_key
        return await self.client.post(
            "/v1/gpu/jobs",
            headers=self._headers(user_id),
            json=body,
        )

    def _create_generation_project(self, *, owner_id: str = "alice") -> ProjectId:
        owner = UserId(owner_id)
        project_id = ProjectId(f"prj_generation_{owner_id}")
        self.project_repository.create_project(
            owner_id=owner,
            project_id=project_id,
            title="Approved generation",
            created_at=1.0,
        )
        brief = build_brief(
            DocumentId("doc_generation_brief"),
            BriefRequest(
                concept="A bright acoustic beginning",
                audience="general",
                language="en",
                genres=("acoustic pop",),
                moods=("hopeful",),
                tempo_bpm=96,
                duration_seconds=30.0,
                vocal="solo",
                user_lyrics="We begin again",
                lyrics_rights=LyricsRights.USER_ORIGINAL,
            ),
        )
        brief_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.BRIEF,
            payload=to_json_object(brief),
            expected_working_revision_id=None,
            actor="user",
            reason="approve brief",
            revision_id=RevisionId("rev_generation_brief"),
            created_at=2.0,
        )
        blueprint = plan_blueprint(DocumentId("doc_generation_blueprint"), brief)
        blueprint_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.BLUEPRINT,
            payload=to_json_object(blueprint),
            expected_working_revision_id=None,
            actor="agent",
            reason="approve blueprint",
            revision_id=RevisionId("rev_generation_blueprint"),
            created_at=3.0,
        )
        lyrics = create_lyrics(
            DocumentId("doc_generation_lyrics"),
            brief,
            blueprint,
            {blueprint.sections[0].id: ("We begin again",)},
        )
        lyrics_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.LYRICS,
            payload=to_json_object(lyrics),
            expected_working_revision_id=None,
            actor="agent",
            reason="approve lyrics",
            revision_id=RevisionId("rev_generation_lyrics"),
            created_at=4.0,
        )
        compiled = compile_generation_plan(
            DocumentId("doc_generation_plan"),
            brief_revision_id=brief_revision.id,
            blueprint_revision_id=blueprint_revision.id,
            lyrics_revision_id=lyrics_revision.id,
            brief=brief,
            blueprint=blueprint,
            operation="text_to_music",
            take_count=2,
            base_seed=100,
            capabilities=BackendCapabilities(
                frozenset({"text_to_music"}),
                240.0,
                frozenset({"en"}),
            ),
        )
        plan_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.GENERATION_PLAN,
            payload=to_json_object(compiled.plan),
            expected_working_revision_id=None,
            actor="agent",
            reason="approve generation plan",
            revision_id=RevisionId("rev_generation_plan"),
            created_at=5.0,
        )
        for document_type, revision_id in (
            (DocumentType.BRIEF, brief_revision.id),
            (DocumentType.BLUEPRINT, blueprint_revision.id),
            (DocumentType.LYRICS, lyrics_revision.id),
            (DocumentType.GENERATION_PLAN, plan_revision.id),
        ):
            self.project_repository.accept_revision(
                owner_id=owner,
                project_id=project_id,
                document_type=document_type,
                revision_id=revision_id,
                expected_working_revision_id=revision_id,
            )
        return project_id

    def _create_fake_generation_project(self, *, owner_id: str = "alice") -> ProjectId:
        owner = UserId(owner_id)
        project_id = ProjectId(f"prj_fake_generation_{owner_id}")
        self.project_repository.create_project(
            owner_id=owner,
            project_id=project_id,
            title="Synthetic browser acceptance",
            created_at=10.0,
        )
        brief = build_brief(
            DocumentId("doc_fake_brief"),
            BriefRequest(
                concept="A short synthetic instrumental acceptance tone",
                audience="developers",
                language="und",
                genres=("test tone",),
                moods=("neutral",),
                tempo_bpm=100,
                duration_seconds=20.0,
                vocal="instrumental",
                style_description="simple sine tones",
            ),
        )
        brief_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.BRIEF,
            payload=to_json_object(brief),
            expected_working_revision_id=None,
            actor="user",
            reason="accept fake brief",
            revision_id=RevisionId("rev_fake_brief"),
            created_at=11.0,
        )
        blueprint = plan_blueprint(DocumentId("doc_fake_blueprint"), brief)
        blueprint_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.BLUEPRINT,
            payload=to_json_object(blueprint),
            expected_working_revision_id=None,
            actor="agent",
            reason="accept fake blueprint",
            revision_id=RevisionId("rev_fake_blueprint"),
            created_at=12.0,
        )
        compiled = compile_generation_plan(
            DocumentId("doc_fake_plan"),
            brief_revision_id=brief_revision.id,
            blueprint_revision_id=blueprint_revision.id,
            lyrics_revision_id=None,
            brief=brief,
            blueprint=blueprint,
            operation="text_to_music",
            take_count=2,
            base_seed=321,
            capabilities=BackendCapabilities(
                frozenset({"text_to_music"}),
                30.0,
                frozenset({"und"}),
                supports_vocals=False,
                supports_instrumental=True,
            ),
        )
        plan_revision = self.project_repository.commit_revision(
            owner_id=owner,
            project_id=project_id,
            document_type=DocumentType.GENERATION_PLAN,
            payload=to_json_object(compiled.plan),
            expected_working_revision_id=None,
            actor="agent",
            reason="accept fake generation plan",
            revision_id=RevisionId("rev_fake_plan"),
            created_at=13.0,
        )
        for document_type, revision_id in (
            (DocumentType.BRIEF, brief_revision.id),
            (DocumentType.BLUEPRINT, blueprint_revision.id),
            (DocumentType.GENERATION_PLAN, plan_revision.id),
        ):
            self.project_repository.accept_revision(
                owner_id=owner,
                project_id=project_id,
                document_type=document_type,
                revision_id=revision_id,
                expected_working_revision_id=revision_id,
            )
        return project_id

    async def test_generation_requires_exact_approval_and_replays_job_progress(self) -> None:
        project_id = self._create_generation_project()
        headers = self._headers("alice")

        bypass = await self.client.post(
            "/v1/gpu/jobs",
            headers=headers,
            json={"kind": "music.generate", "payload": {}},
        )
        self.assertEqual(403, bypass.status_code, bypass.text)
        self.assertEqual("generation_approval_required", bypass.json()["error"]["code"])
        legacy = self.harness.store.enqueue(
            user_id="alice",
            kind="music.generate",
            payload={},
        )
        self.harness.store.request_cancel_for_user(user_id="alice", job_id=legacy.id)
        legacy_retry = await self.client.post(
            f"/v1/gpu/jobs/{legacy.id}/retry",
            headers=headers,
        )
        self.assertEqual(409, legacy_retry.status_code, legacy_retry.text)
        self.assertEqual(
            "generation_approval_required",
            legacy_retry.json()["error"]["code"],
        )

        hidden = await self.client.get(
            f"/v1/projects/{project_id}/generation",
            headers=self._headers("bob"),
        )
        self.assertEqual(404, hidden.status_code, hidden.text)

        overview = await self.client.get(
            f"/v1/projects/{project_id}/generation",
            headers=headers,
        )
        self.assertEqual(200, overview.status_code, overview.text)
        candidate = overview.json()["candidates"][0]
        self.assertEqual("heartmula_3b", candidate["backend_id"])
        self.assertEqual("text2music", candidate["request"]["operation"])
        self.assertEqual([100, 8019], [take["seed"] for take in candidate["request"]["takes"]])
        exact = {
            "backend_id": candidate["backend_id"],
            "request_checksum": candidate["request_checksum"],
        }

        first = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals",
            headers=headers,
            json=exact,
        )
        self.assertEqual(201, first.status_code, first.text)
        first_id = first.json()["approval_id"]
        rejected = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals/{first_id}/decision",
            headers=headers,
            json={**exact, "approved": False},
        )
        self.assertEqual("rejected", rejected.json()["decision"])
        denied = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**exact, "approval_id": first_id},
        )
        self.assertEqual(409, denied.status_code, denied.text)
        self.assertEqual("generation_approval_required", denied.json()["error"]["code"])

        second = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals",
            headers=headers,
            json=exact,
        )
        second_id = second.json()["approval_id"]
        approved = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals/{second_id}/decision",
            headers=headers,
            json={**exact, "approved": True},
        )
        self.assertEqual("approved", approved.json()["decision"])

        stale = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={
                "backend_id": candidate["backend_id"],
                "request_checksum": "b" * 64,
                "approval_id": second_id,
            },
        )
        self.assertEqual(409, stale.status_code, stale.text)
        self.assertEqual("generation_contract_stale", stale.json()["error"]["code"])

        submitted = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**exact, "approval_id": second_id},
        )
        self.assertEqual(202, submitted.status_code, submitted.text)
        duplicate = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**exact, "approval_id": second_id},
        )
        self.assertEqual(submitted.json()["id"], duplicate.json()["id"])
        job_id = submitted.json()["id"]

        replay = await self.client.get(
            f"/v1/gpu/jobs/{job_id}/events/replay?after=0&limit=2",
            headers=headers,
        )
        self.assertEqual(200, replay.status_code, replay.text)
        self.assertEqual(job_id, replay.json()["job"]["id"])
        self.assertEqual("job.queued", replay.json()["items"][0]["event_type"])

        await self.client.delete(f"/v1/gpu/jobs/{job_id}", headers=headers)
        for _ in range(100):
            current = await self.client.get(f"/v1/gpu/jobs/{job_id}", headers=headers)
            if current.json()["state"] == "cancelled":
                break
            await asyncio.sleep(0.01)
        self.assertEqual("cancelled", current.json()["state"])

        retried = await self.client.post(
            f"/v1/gpu/jobs/{job_id}/retry",
            headers=headers,
        )
        self.assertEqual(202, retried.status_code, retried.text)
        repeated_retry = await self.client.post(
            f"/v1/gpu/jobs/{job_id}/retry",
            headers=headers,
        )
        self.assertEqual(retried.json()["id"], repeated_retry.json()["id"])
        await self.client.delete(
            f"/v1/gpu/jobs/{retried.json()['id']}",
            headers=headers,
        )

    async def test_fake_generation_publishes_tenant_scoped_playable_takes(self) -> None:
        cast(FakeRunner, self.harness.runner)._job_seconds = 0.01
        project_id = self._create_fake_generation_project()
        headers = self._headers("alice")
        overview = await self.client.get(
            f"/v1/projects/{project_id}/generation",
            headers=headers,
        )
        self.assertEqual(200, overview.status_code, overview.text)
        candidate = next(
            item for item in overview.json()["candidates"] if item["backend_id"] == "fake_studio"
        )
        self.assertEqual("development_only", candidate["release_status"])
        exact = {
            "backend_id": candidate["backend_id"],
            "request_checksum": candidate["request_checksum"],
        }
        proposed = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals",
            headers=headers,
            json=exact,
        )
        approval_id = proposed.json()["approval_id"]
        approved = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals/{approval_id}/decision",
            headers=headers,
            json={**exact, "approved": True},
        )
        self.assertEqual("approved", approved.json()["decision"])
        submitted = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**exact, "approval_id": approval_id},
        )
        self.assertEqual(202, submitted.status_code, submitted.text)
        job_id = submitted.json()["id"]
        for _ in range(300):
            current = await self.client.get(f"/v1/gpu/jobs/{job_id}", headers=headers)
            if current.json()["state"] == "succeeded":
                break
            await asyncio.sleep(0.01)
        self.assertEqual("succeeded", current.json()["state"], current.text)

        page = await self.client.get(
            f"/v1/projects/{project_id}/takes?limit=2",
            headers=headers,
        )
        self.assertEqual(200, page.status_code, page.text)
        self.assertEqual(2, len(page.json()["items"]))
        for take in page.json()["items"]:
            self.assertEqual(job_id, take["source_job_id"])
            self.assertTrue(take["manifest"]["environment"]["synthetic"])
            audio = await self.client.get(
                f"/v1/artifacts/{take['audio_artifact']['id']}",
                headers=headers,
            )
            self.assertEqual(200, audio.status_code, audio.text)
            self.assertEqual("audio/wav", audio.headers["Content-Type"])
            self.assertEqual(
                take["audio_artifact"]["sha256"],
                hashlib.sha256(audio.content).hexdigest(),
            )
            hidden_audio = await self.client.get(
                f"/v1/artifacts/{take['audio_artifact']['id']}",
                headers=self._headers("bob"),
            )
            self.assertEqual(404, hidden_audio.status_code, hidden_audio.text)

        hidden = await self.client.get(
            f"/v1/projects/{project_id}/takes",
            headers=self._headers("bob"),
        )
        self.assertEqual(404, hidden.status_code, hidden.text)
        invalid = await self.client.get(
            f"/v1/projects/{project_id}/takes?cursor=not-a-cursor",
            headers=headers,
        )
        self.assertEqual(400, invalid.status_code, invalid.text)
        self.assertEqual("invalid_cursor", invalid.json()["error"]["code"])

    async def test_blind_evaluation_api_keeps_synthetic_ratings_out_of_native_claims(
        self,
    ) -> None:
        cast(FakeRunner, self.harness.runner)._job_seconds = 0.01
        project_id = self._create_fake_generation_project()
        headers = self._headers("alice")
        benchmark = await self.client.get("/v1/evaluations/benchmark", headers=headers)
        self.assertEqual(200, benchmark.status_code, benchmark.text)
        self.assertEqual(216, benchmark.json()["coverage"]["case_count"])

        experiment = await self.client.post(
            "/v1/evaluations/experiments",
            headers=headers,
            json={
                "experiment_id": "exp_api_eval",
                "dataset_id": benchmark.json()["dataset_id"],
                "dataset_checksum": benchmark.json()["checksum"],
                "subset": "evaluation",
                "arms": ["focused_repair", "regenerate_all"],
                "hypothesis": "Focused repair preserves context.",
                "primary_outcome": "overall_preference",
                "population": "consenting adult native Vietnamese speakers",
                "confidence_level": 0.95,
                "minimum_native_ratings_per_pair": 3,
                "random_seed": 10,
            },
        )
        self.assertEqual(201, experiment.status_code, experiment.text)

        overview = await self.client.get(
            f"/v1/projects/{project_id}/generation",
            headers=headers,
        )
        candidate = next(
            item for item in overview.json()["candidates"] if item["backend_id"] == "fake_studio"
        )
        exact = {
            "backend_id": candidate["backend_id"],
            "request_checksum": candidate["request_checksum"],
        }
        proposed = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals",
            headers=headers,
            json=exact,
        )
        approval_id = proposed.json()["approval_id"]
        await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals/{approval_id}/decision",
            headers=headers,
            json={**exact, "approved": True},
        )
        submitted = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**exact, "approval_id": approval_id},
        )
        for _ in range(300):
            current = await self.client.get(
                f"/v1/gpu/jobs/{submitted.json()['id']}",
                headers=headers,
            )
            if current.json()["state"] == "succeeded":
                break
            await asyncio.sleep(0.01)
        self.assertEqual("succeeded", current.json()["state"])
        takes = (
            await self.client.get(
                f"/v1/projects/{project_id}/takes?limit=2",
                headers=headers,
            )
        ).json()["items"]

        registered: list[dict[str, object]] = []
        for take, arm, candidate_id in zip(
            takes,
            ("focused_repair", "regenerate_all"),
            ("candidate_api_focus", "candidate_api_regenerate"),
            strict=True,
        ):
            response = await self.client.post(
                "/v1/evaluations/experiments/exp_api_eval/candidates",
                headers=headers,
                json={
                    "candidate_id": candidate_id,
                    "case_id": "s10_vi_097",
                    "arm": arm,
                    "project_id": str(project_id),
                    "take_id": take["id"],
                },
            )
            self.assertEqual(201, response.status_code, response.text)
            registered.append(response.json())

        assignment = await self.client.post(
            "/v1/evaluations/experiments/exp_api_eval/assignments",
            headers=headers,
            json={
                "assignment_id": "assignment_api_eval",
                "pair_id": "pair_api_eval",
                "case_id": "s10_vi_097",
                "reviewer_id": "reviewer_api_eval",
                "first_candidate_id": registered[0]["candidate_id"],
                "second_candidate_id": registered[1]["candidate_id"],
            },
        )
        self.assertEqual(201, assignment.status_code, assignment.text)
        self.assertNotIn("candidate_api", assignment.text)
        self.assertEqual(["sample_a", "sample_b"], assignment.json()["samples"])

        first_audio = await self.client.get(
            "/v1/evaluations/assignments/assignment_api_eval/samples/sample_a",
            headers=headers,
            params={"reviewer_id": "reviewer_api_eval"},
        )
        second_audio = await self.client.get(
            "/v1/evaluations/assignments/assignment_api_eval/samples/sample_b",
            headers=headers,
            params={"reviewer_id": "reviewer_api_eval"},
        )
        self.assertEqual(200, first_audio.status_code, first_audio.text)
        self.assertEqual(200, second_audio.status_code, second_audio.text)
        self.assertNotEqual(first_audio.content, second_audio.content)

        score = {
            "intelligibility": 4,
            "tone": 4,
            "phrasing": 4,
            "singability": 4,
            "structure": 4,
        }
        invalid_rating = await self.client.post(
            "/v1/evaluations/assignments/assignment_api_eval/rating",
            headers=headers,
            json={
                "rating_id": "rating_api_invalid",
                "reviewer_id": "reviewer_api_eval",
                "source": "invented_source",
                "reviewer_region": None,
                "consented": True,
                "preference": "invented_preference",
                "sample_a_scores": score,
                "sample_b_scores": score,
                "note": None,
            },
        )
        self.assertEqual(422, invalid_rating.status_code, invalid_rating.text)
        self.assertEqual("invalid_evaluation_rating", invalid_rating.json()["error"]["code"])
        rating = await self.client.post(
            "/v1/evaluations/assignments/assignment_api_eval/rating",
            headers=headers,
            json={
                "rating_id": "rating_api_eval",
                "reviewer_id": "reviewer_api_eval",
                "source": "synthetic",
                "reviewer_region": None,
                "consented": True,
                "preference": "sample_a",
                "sample_a_scores": score,
                "sample_b_scores": score,
                "note": None,
            },
        )
        self.assertEqual(201, rating.status_code, rating.text)
        self.assertFalse(rating.json()["claim_eligible"])
        duplicate = await self.client.post(
            "/v1/evaluations/assignments/assignment_api_eval/rating",
            headers=headers,
            json={
                "rating_id": "rating_api_other",
                "reviewer_id": "reviewer_api_eval",
                "source": "synthetic",
                "reviewer_region": None,
                "consented": True,
                "preference": "tie",
                "sample_a_scores": score,
                "sample_b_scores": score,
                "note": None,
            },
        )
        self.assertEqual(409, duplicate.status_code, duplicate.text)

        report = await self.client.post(
            "/v1/evaluations/experiments/exp_api_eval/reports",
            headers=headers,
            json={"report_id": "report_api_eval"},
        )
        self.assertEqual(201, report.status_code, report.text)
        self.assertFalse(report.json()["payload"]["claim_eligible"])
        self.assertEqual(0, report.json()["payload"]["eligible_native_rating_count"])
        self.assertIn("no Vietnamese quality claim", report.json()["markdown"])

        hidden = await self.client.get(
            "/v1/evaluations/experiments/exp_api_eval",
            headers=self._headers("bob"),
        )
        self.assertEqual(404, hidden.status_code, hidden.text)

    async def test_focused_iteration_requires_exact_approval_and_recovers_cancel(self) -> None:
        cast(FakeRunner, self.harness.runner)._job_seconds = 0.01
        project_id = self._create_fake_generation_project()
        headers = self._headers("alice")
        overview = await self.client.get(
            f"/v1/projects/{project_id}/generation",
            headers=headers,
        )
        candidate = next(
            item for item in overview.json()["candidates"] if item["backend_id"] == "fake_studio"
        )
        generation_exact = {
            "backend_id": candidate["backend_id"],
            "request_checksum": candidate["request_checksum"],
        }
        proposed = await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals",
            headers=headers,
            json=generation_exact,
        )
        generation_approval = proposed.json()["approval_id"]
        await self.client.post(
            f"/v1/projects/{project_id}/generation/approvals/{generation_approval}/decision",
            headers=headers,
            json={**generation_exact, "approved": True},
        )
        generated = await self.client.post(
            f"/v1/projects/{project_id}/generation/jobs",
            headers=headers,
            json={**generation_exact, "approval_id": generation_approval},
        )
        for _ in range(300):
            root_state = self.harness.store.get(generated.json()["id"]).state.value
            if root_state in {"succeeded", "failed", "dead_lettered"}:
                break
            await asyncio.sleep(0.01)
        self.assertEqual("succeeded", root_state)
        takes = await self.client.get(
            f"/v1/projects/{project_id}/takes?limit=2",
            headers=headers,
        )
        source = takes.json()["items"][0]
        source_audio = await self.client.get(
            f"/v1/artifacts/{source['audio_artifact']['id']}",
            headers=headers,
        )
        review_body = {
            "requested_operation": "regenerate_section",
            "start_seconds": 5.0,
            "end_seconds": 10.0,
            "section_id": "sec_chorus",
            "instruction": "Make the chorus brighter while preserving every other sample.",
            "seed": 901,
            "reference_take_id": None,
        }
        reviewed = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/review",
            headers=headers,
            json=review_body,
        )
        self.assertEqual(200, reviewed.status_code, reviewed.text)
        iteration = reviewed.json()
        self.assertEqual("local_edit", iteration["plan"]["execution_mode"])
        self.assertEqual("repaint", iteration["plan"]["executed_operation"])
        self.assertIsNone(iteration["approval"])
        exact: dict[str, object] = {
            **review_body,
            "request_checksum": iteration["request_checksum"],
        }

        stale = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/approvals",
            headers=headers,
            json={**exact, "request_checksum": "b" * 64},
        )
        self.assertEqual(409, stale.status_code, stale.text)
        proposed_iteration = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/approvals",
            headers=headers,
            json=exact,
        )
        self.assertEqual(201, proposed_iteration.status_code, proposed_iteration.text)
        approval_id = proposed_iteration.json()["approval_id"]
        approved = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/approvals/{approval_id}/decision",
            headers=headers,
            json={**exact, "approved": True},
        )
        self.assertEqual("approved", approved.json()["decision"])

        cast(FakeRunner, self.harness.runner)._job_seconds = 1.0
        submitted = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/jobs",
            headers=headers,
            json={**exact, "approval_id": approval_id},
        )
        self.assertEqual(202, submitted.status_code, submitted.text)
        cancelled = await self.client.delete(
            f"/v1/gpu/jobs/{submitted.json()['id']}",
            headers=headers,
        )
        self.assertIn(cancelled.json()["state"], {"queued", "running", "cancelled"})
        for _ in range(300):
            cancelled_state = self.harness.store.get(submitted.json()["id"]).state.value
            if cancelled_state == "cancelled":
                break
            await asyncio.sleep(0.01)
        self.assertEqual("cancelled", cancelled_state)
        cast(FakeRunner, self.harness.runner)._job_seconds = 0.01
        retried = await self.client.post(
            f"/v1/gpu/jobs/{submitted.json()['id']}/retry",
            headers=headers,
        )
        self.assertEqual(202, retried.status_code, retried.text)
        for _ in range(300):
            retry_state = self.harness.store.get(retried.json()["id"]).state.value
            if retry_state in {"succeeded", "failed", "dead_lettered"}:
                break
            await asyncio.sleep(0.01)
        self.assertEqual("succeeded", retry_state)

        all_takes: list[dict[str, object]] = []
        cursor: str | None = None
        while True:
            suffix = f"&cursor={cursor}" if cursor is not None else ""
            page = await self.client.get(
                f"/v1/projects/{project_id}/takes?limit=2{suffix}",
                headers=headers,
            )
            all_takes.extend(page.json()["items"])
            cursor = page.json()["next_cursor"]
            if cursor is None:
                break
        derived = next(item for item in all_takes if item["parent_take_id"] == source["id"])
        self.assertEqual(source["id"], derived["root_take_id"])
        self.assertEqual(1, derived["lineage_depth"])
        self.assertEqual("regenerate_section", derived["requested_operation"])
        self.assertEqual("repaint", derived["executed_operation"])
        source_after = await self.client.get(
            f"/v1/artifacts/{source['audio_artifact']['id']}",
            headers=headers,
        )
        self.assertEqual(source_audio.content, source_after.content)
        context = await self.client.get(
            f"/v1/projects/{project_id}/takes/{source['id']}/edit-context",
            headers=headers,
        )
        self.assertEqual(200, context.status_code, context.text)
        self.assertEqual(120, len(context.json()["waveform_peaks"]))
        self.assertIn("repaint", context.json()["supported_operations"])
        self.assertTrue(context.json()["local_edit_available"])
        self.assertGreater(len(context.json()["timeline"]["sections"]), 1)

        for item in (source, derived):
            manifest = await self.client.get(
                f"/v1/projects/{project_id}/takes/{item['id']}/export?format=manifest",
                headers=headers,
            )
            self.assertEqual(200, manifest.status_code, manifest.text)
            self.assertEqual(
                hashlib.sha256(manifest.content).hexdigest(),
                manifest.headers["X-Export-SHA256"],
            )
            self.assertNotIn(str(self.root), manifest.text)
        wav_export = await self.client.get(
            f"/v1/projects/{project_id}/takes/{source['id']}/export?format=wav",
            headers=headers,
        )
        self.assertEqual(source_audio.content, wav_export.content)
        for format_name, media_type in (("flac", "audio/flac"), ("mp3", "audio/mpeg")):
            exported = await self.client.get(
                f"/v1/projects/{project_id}/takes/{derived['id']}/export?format={format_name}",
                headers=headers,
            )
            self.assertEqual(200, exported.status_code, exported.text)
            self.assertEqual(media_type, exported.headers["Content-Type"])
            self.assertEqual(
                hashlib.sha256(exported.content).hexdigest(),
                exported.headers["X-Export-SHA256"],
            )
        unavailable_alignment = await self.client.get(
            f"/v1/projects/{project_id}/takes/{source['id']}/export?format=lrc",
            headers=headers,
        )
        self.assertEqual(409, unavailable_alignment.status_code, unavailable_alignment.text)
        self.assertEqual("alignment_unavailable", unavailable_alignment.json()["error"]["code"])
        hidden = await self.client.post(
            f"/v1/projects/{project_id}/takes/{source['id']}/iterations/review",
            headers=self._headers("bob"),
            json=review_body,
        )
        self.assertEqual(404, hidden.status_code, hidden.text)

    async def test_cross_tenant_job_access_matches_missing_job(self) -> None:
        created = await self._submit("alice", idempotency_key="alice-one")
        self.assertEqual(202, created.status_code, created.text)
        job_id = str(created.json()["id"])
        self.assertEqual(0, created.json()["attempt_count"])
        self.assertEqual(3, created.json()["max_attempts"])

        responses = (
            await self.client.get(
                "/v1/gpu/jobs/missing",
                headers=self._headers("bob"),
            ),
            await self.client.get(
                f"/v1/gpu/jobs/{job_id}",
                headers=self._headers("bob"),
            ),
            await self.client.delete(
                "/v1/gpu/jobs/missing",
                headers=self._headers("bob"),
            ),
            await self.client.delete(
                f"/v1/gpu/jobs/{job_id}",
                headers=self._headers("bob"),
            ),
        )
        for response in responses:
            self.assertEqual(404, response.status_code)
            self.assertEqual("job_not_found", response.json()["error"]["code"])
            self.assertEqual(
                response.headers["X-Request-ID"], response.json()["error"]["request_id"]
            )

        owner_get = await self.client.get(
            f"/v1/gpu/jobs/{job_id}",
            headers=self._headers("alice"),
        )
        self.assertEqual(200, owner_get.status_code, owner_get.text)
        self.assertFalse(owner_get.json()["cancel_requested"])
        self.assertNotIn("lease_owner", owner_get.json())
        self.assertNotIn("lease_token", owner_get.json())

    async def test_session_and_project_dashboard_are_tenant_scoped(self) -> None:
        session = await self.client.get(
            "/v1/session",
            headers=self._headers("alice"),
        )
        self.assertEqual(200, session.status_code, session.text)
        self.assertEqual(
            {
                "user_id": "alice",
                "subject": "alice",
                "authentication_method": "development_header",
                "csrf_token": None,
            },
            session.json(),
        )

        created = await self.client.post(
            "/v1/projects",
            headers=self._headers("alice"),
            json={"title": "First light"},
        )
        self.assertEqual(201, created.status_code, created.text)
        created_id = str(created.json()["id"])
        self.assertEqual("First light", created.json()["title"])

        self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Second song",
            project_id=ProjectId("prj_second_song"),
            created_at=created.json()["created_at"] + 1,
        )
        self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Third song",
            project_id=ProjectId("prj_third_song"),
            created_at=created.json()["created_at"] + 2,
        )
        self.project_repository.create_project(
            owner_id=UserId("bob"),
            title="Private song",
            project_id=ProjectId("prj_private_song"),
            created_at=created.json()["created_at"] + 3,
        )

        first_page = await self.client.get(
            "/v1/projects?limit=2",
            headers=self._headers("alice"),
        )
        self.assertEqual(200, first_page.status_code, first_page.text)
        self.assertEqual(
            [created_id, "prj_second_song"],
            [item["id"] for item in first_page.json()["items"]],
        )
        cursor = str(first_page.json()["next_cursor"])
        second_page = await self.client.get(
            f"/v1/projects?limit=2&cursor={cursor}",
            headers=self._headers("alice"),
        )
        self.assertEqual(
            ["prj_third_song"],
            [item["id"] for item in second_page.json()["items"]],
        )
        self.assertIsNone(second_page.json()["next_cursor"])

        detail = await self.client.get(
            f"/v1/projects/{created_id}",
            headers=self._headers("alice"),
        )
        self.assertEqual(200, detail.status_code, detail.text)
        self.assertEqual(created_id, detail.json()["project"]["id"])
        self.assertEqual([], detail.json()["selections"])

        for path in (
            f"/v1/projects/{created_id}",
            "/v1/projects/prj_missing_song",
        ):
            hidden = await self.client.get(path, headers=self._headers("bob"))
            self.assertEqual(404, hidden.status_code, hidden.text)
            self.assertEqual("project_not_found", hidden.json()["error"]["code"])

        foreign_cursor = await self.client.get(
            f"/v1/projects?limit=2&cursor={cursor}",
            headers=self._headers("bob"),
        )
        self.assertEqual(400, foreign_cursor.status_code, foreign_cursor.text)
        self.assertEqual("invalid_cursor", foreign_cursor.json()["error"]["code"])

        invalid = await self.client.post(
            "/v1/projects",
            headers=self._headers("alice"),
            json={"title": "   "},
        )
        self.assertEqual(422, invalid.status_code, invalid.text)
        self.assertEqual("invalid_project", invalid.json()["error"]["code"])

        renamed = await self.client.patch(
            f"/v1/projects/{created_id}",
            headers=self._headers("alice"),
            json={"title": "  First light renamed  "},
        )
        self.assertEqual(200, renamed.status_code, renamed.text)
        self.assertEqual("First light renamed", renamed.json()["title"])
        invalid_rename = await self.client.patch(
            f"/v1/projects/{created_id}",
            headers=self._headers("alice"),
            json={"title": "   "},
        )
        self.assertEqual(422, invalid_rename.status_code, invalid_rename.text)
        hidden_rename = await self.client.patch(
            f"/v1/projects/{created_id}",
            headers=self._headers("bob"),
            json={"title": "Stolen"},
        )
        hidden_delete = await self.client.delete(
            f"/v1/projects/{created_id}",
            headers=self._headers("bob"),
        )
        for response in (hidden_rename, hidden_delete):
            self.assertEqual(404, response.status_code, response.text)
            self.assertEqual("project_not_found", response.json()["error"]["code"])

        deleted = await self.client.delete(
            f"/v1/projects/{created_id}",
            headers=self._headers("alice"),
        )
        self.assertEqual(204, deleted.status_code, deleted.text)
        self.assertEqual("", deleted.text)
        deleted_detail = await self.client.get(
            f"/v1/projects/{created_id}",
            headers=self._headers("alice"),
        )
        self.assertEqual(404, deleted_detail.status_code, deleted_detail.text)
        active_projects = await self.client.get(
            "/v1/projects?limit=2",
            headers=self._headers("alice"),
        )
        self.assertNotIn(
            created_id,
            [item["id"] for item in active_projects.json()["items"]],
        )

    async def test_cookie_session_mutations_require_exact_csrf_token(self) -> None:
        injected_settings = replace(self.settings, api_auth_mode="injected")
        session_token = "opaque-cookie-session-token"
        csrf_token = "csrf-exact-token-with-safe-length"
        authenticator = StaticCookieSessionAuthenticator(
            {
                session_token: BrowserSession(
                    UserId("usr_cookie"),
                    "session-subject",
                    csrf_token,
                )
            }
        )
        app = create_app(
            injected_settings,
            self.harness,
            authenticator,
            project_repository=self.project_repository,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            cookies={"melqivra_session": session_token},
        ) as client:
            session = await client.get("/v1/session")
            self.assertEqual(200, session.status_code, session.text)
            self.assertEqual(csrf_token, session.json()["csrf_token"])
            self.assertEqual("cookie_session", session.json()["authentication_method"])
            openapi = (await client.get("/openapi.json")).json()
            self.assertEqual(
                {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "melqivra_session",
                    "description": "Deployment-issued secure HttpOnly browser session",
                },
                openapi["components"]["securitySchemes"]["BrowserSessionCookie"],
            )
            self.assertEqual(
                [{"BrowserSessionCookie": []}],
                openapi["paths"]["/v1/projects"]["post"]["security"],
            )

            missing = await client.post("/v1/projects", json={"title": "Blocked"})
            wrong = await client.post(
                "/v1/projects",
                headers={"X-CSRF-Token": "wrong-token", "X-User-Id": "usr_cookie"},
                json={"title": "Blocked"},
            )
            for response in (missing, wrong):
                self.assertEqual(403, response.status_code, response.text)
                self.assertEqual("csrf_validation_failed", response.json()["error"]["code"])

            accepted = await client.post(
                "/v1/projects",
                headers={"X-CSRF-Token": csrf_token, "X-User-Id": "usr_bob"},
                json={"title": "Allowed"},
            )
            self.assertEqual(201, accepted.status_code, accepted.text)

    async def test_project_delete_is_refused_while_agent_turn_is_active(self) -> None:
        project = self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Busy conversation",
            project_id=ProjectId("prj_busy_chat"),
            created_at=1.0,
        )
        self.chat_repository.get_or_create_conversation(
            owner_id=UserId("alice"),
            project_id=project.id,
        )
        self.chat_repository.begin_user_turn(
            owner_id=UserId("alice"),
            project_id=project.id,
            content="Keep planning",
            client_message_id="msg_busy_delete",
            lease_seconds=30.0,
        )

        response = await self.client.delete(
            f"/v1/projects/{project.id}",
            headers=self._headers("alice"),
        )
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("project_busy", response.json()["error"]["code"])
        self.assertEqual(
            project,
            self.project_repository.get_project(
                owner_id=UserId("alice"),
                project_id=project.id,
            ),
        )

    async def test_durable_chat_cards_replay_idempotently_and_isolate_tenants(self) -> None:
        project = self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Durable chat",
            project_id=ProjectId("prj_api_chat"),
            created_at=1.0,
        )
        headers = self._headers("alice")
        submitted = await self.client.post(
            f"/v1/projects/{project.id}/chat/messages",
            headers=headers,
            json={
                "content": "Prepare a safe brief revision.",
                "client_message_id": "msg_api_chat",
            },
        )
        self.assertEqual(202, submitted.status_code, submitted.text)
        turn_id = str(submitted.json()["turn_id"])
        self.assertFalse(submitted.json()["replayed"])

        conversation: dict[str, object] = {}
        for _ in range(40):
            poll = await self.client.get(
                f"/v1/projects/{project.id}/chat/events?after=0&limit=1",
                headers=headers,
            )
            self.assertEqual(200, poll.status_code, poll.text)
            conversation = poll.json()["conversation"]
            if conversation["active_turn_id"] is None:
                break
            await asyncio.sleep(0.05)

        replayed_events: list[dict[str, object]] = []
        cursor = "0"
        while True:
            replay = await self.client.get(
                f"/v1/projects/{project.id}/chat/events?after={cursor}&limit=2",
                headers=headers,
            )
            self.assertEqual(200, replay.status_code, replay.text)
            replayed_events.extend(replay.json()["items"])
            conversation = replay.json()["conversation"]
            next_cursor = replay.json()["next_cursor"]
            if next_cursor is None:
                break
            cursor = str(next_cursor)

        self.assertIsNone(conversation["active_turn_id"])
        event_types = [event["event_type"] for event in replayed_events]
        self.assertEqual(
            [
                "user_message",
                "proposal",
                "diff",
                "approval",
                "result",
                "warning",
                "error",
            ],
            event_types[:7],
        )
        self.assertEqual("text", event_types[-1])
        self.assertTrue(all(event_type == "text_delta" for event_type in event_types[7:-1]))
        self.assertEqual(
            list(range(1, len(replayed_events) + 1)),
            [event["sequence"] for event in replayed_events],
        )
        final_payload = cast(dict[str, object], replayed_events[-1]["payload"])
        delta_payloads = [
            cast(dict[str, object], event["payload"])
            for event in replayed_events
            if event["event_type"] == "text_delta"
        ]
        self.assertEqual(
            final_payload["text"],
            "".join(str(payload["text"]) for payload in delta_payloads),
        )
        self.assertTrue(all(len(str(payload["text"]).split()) <= 1 for payload in delta_payloads))
        duplicate = await self.client.post(
            f"/v1/projects/{project.id}/chat/messages",
            headers=headers,
            json={
                "content": "Prepare a safe brief revision.",
                "client_message_id": "msg_api_chat",
            },
        )
        self.assertEqual(202, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()["replayed"])
        self.assertEqual(turn_id, duplicate.json()["turn_id"])
        conflict = await self.client.post(
            f"/v1/projects/{project.id}/chat/messages",
            headers=headers,
            json={
                "content": "Different content",
                "client_message_id": "msg_api_chat",
            },
        )
        self.assertEqual(409, conflict.status_code, conflict.text)
        self.assertEqual("chat_idempotency_conflict", conflict.json()["error"]["code"])

        foreign = await self.client.get(
            f"/v1/projects/{project.id}/chat/events?after=0",
            headers=self._headers("bob"),
        )
        self.assertEqual(404, foreign.status_code, foreign.text)
        self.assertEqual("project_not_found", foreign.json()["error"]["code"])

        invalid_cursor = await self.client.get(
            f"/v1/projects/{project.id}/chat/events?after=private",
            headers=headers,
        )
        self.assertEqual(400, invalid_cursor.status_code, invalid_cursor.text)
        self.assertEqual("invalid_chat_cursor", invalid_cursor.json()["error"]["code"])

        blank = await self.client.post(
            f"/v1/projects/{project.id}/chat/messages",
            headers=headers,
            json={"content": "   ", "client_message_id": "msg_blank"},
        )
        self.assertEqual(422, blank.status_code, blank.text)
        self.assertEqual("invalid_chat_message", blank.json()["error"]["code"])

    async def test_revision_editor_contract_preserves_history_locks_and_drafts(self) -> None:
        project = self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Revision studio",
            project_id=ProjectId("prj_revision_studio"),
            created_at=1.0,
        )
        headers = self._headers("alice")
        brief = {
            "id": "doc_brief",
            "concept": "A warm sunrise",
            "audience": "general",
            "language": "vi",
            "genres": ["acoustic"],
            "moods": ["hopeful"],
            "tempo_bpm": 88,
            "duration_seconds": 120.0,
            "vocal": "duet",
            "references": [],
            "exclusions": [],
            "user_lyrics": None,
            "lyrics_rights": "user_original",
            "style_description": "warm guitar",
        }
        empty = await self.client.get(
            f"/v1/projects/{project.id}/documents/brief",
            headers=headers,
        )
        self.assertEqual(200, empty.status_code, empty.text)
        self.assertIsNone(empty.json()["working"])

        first = await self.client.post(
            f"/v1/projects/{project.id}/documents/brief/revisions",
            headers=headers,
            json={
                "payload": brief,
                "expected_working_revision_id": None,
                "reason": "initial browser brief",
            },
        )
        self.assertEqual(201, first.status_code, first.text)
        first_id = str(first.json()["working_revision_id"])
        self.assertEqual("A warm sunrise", first.json()["working"]["payload"]["concept"])

        stale = await self.client.post(
            f"/v1/projects/{project.id}/documents/brief/revisions",
            headers=headers,
            json={
                "payload": {**brief, "concept": "Unsaved local draft"},
                "expected_working_revision_id": None,
                "reason": "stale browser edit",
            },
        )
        self.assertEqual(409, stale.status_code, stale.text)
        self.assertEqual("revision_conflict", stale.json()["error"]["code"])
        self.assertEqual(
            first_id,
            stale.json()["error"]["details"]["latest_working_revision_id"],
        )

        second = await self.client.post(
            f"/v1/projects/{project.id}/documents/brief/revisions",
            headers=headers,
            json={
                "payload": {**brief, "concept": "A brighter sunrise"},
                "expected_working_revision_id": first_id,
                "reason": "revise browser brief",
            },
        )
        self.assertEqual(201, second.status_code, second.text)
        second_id = str(second.json()["working_revision_id"])
        accepted = await self.client.post(
            f"/v1/projects/{project.id}/documents/brief/accept",
            headers=headers,
            json={
                "revision_id": first_id,
                "expected_working_revision_id": second_id,
            },
        )
        self.assertEqual(200, accepted.status_code, accepted.text)
        self.assertEqual(first_id, accepted.json()["accepted_revision_id"])

        restored = await self.client.post(
            f"/v1/projects/{project.id}/documents/brief/restore",
            headers=headers,
            json={
                "revision_id": first_id,
                "expected_working_revision_id": second_id,
                "reason": "restore reviewed brief",
            },
        )
        self.assertEqual(201, restored.status_code, restored.text)
        restored_body = restored.json()
        self.assertEqual(3, len(restored_body["history"]))
        self.assertEqual("A warm sunrise", restored_body["working"]["payload"]["concept"])
        self.assertEqual(second_id, restored_body["working"]["parent_revision_id"])
        self.assertEqual(first_id, restored_body["accepted_revision_id"])

        revision = await self.client.get(
            f"/v1/projects/{project.id}/documents/brief/revisions/{first_id}",
            headers=headers,
        )
        self.assertEqual(200, revision.status_code, revision.text)
        self.assertEqual("A warm sunrise", revision.json()["payload"]["concept"])
        hidden = await self.client.get(
            f"/v1/projects/{project.id}/documents/brief",
            headers=self._headers("bob"),
        )
        self.assertEqual(404, hidden.status_code, hidden.text)

        plan_write = await self.client.post(
            f"/v1/projects/{project.id}/documents/generation_plan/revisions",
            headers=headers,
            json={
                "payload": {"id": "doc_plan"},
                "expected_working_revision_id": None,
                "reason": "must stay read only",
            },
        )
        self.assertEqual(409, plan_write.status_code, plan_write.text)
        self.assertEqual("document_read_only", plan_write.json()["error"]["code"])

    async def test_locked_lyrics_require_unlock_before_content_changes(self) -> None:
        project = self.project_repository.create_project(
            owner_id=UserId("alice"),
            title="Locked lyrics",
            project_id=ProjectId("prj_locked_lyrics"),
            created_at=1.0,
        )
        path = f"/v1/projects/{project.id}/documents/lyrics/revisions"
        lyrics = {
            "id": "doc_lyrics",
            "language": "vi",
            "source_rights": "user_original",
            "lines": [
                {
                    "id": "lin_verse_01",
                    "section_id": "sec_verse_1",
                    "text": "Mình đi qua đêm",
                    "locked": True,
                }
            ],
        }
        first = await self.client.post(
            path,
            headers=self._headers("alice"),
            json={
                "payload": lyrics,
                "expected_working_revision_id": None,
                "reason": "initial locked lyrics",
            },
        )
        self.assertEqual(201, first.status_code, first.text)
        first_id = str(first.json()["working_revision_id"])
        rejected = await self.client.post(
            path,
            headers=self._headers("alice"),
            json={
                "payload": {
                    **lyrics,
                    "lines": [{**lyrics["lines"][0], "text": "Không được đổi"}],
                },
                "expected_working_revision_id": first_id,
                "reason": "change locked line",
            },
        )
        self.assertEqual(422, rejected.status_code, rejected.text)
        self.assertEqual("locked_content_changed", rejected.json()["error"]["code"])
        unlocked = await self.client.post(
            path,
            headers=self._headers("alice"),
            json={
                "payload": {
                    **lyrics,
                    "lines": [{**lyrics["lines"][0], "locked": False}],
                },
                "expected_working_revision_id": first_id,
                "reason": "unlock exact line",
            },
        )
        self.assertEqual(201, unlocked.status_code, unlocked.text)

    async def test_project_archive_import_is_atomic_and_conflict_safe(self) -> None:
        source = SqliteProjectRepository(self.root / "archive-source.db")
        owner = UserId("alice")
        project = source.create_project(
            owner_id=owner,
            title="Imported studio",
            project_id=ProjectId("prj_api_import"),
            created_at=1.0,
        )
        revision = source.commit_revision(
            owner_id=owner,
            project_id=project.id,
            document_type=DocumentType.BRIEF,
            payload={"concept": "portable"},
            expected_working_revision_id=None,
            actor="user",
            reason="archive",
            revision_id=RevisionId("rev_api_import"),
            created_at=2.0,
        )
        source.accept_revision(
            owner_id=owner,
            project_id=project.id,
            document_type=DocumentType.BRIEF,
            revision_id=revision.id,
            expected_working_revision_id=revision.id,
        )
        archive_path = self.root / "api-import.melqivra"
        export_project_archive(
            source,
            owner_id=owner,
            project_id=project.id,
            destination=archive_path,
        )
        source.close()
        payload = archive_path.read_bytes()
        imported = await self.client.post(
            "/v1/projects/import",
            headers={**self._headers("alice"), "Content-Type": "application/octet-stream"},
            content=payload,
        )
        self.assertEqual(201, imported.status_code, imported.text)
        self.assertEqual(str(project.id), imported.json()["project"]["id"])
        self.assertEqual(
            str(revision.id),
            imported.json()["selections"][0]["accepted_revision_id"],
        )

        conflict = await self.client.post(
            "/v1/projects/import",
            headers={**self._headers("bob"), "Content-Type": "application/octet-stream"},
            content=payload,
        )
        self.assertEqual(409, conflict.status_code, conflict.text)
        self.assertEqual("project_import_conflict", conflict.json()["error"]["code"])

        corrupt_path = self.root / "api-corrupt.melqivra"
        with zipfile.ZipFile(corrupt_path, "w") as archive:
            archive.writestr(
                "project.json",
                json.dumps(
                    {
                        "archive_version": 1,
                        "project": {
                            "id": "prj_partial_import",
                            "title": "Partial",
                            "created_at": 1,
                        },
                        "revisions": "invalid",
                        "selections": [],
                    }
                ),
            )
        corrupt = await self.client.post(
            "/v1/projects/import",
            headers={**self._headers("alice"), "Content-Type": "application/octet-stream"},
            content=corrupt_path.read_bytes(),
        )
        self.assertEqual(422, corrupt.status_code, corrupt.text)
        with self.assertRaises(KeyError):
            self.project_repository.get_project(
                owner_id=owner,
                project_id=ProjectId("prj_partial_import"),
            )

    async def test_request_ids_authentication_and_validation_errors_are_stable(self) -> None:
        missing = await self.client.get("/v1/gpu/jobs")
        self.assertEqual(401, missing.status_code)
        self.assertEqual("authentication_required", missing.json()["error"]["code"])
        self.assertEqual(missing.headers["X-Request-ID"], missing.json()["error"]["request_id"])

        supplied = await self.client.get(
            "/v1/gpu/jobs",
            headers=self._headers("alice", request_id="client-request-123"),
        )
        self.assertEqual(200, supplied.status_code, supplied.text)
        self.assertEqual("client-request-123", supplied.headers["X-Request-ID"])
        self.assertEqual("nosniff", supplied.headers["X-Content-Type-Options"])
        self.assertEqual("no-store", supplied.headers["Cache-Control"])
        self.assertEqual(
            "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            supplied.headers["Content-Security-Policy"],
        )
        self.assertEqual("same-origin", supplied.headers["Cross-Origin-Resource-Policy"])
        self.assertEqual("no-referrer", supplied.headers["Referrer-Policy"])
        self.assertEqual("DENY", supplied.headers["X-Frame-Options"])
        self.assertNotIn("Content-Security-Policy", (await self.client.get("/healthz")).headers)

        openapi = (await self.client.get("/openapi.json")).json()
        self.assertIn(
            "DevelopmentUserHeader",
            openapi["components"]["securitySchemes"],
        )
        self.assertEqual(
            [{"DevelopmentUserHeader": []}],
            openapi["paths"]["/v1/gpu/jobs"]["get"]["security"],
        )

        unknown = await self.client.get(
            "/v1/unknown",
            headers=self._headers("alice", request_id="route-missing"),
        )
        self.assertEqual(404, unknown.status_code)
        self.assertEqual("route_not_found", unknown.json()["error"]["code"])
        self.assertEqual("route-missing", unknown.json()["error"]["request_id"])

        invalid = await self.client.post(
            "/v1/gpu/jobs",
            headers=self._headers("alice", request_id="unsafe request\nvalue"),
            json={"kind": "", "payload": {}, "unexpected": True},
        )
        self.assertEqual(422, invalid.status_code)
        self.assertEqual("invalid_request", invalid.json()["error"]["code"])
        self.assertRegex(invalid.headers["X-Request-ID"], r"^req_[0-9a-f]{32}$")

    async def test_raw_request_body_limit_runs_before_json_parsing(self) -> None:
        bounded_settings = replace(
            self.settings,
            api_max_request_body_bytes=self.settings.api_max_job_payload_bytes,
        )
        app = create_app(bounded_settings, self.harness)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            response = await client.post(
                "/v1/gpu/jobs",
                headers={
                    **self._headers("alice", request_id="oversized-body"),
                    "Content-Type": "application/json",
                },
                content=b'{"kind":"unterminated-' + b"x" * 128,
            )

        self.assertEqual(413, response.status_code, response.text)
        self.assertEqual("request_body_too_large", response.json()["error"]["code"])
        self.assertEqual("oversized-body", response.json()["error"]["request_id"])
        self.assertNotIn("invalid_request", response.text)

    async def test_request_rate_quota_is_tenant_scoped_and_emits_standard_headers(
        self,
    ) -> None:
        limiter = InMemoryRateLimiter(
            request_limit=2,
            window_seconds=60,
            clock=lambda: 100.0,
        )
        app = create_app(self.settings, self.harness, rate_limiter=limiter)
        app.state.harness = self.harness
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            first = await client.get("/v1/gpu/jobs", headers=self._headers("alice"))
            second = await client.get("/v1/gpu/jobs", headers=self._headers("alice"))
            exceeded = await client.get("/v1/gpu/jobs", headers=self._headers("alice"))
            independent = await client.get("/v1/gpu/jobs", headers=self._headers("bob"))

        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual("2", first.headers["RateLimit-Limit"])
        self.assertEqual("1", first.headers["RateLimit-Remaining"])
        self.assertEqual("20", first.headers["RateLimit-Reset"])
        self.assertEqual("0", second.headers["RateLimit-Remaining"])
        self.assertEqual(429, exceeded.status_code, exceeded.text)
        self.assertEqual("0", exceeded.headers["RateLimit-Remaining"])
        self.assertEqual("20", exceeded.headers["Retry-After"])
        self.assertEqual(
            "request_rate_quota_exceeded",
            exceeded.json()["error"]["code"],
        )
        self.assertEqual(200, independent.status_code, independent.text)
        self.assertEqual("1", independent.headers["RateLimit-Remaining"])

    async def test_metrics_trace_and_logs_are_bounded_and_content_free(self) -> None:
        telemetry = InMemoryServiceTelemetry(wall_clock=lambda: 100.0)
        app = create_app(self.settings, self.harness, telemetry=telemetry)
        app.state.harness = self.harness
        private_job_id = "job_private_content"
        supplied_trace_id = "1" * 32
        supplied_parent_id = "2" * 16
        with self.assertLogs("melqivra.api", level=logging.INFO) as captured:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                missing = await client.get(
                    f"/v1/gpu/jobs/{private_job_id}",
                    headers={
                        **self._headers("private_user"),
                        "traceparent": (f"00-{supplied_trace_id}-{supplied_parent_id}-00"),
                    },
                )
                metrics = await client.get(
                    "/v1/operations/metrics",
                    headers=self._headers("metrics_reader"),
                )

        self.assertEqual(404, missing.status_code, missing.text)
        returned_traceparent = missing.headers["traceparent"]
        self.assertRegex(
            returned_traceparent,
            rf"^00-{supplied_trace_id}-[0-9a-f]{{16}}-00$",
        )
        self.assertNotIn(supplied_parent_id, returned_traceparent)
        self.assertEqual(200, metrics.status_code, metrics.text)
        metrics_body = metrics.json()
        self.assertEqual(1, metrics_body["schema_version"])
        self.assertGreaterEqual(metrics_body["active_requests"], 1)
        self.assertEqual(1, metrics_body["requests_total"])
        self.assertEqual({"4xx": 1}, metrics_body["responses_by_status_class"])
        self.assertEqual(["gpu_job_item"], list(metrics_body["routes"]))
        serialized_metrics = json.dumps(metrics_body, sort_keys=True)
        self.assertNotIn(private_job_id, serialized_metrics)
        self.assertNotIn("private_user", serialized_metrics)

        self.assertEqual(2, len(captured.records))
        first_record = captured.records[0]
        self.assertEqual("service_request", first_record.getMessage())
        self.assertEqual("gpu_job_item", first_record.route_class)
        self.assertEqual(supplied_trace_id, first_record.trace_id)
        safe_record = {
            key: value
            for key, value in vars(first_record).items()
            if key
            in {
                "duration_milliseconds",
                "http_method",
                "http_status_code",
                "request_id",
                "route_class",
                "trace_id",
            }
        }
        serialized_record = json.dumps(safe_record, sort_keys=True)
        self.assertNotIn(private_job_id, serialized_record)
        self.assertNotIn("private_user", serialized_record)

        invalid_parent = await self.client.get(
            "/healthz",
            headers={
                "traceparent": f"00-{supplied_trace_id}-{'0' * 16}-01",
            },
        )
        self.assertNotIn(supplied_trace_id, invalid_parent.headers["traceparent"])

    async def test_openapi_secures_all_versioned_routes_and_documents_rate_limits(
        self,
    ) -> None:
        schema = (await self.client.get("/openapi.json")).json()
        for path in (
            "/v1/gpu/jobs",
            "/v1/artifacts/{artifact_id}",
            "/v1/operations/metrics",
            "/v1/projects",
            "/v1/projects/{project_id}",
            "/v1/session",
        ):
            with self.subTest(path=path):
                for operation in schema["paths"][path].values():
                    if not isinstance(operation, dict):
                        continue
                    self.assertEqual(
                        [{"DevelopmentUserHeader": []}],
                        operation["security"],
                    )
                    self.assertIn("429", operation["responses"])
        self.assertNotIn("security", schema["paths"]["/healthz"]["get"])

    async def test_api_only_mode_queues_without_claiming_worker_execution(self) -> None:
        api_settings = replace(
            self.settings,
            database_path=Path(self.temporary.name) / "api-only.db",
            api_embedded_worker=False,
            fake_job_seconds=0.01,
        )
        harness = GpuHarness(api_settings)
        app = create_app(api_settings, harness)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                created = await client.post(
                    "/v1/gpu/jobs",
                    headers=self._headers("alice"),
                    json={"kind": "harness.healthcheck", "payload": {}},
                )
                self.assertEqual(202, created.status_code, created.text)
                await asyncio.sleep(0.05)
                observed = await client.get(
                    f"/v1/gpu/jobs/{created.json()['id']}",
                    headers=self._headers("alice"),
                )
                runner = await client.get(
                    "/v1/gpu/runner",
                    headers=self._headers("alice"),
                )

        self.assertEqual("queued", observed.json()["state"])
        self.assertEqual("external", runner.json()["worker_mode"])

    async def test_payload_active_job_and_idempotency_quotas(self) -> None:
        too_large = await self._submit("alice", payload={"text": "x" * 100})
        self.assertEqual(413, too_large.status_code)
        self.assertEqual("payload_too_large", too_large.json()["error"]["code"])

        first = await self._submit("alice", idempotency_key="quota-one")
        second = await self._submit("alice", idempotency_key="quota-two")
        third = await self._submit("alice", idempotency_key="quota-three")
        for response in (first, second, third):
            self.assertEqual(202, response.status_code, response.text)

        replay = await self._submit("alice", idempotency_key="quota-one")
        self.assertEqual(202, replay.status_code, replay.text)
        self.assertEqual(first.json()["id"], replay.json()["id"])

        exceeded = await self._submit("alice", idempotency_key="quota-four")
        self.assertEqual(429, exceeded.status_code)
        self.assertEqual("active_job_quota_exceeded", exceeded.json()["error"]["code"])

        other_tenant = await self._submit("bob", idempotency_key="quota-one")
        self.assertEqual(202, other_tenant.status_code, other_tenant.text)

    async def test_tenant_scoped_cursor_pagination(self) -> None:
        created = [
            await self._submit("alice", idempotency_key=f"page-{index}") for index in range(3)
        ]
        ids = [str(response.json()["id"]) for response in created]
        first = await self.client.get(
            "/v1/gpu/jobs?limit=2",
            headers=self._headers("alice"),
        )
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(ids[:2], [item["id"] for item in first.json()["items"]])
        cursor = str(first.json()["next_cursor"])
        self.assertEqual(ids[1], cursor)

        second = await self.client.get(
            f"/v1/gpu/jobs?limit=2&cursor={cursor}",
            headers=self._headers("alice"),
        )
        self.assertEqual(ids[2:], [item["id"] for item in second.json()["items"]])
        self.assertIsNone(second.json()["next_cursor"])

        cross_tenant = await self.client.get(
            f"/v1/gpu/jobs?limit=2&cursor={cursor}",
            headers=self._headers("bob"),
        )
        self.assertEqual(400, cross_tenant.status_code)
        self.assertEqual("invalid_cursor", cross_tenant.json()["error"]["code"])
        oversized = await self.client.get(
            "/v1/gpu/jobs?limit=3",
            headers=self._headers("alice"),
        )
        self.assertEqual(400, oversized.status_code)
        self.assertEqual("invalid_page_size", oversized.json()["error"]["code"])

    async def test_sse_reconnect_is_durable_and_tenant_scoped(self) -> None:
        event_settings = replace(
            self.settings,
            database_path=Path(self.temporary.name) / "events.db",
            api_sse_poll_seconds=0.01,
            api_sse_keepalive_seconds=0.02,
        )
        event_store = SqliteJobStore(event_settings.database_path)
        event_harness = GpuHarness(event_settings, store=event_store)
        app = create_app(event_settings, event_harness)
        app.state.harness = event_harness
        try:
            job = event_harness.enqueue(
                user_id="alice",
                kind="harness.healthcheck",
                payload={},
            )
            await event_harness.cancel_for_user(user_id="alice", job_id=job.id)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                initial = await client.get(
                    f"/v1/gpu/jobs/{job.id}/events",
                    headers=self._headers("alice"),
                )
                self.assertEqual(200, initial.status_code, initial.text)
                self.assertTrue(initial.headers["content-type"].startswith("text/event-stream"))
                self.assertEqual("no", initial.headers["X-Accel-Buffering"])
                self.assertEqual(["1", "2"], _sse_values(initial.text, "id"))
                self.assertEqual(
                    ["job.queued", "job.cancelled"],
                    _sse_values(initial.text, "event"),
                )
                payloads = [json.loads(value) for value in _sse_values(initial.text, "data")]
                self.assertEqual("cancelled", payloads[-1]["job_state"])

                resumed = await client.get(
                    f"/v1/gpu/jobs/{job.id}/events",
                    headers={**self._headers("alice"), "Last-Event-ID": "1"},
                )
                self.assertEqual(["2"], _sse_values(resumed.text, "id"))

                cross_tenant = await client.get(
                    f"/v1/gpu/jobs/{job.id}/events",
                    headers=self._headers("bob"),
                )
                self.assertEqual(404, cross_tenant.status_code)
                self.assertEqual("job_not_found", cross_tenant.json()["error"]["code"])
                invalid = await client.get(
                    f"/v1/gpu/jobs/{job.id}/events",
                    headers={**self._headers("alice"), "Last-Event-ID": "3"},
                )
                self.assertEqual(400, invalid.status_code)
                self.assertEqual("invalid_event_cursor", invalid.json()["error"]["code"])
        finally:
            await event_harness.close()

    async def test_artifact_download_is_tenant_scoped_and_integrity_safe(self) -> None:
        class Reader:
            def read_for_owner(
                self,
                *,
                owner_id: UserId,
                artifact_id: ArtifactId,
            ) -> ArtifactDownload:
                if owner_id != UserId("alice") or artifact_id != ArtifactId("art_audio"):
                    raise KeyError(str(artifact_id))
                return ArtifactDownload(
                    artifact_id=artifact_id,
                    project_id=ProjectId("prj_song"),
                    media_type="audio/wav",
                    size_bytes=5,
                    sha256="a" * 64,
                    content=b"audio",
                )

        app = create_app(self.settings, self.harness, artifact_reader=Reader())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            owned = await client.get(
                "/v1/artifacts/art_audio",
                headers=self._headers("alice"),
            )
            self.assertEqual(200, owned.status_code, owned.text)
            self.assertEqual(b"audio", owned.content)
            self.assertEqual('"sha256:' + "a" * 64 + '"', owned.headers["etag"])
            cross_tenant = await client.get(
                "/v1/artifacts/art_audio",
                headers=self._headers("bob"),
            )
            missing = await client.get(
                "/v1/artifacts/art_missing",
                headers=self._headers("alice"),
            )
            for response in (cross_tenant, missing):
                self.assertEqual(404, response.status_code)
                self.assertEqual("artifact_not_found", response.json()["error"]["code"])

        class CorruptReader(Reader):
            def read_for_owner(
                self,
                *,
                owner_id: UserId,
                artifact_id: ArtifactId,
            ) -> ArtifactDownload:
                _ = owner_id, artifact_id
                raise ObjectIntegrityError("private storage detail")

        corrupt_app = create_app(
            self.settings,
            self.harness,
            artifact_reader=CorruptReader(),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=corrupt_app),
            base_url="http://testserver",
        ) as client:
            unavailable = await client.get(
                "/v1/artifacts/art_audio",
                headers=self._headers("alice"),
            )
            self.assertEqual(503, unavailable.status_code)
            self.assertEqual("artifact_unavailable", unavailable.json()["error"]["code"])
            self.assertNotIn("private storage detail", unavailable.text)

    async def test_injected_bearer_authenticator_ignores_development_identity(self) -> None:
        injected_settings = replace(self.settings, api_auth_mode="injected")
        token = "test-token-with-safe-length"
        authenticator = StaticBearerAuthenticator({token: UserId("usr_bearer")})
        app = create_app(injected_settings, self.harness, authenticator)
        app.state.harness = self.harness
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            rejected = await client.get(
                "/v1/gpu/jobs",
                headers={"X-User-Id": "usr_bearer"},
            )
            self.assertEqual(401, rejected.status_code)
            accepted = await client.get(
                "/v1/gpu/jobs",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(200, accepted.status_code, accepted.text)
            openapi = (await client.get("/openapi.json")).json()
            self.assertIn("BearerAuth", openapi["components"]["securitySchemes"])

        with self.assertRaisesRegex(RuntimeError, "requires an Authenticator"):
            create_app(injected_settings, self.harness)


if __name__ == "__main__":
    unittest.main()
