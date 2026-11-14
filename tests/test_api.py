"""S07 authentication, error, quota, pagination, and tenant-isolation tests."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import httpx

from agent_music.api import create_app
from agent_music.artifact_service import ArtifactDownload
from agent_music.authentication import Principal, StaticBearerAuthenticator
from agent_music.config import HarnessSettings
from agent_music.domain import ArtifactId, ProjectId, UserId
from agent_music.job_store import SqliteJobStore
from agent_music.object_store import ObjectIntegrityError
from agent_music.observability import InMemoryServiceTelemetry
from agent_music.project_repository import SqliteProjectRepository
from agent_music.rate_limit import InMemoryRateLimiter
from agent_music.scheduler import GpuHarness


def _sse_values(body: str, field: str) -> list[str]:
    prefix = f"{field}: "
    return [line.removeprefix(prefix) for line in body.splitlines() if line.startswith(prefix)]


class ApiServiceBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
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
        self.project_repository = SqliteProjectRepository(root / "projects.db")
        await self.harness.start()
        app = create_app(
            self.settings,
            self.harness,
            project_repository=self.project_repository,
        )
        app.state.harness = self.harness
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.harness.close()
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

    async def test_cookie_session_mutations_require_exact_csrf_token(self) -> None:
        class CookieAuthenticator:
            def authenticate(self, headers: Mapping[str, str]) -> Principal:
                del headers
                return Principal(
                    UserId("usr_cookie"),
                    "session-subject",
                    "session_cookie",
                    csrf_required=True,
                    csrf_token="csrf-exact-token",
                )

        injected_settings = replace(self.settings, api_auth_mode="injected")
        app = create_app(
            injected_settings,
            self.harness,
            CookieAuthenticator(),
            project_repository=self.project_repository,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            session = await client.get("/v1/session")
            self.assertEqual(200, session.status_code, session.text)
            self.assertEqual("csrf-exact-token", session.json()["csrf_token"])

            missing = await client.post("/v1/projects", json={"title": "Blocked"})
            wrong = await client.post(
                "/v1/projects",
                headers={"X-CSRF-Token": "wrong-token"},
                json={"title": "Blocked"},
            )
            for response in (missing, wrong):
                self.assertEqual(403, response.status_code, response.text)
                self.assertEqual("csrf_validation_failed", response.json()["error"]["code"])

            accepted = await client.post(
                "/v1/projects",
                headers={"X-CSRF-Token": "csrf-exact-token"},
                json={"title": "Allowed"},
            )
            self.assertEqual(201, accepted.status_code, accepted.text)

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
