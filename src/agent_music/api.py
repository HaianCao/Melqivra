"""Versioned FastAPI service boundary for durable GPU jobs."""

import asyncio
import hmac
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHttpException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_music.agent_harness import ToolPolicyError
from agent_music.agent_runtime_factory import build_configured_chat_executor
from agent_music.approval_repository import (
    ApprovalDecision,
    ApprovalPolicyError,
    ApprovalRepository,
    ApprovalRequest,
    RiskClass,
)
from agent_music.approval_repository_factory import build_approval_repository
from agent_music.artifact_service import ArtifactReader
from agent_music.audio_iteration import (
    AudioEditOperation,
    AudioIterationError,
    AudioSelection,
    audio_edit_approval_action,
    audio_edit_request_checksum,
    edit_request_from_json,
    edit_request_to_json,
)
from agent_music.audio_iteration_service import (
    AudioIterationCandidate,
    AudioIterationSubmissionService,
    build_audio_iteration_candidate,
)
from agent_music.audio_workspace import (
    AudioExportError,
    build_audio_timeline,
    export_checksum,
    render_alignment_export,
    transcode_audio,
    waveform_peaks,
)
from agent_music.authentication import (
    AuthenticationError,
    Authenticator,
    DevelopmentHeaderAuthenticator,
    Principal,
    StaticCookieSessionAuthenticator,
)
from agent_music.backend_routing import (
    DEFAULT_BACKEND_POLICIES,
    FAKE_BACKEND_POLICY,
    BackendPolicy,
)
from agent_music.backends.ace_step import ACE_STEP_INSTRUMENTAL_DESCRIPTOR
from agent_music.backends.fake_studio import FAKE_STUDIO_DESCRIPTOR
from agent_music.backends.heartmula import HEARTMULA_DESCRIPTOR
from agent_music.chat_actions import PendingChatActionResolver
from agent_music.chat_repository import (
    ActiveChatTurnError,
    ChatConversation,
    ChatEvent,
    ChatMessageConflictError,
    ChatRepository,
    ChatTurnClaim,
    InvalidChatCursorError,
)
from agent_music.chat_repository_factory import build_chat_repository
from agent_music.chat_service import ChatExecutor, ChatService
from agent_music.config import HarnessSettings
from agent_music.creative import (
    CreativePlanningError,
    blueprint_from_json,
    lyrics_from_json,
    pin_working_contract,
)
from agent_music.domain import (
    ArtifactId,
    DocumentType,
    JsonObject,
    Project,
    ProjectId,
    ProjectIndex,
    Revision,
    RevisionId,
    UserId,
    validate_identifier,
)
from agent_music.evaluation import (
    EvaluationCandidate,
    EvaluationPolicyError,
    ExperimentArm,
    ExperimentSpec,
    PairwisePreference,
    PairwiseRating,
    RatingSource,
    RubricScores,
    preregister_experiment,
)
from agent_music.evaluation_benchmark import benchmark_coverage
from agent_music.evaluation_repository import (
    EvaluationReportRecord,
    EvaluationRepository,
    ImmutableEvaluationConflictError,
)
from agent_music.evaluation_repository_factory import build_evaluation_repository
from agent_music.evaluation_service import EvaluationService
from agent_music.evaluation_telemetry import (
    PrivacyControlledEvaluationTelemetry,
    build_evaluation_telemetry,
)
from agent_music.generation import GenerationContractError, request_from_json, request_to_json
from agent_music.generation_service import (
    GenerationCandidate,
    GenerationSubmissionService,
    build_generation_candidates,
    generation_approval_action,
    generation_request_checksum,
)
from agent_music.job_store import (
    InvalidJobCursorError,
    InvalidJobEventCursorError,
    UserJobQuotaExceededError,
)
from agent_music.models import GpuJob, JobEvent, JobState
from agent_music.observability import (
    InMemoryServiceTelemetry,
    classify_http_route,
    resolve_trace_context,
)
from agent_music.project_archive import (
    InvalidProjectArchiveError,
    import_project_archive_bytes,
)
from agent_music.project_documents import (
    DocumentValidationError,
    LockedDocumentError,
    ReadOnlyDocumentError,
    normalize_editable_document,
)
from agent_music.project_repository import (
    InvalidProjectCursorError,
    ProjectBusyError,
    ProjectImportConflictError,
    ProjectRepository,
    RevisionConflictError,
)
from agent_music.project_repository_factory import build_project_repository
from agent_music.rate_limit import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)
from agent_music.rate_limit_factory import build_rate_limiter
from agent_music.scheduler import GpuHarness
from agent_music.take_library import TakeLibraryEntry, takes_from_job

_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_EVENT_CURSOR = re.compile(r"^(?:0|[1-9][0-9]{0,18})$")
_TERMINAL_JOB_STATES = {
    JobState.SUCCEEDED,
    JobState.FAILED,
    JobState.CANCELLED,
    JobState.DEAD_LETTERED,
}
_LOGGER = logging.getLogger("melqivra.api")


class SubmitJobRequest(BaseModel):
    """API request for one GPU job."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=100)
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)


class JobResponse(BaseModel):
    """Serialized durable job without lease or provider credentials."""

    id: str
    user_id: str
    kind: str
    payload: dict[str, Any]
    state: str
    created_at: float
    updated_at: float
    started_at: float | None
    finished_at: float | None
    result: dict[str, Any] | None
    error: str | None
    cancel_requested: bool
    attempt_count: int
    max_attempts: int
    queue_position: int | None


class JobPageResponse(BaseModel):
    """Stable tenant-scoped job page."""

    items: list[JobResponse]
    next_cursor: str | None


class JobEventResponse(BaseModel):
    """Tenant-visible durable job event."""

    job_id: str
    sequence: int
    event_type: str
    payload: dict[str, Any]
    job_state: str
    attempt_number: int
    created_at: float


class JobEventPageResponse(BaseModel):
    """Refresh-safe event replay page with the current job snapshot."""

    job: JobResponse
    items: list[JobEventResponse]
    next_cursor: str | None


class ApprovalResponse(BaseModel):
    """Tenant-visible exact approval state."""

    approval_id: str
    action: str
    risk: str
    project_id: str
    decision: str
    created_at: float | None
    decided_at: float | None


class GenerationCandidateResponse(BaseModel):
    """One exact backend request available for explicit approval."""

    backend_id: str
    backend_revision: str
    release_status: str
    note: str
    model_ids: list[str]
    license_ids: list[str]
    request_checksum: str
    request: dict[str, Any]
    approval: ApprovalResponse | None


class GenerationOverviewResponse(BaseModel):
    """Current revision contract and every compatible exact backend request."""

    project_id: str
    contract_checksum: str
    brief_revision_id: str
    blueprint_revision_id: str
    lyrics_revision_id: str | None
    plan_revision_id: str
    candidates: list[GenerationCandidateResponse]


class TakeArtifactResponse(BaseModel):
    """Public immutable artifact metadata without storage paths."""

    id: str
    media_type: str
    size_bytes: int
    sha256: str


class ProjectTakeResponse(BaseModel):
    """One playable take and its embedded reproducibility manifest."""

    id: str
    source_job_id: str
    batch_id: str
    plan_revision_id: str
    seed: int | None
    parent_take_id: str | None
    root_take_id: str
    lineage_depth: int
    requested_operation: str
    executed_operation: str
    audio_artifact: TakeArtifactResponse
    manifest_artifact: TakeArtifactResponse
    manifest: dict[str, Any]


class TakePageResponse(BaseModel):
    """Bounded take results derived from a tenant-scoped durable job page."""

    items: list[ProjectTakeResponse]
    next_cursor: str | None


class GenerationCandidateRequest(BaseModel):
    """Identify one exact server-compiled generation candidate."""

    model_config = ConfigDict(extra="forbid")

    backend_id: str = Field(min_length=1, max_length=128)
    request_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class DecideGenerationApprovalRequest(GenerationCandidateRequest):
    """Commit one explicit decision for an exact candidate."""

    approved: bool


class SubmitGenerationRequest(GenerationCandidateRequest):
    """Submit one exact approved candidate through the durable queue."""

    approval_id: str = Field(min_length=3, max_length=128)


class IterationReviewRequest(BaseModel):
    """Compile a capability-aware focused edit from one immutable source take."""

    model_config = ConfigDict(extra="forbid")

    requested_operation: str = Field(min_length=1, max_length=64)
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    section_id: str | None = Field(default=None, min_length=3, max_length=128)
    instruction: str = Field(min_length=1, max_length=2000)
    seed: int = Field(default=0, ge=0, le=2_147_483_647)
    reference_take_id: str | None = Field(default=None, min_length=3, max_length=128)


class IterationCandidateRequest(IterationReviewRequest):
    """Identify the exact server-compiled iteration candidate."""

    request_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class DecideIterationApprovalRequest(IterationCandidateRequest):
    """Commit one explicit decision for an exact focused edit."""

    approved: bool


class SubmitIterationRequest(IterationCandidateRequest):
    """Submit one exact approved focused edit through the durable queue."""

    approval_id: str = Field(min_length=3, max_length=128)


class IterationPlanResponse(BaseModel):
    """Capability negotiation and explicit fallback disclosure."""

    requested_operation: str
    executed_operation: str | None
    execution_mode: str
    supported_operations: list[str]
    explanation: str


class IterationCandidateResponse(BaseModel):
    """Exact local edit request, or an explicit full-generation requirement."""

    source_take_id: str
    backend_id: str
    backend_revision: str
    model_ids: list[str]
    license_ids: list[str]
    plan: IterationPlanResponse
    request_checksum: str | None
    request: dict[str, Any] | None
    approval: ApprovalResponse | None


class TakeEditContextResponse(BaseModel):
    """Waveform, source-revision timeline, and exact backend capabilities."""

    take: ProjectTakeResponse
    waveform_peaks: list[float]
    timeline: dict[str, Any]
    backend_id: str
    backend_revision: str
    supported_operations: list[str]
    local_edit_available: bool
    fallback_message: str


class ErrorDetail(BaseModel):
    """Stable versioned error payload."""

    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    """Top-level API error envelope."""

    error: ErrorDetail


class RouteMetricsResponse(BaseModel):
    """One bounded content-free route aggregate."""

    requests: int
    duration_milliseconds_total: float
    duration_milliseconds_max: float


class ServiceMetricsResponse(BaseModel):
    """Authenticated process metrics without tenant or creative-content labels."""

    schema_version: int
    process_started_at: float
    active_requests: int
    requests_total: int
    rate_limited_total: int
    responses_by_status_class: dict[str, int]
    routes: dict[str, RouteMetricsResponse]


class SessionResponse(BaseModel):
    """Safe browser bootstrap for the authenticated principal."""

    user_id: str
    subject: str
    authentication_method: str
    csrf_token: str | None


class CreateProjectRequest(BaseModel):
    """Create one tenant-owned song project."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)


class UpdateProjectRequest(BaseModel):
    """Rename one active tenant-owned song project."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)


class ProjectResponse(BaseModel):
    """Tenant-visible project root."""

    id: str
    title: str
    created_at: float


class ProjectPageResponse(BaseModel):
    """Stable tenant-scoped project page."""

    items: list[ProjectResponse]
    next_cursor: str | None


class RevisionSelectionResponse(BaseModel):
    """Current immutable revision pointers for one document family."""

    document_type: str
    working_revision_id: str | None
    accepted_revision_id: str | None


class ProjectDetailResponse(BaseModel):
    """Project root and current revision pointers."""

    project: ProjectResponse
    selections: list[RevisionSelectionResponse]


class RevisionSummaryResponse(BaseModel):
    """Immutable revision metadata for history and diff selection."""

    id: str
    parent_revision_id: str | None
    checksum: str
    actor: str
    reason: str
    created_at: float


class RevisionResponse(RevisionSummaryResponse):
    """One verified revision and its structured document payload."""

    document_type: str
    payload: dict[str, Any]


class DocumentStateResponse(BaseModel):
    """Working, accepted, and historical state for one document family."""

    document_type: str
    working_revision_id: str | None
    accepted_revision_id: str | None
    working: RevisionResponse | None
    accepted: RevisionResponse | None
    history: list[RevisionSummaryResponse]


class CommitRevisionRequest(BaseModel):
    """Create a validated immutable working revision."""

    model_config = ConfigDict(extra="forbid")

    payload: dict[str, Any]
    expected_working_revision_id: str | None
    reason: str = Field(min_length=1, max_length=500)


class AcceptRevisionRequest(BaseModel):
    """Accept one exact historical revision under an optimistic pointer check."""

    model_config = ConfigDict(extra="forbid")

    revision_id: str = Field(min_length=1, max_length=128)
    expected_working_revision_id: str = Field(min_length=1, max_length=128)


class RestoreRevisionRequest(BaseModel):
    """Restore historical content as a new immutable working revision."""

    model_config = ConfigDict(extra="forbid")

    revision_id: str = Field(min_length=1, max_length=128)
    expected_working_revision_id: str | None
    reason: str = Field(default="restore historical revision", min_length=1, max_length=500)


class ChatConversationResponse(BaseModel):
    """Project-scoped durable conversation status."""

    id: str
    project_id: str
    active_turn_id: str | None
    cancel_requested: bool
    last_event_sequence: int
    created_at: float
    updated_at: float


class SubmitChatMessageRequest(BaseModel):
    """One bounded idempotent browser message."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=8_000)
    client_message_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$",
    )


class ChatSubmissionResponse(BaseModel):
    """Accepted or replayed user-message submission."""

    conversation: ChatConversationResponse
    turn_id: str
    replayed: bool


class ChatEventResponse(BaseModel):
    """One replayable typed browser card event."""

    conversation_id: str
    sequence: int
    turn_id: str
    event_type: str
    payload: dict[str, Any]
    created_at: float


class ChatEventPageResponse(BaseModel):
    """Conversation event page plus current execution status."""

    conversation: ChatConversationResponse
    items: list[ChatEventResponse]
    next_cursor: str | None


class EvaluationBenchmarkResponse(BaseModel):
    """Frozen benchmark identity and fixed-dimension coverage."""

    dataset_id: str
    version: str
    title: str
    checksum: str
    coverage: dict[str, Any]


class CreateEvaluationExperimentRequest(BaseModel):
    """Preregister one comparison before attaching candidate results."""

    model_config = ConfigDict(extra="forbid")

    experiment_id: str = Field(min_length=3, max_length=128)
    dataset_id: str = Field(min_length=3, max_length=128)
    dataset_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    subset: str
    arms: list[str] = Field(min_length=2, max_length=5)
    hypothesis: str = Field(min_length=1, max_length=2_000)
    primary_outcome: str
    population: str = Field(min_length=1, max_length=256)
    confidence_level: float = Field(ge=0.8, le=0.999)
    minimum_native_ratings_per_pair: int = Field(ge=2, le=100)
    random_seed: int = Field(ge=0)


class EvaluationExperimentResponse(BaseModel):
    """Immutable public preregistration and evidence counts."""

    experiment_id: str
    dataset_id: str
    dataset_checksum: str
    subset: str
    arms: list[str]
    hypothesis: str
    primary_outcome: str
    population: str
    confidence_level: float
    minimum_native_ratings_per_pair: int
    random_seed: int
    created_at: float
    checksum: str
    candidate_count: int = 0
    assignment_count: int = 0
    rating_count: int = 0
    report_count: int = 0


class EvaluationExperimentPageResponse(BaseModel):
    """Bounded list of owned evaluation experiments."""

    items: list[EvaluationExperimentResponse]


class RegisterEvaluationCandidateRequest(BaseModel):
    """Bind one existing immutable take to a preregistered benchmark arm."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=3, max_length=128)
    case_id: str = Field(min_length=3, max_length=128)
    arm: str
    project_id: str = Field(min_length=3, max_length=128)
    take_id: str = Field(min_length=3, max_length=128)


class EvaluationCandidateResponse(BaseModel):
    """Registered candidate binding without storage paths."""

    candidate_id: str
    experiment_id: str
    case_id: str
    arm: str
    project_id: str
    take_id: str
    audio_sha256: str
    manifest_sha256: str
    created_at: float


class CreateEvaluationAssignmentRequest(BaseModel):
    """Create one deterministic blind pair for an opaque reviewer."""

    model_config = ConfigDict(extra="forbid")

    assignment_id: str = Field(min_length=3, max_length=128)
    pair_id: str = Field(min_length=3, max_length=128)
    case_id: str = Field(min_length=3, max_length=128)
    reviewer_id: str = Field(min_length=3, max_length=128)
    first_candidate_id: str = Field(min_length=3, max_length=128)
    second_candidate_id: str = Field(min_length=3, max_length=128)


class EvaluationAssignmentResponse(BaseModel):
    """Blind browser assignment without candidate or arm identity."""

    assignment_id: str
    experiment_id: str
    case_id: str
    samples: list[str]
    completed: bool


class EvaluationRubricRequest(BaseModel):
    """Published five-dimension 1-to-5 rating rubric."""

    model_config = ConfigDict(extra="forbid")

    intelligibility: int = Field(ge=1, le=5)
    tone: int = Field(ge=1, le=5)
    phrasing: int = Field(ge=1, le=5)
    singability: int = Field(ge=1, le=5)
    structure: int = Field(ge=1, le=5)


class SubmitEvaluationRatingRequest(BaseModel):
    """Submit one final consented rating for a blind assignment."""

    model_config = ConfigDict(extra="forbid")

    rating_id: str = Field(min_length=3, max_length=128)
    reviewer_id: str = Field(min_length=3, max_length=128)
    source: str
    reviewer_region: str | None = Field(default=None, max_length=64)
    consented: bool
    preference: str
    sample_a_scores: EvaluationRubricRequest
    sample_b_scores: EvaluationRubricRequest
    note: str | None = Field(default=None, min_length=1, max_length=500)


class EvaluationRatingResponse(BaseModel):
    """Minimal final-rating receipt without candidate identity."""

    rating_id: str
    assignment_id: str
    source: str
    submitted_at: float
    claim_eligible: bool


class CreateEvaluationReportRequest(BaseModel):
    """Publish one reproducible report from immutable registered evidence."""

    model_config = ConfigDict(extra="forbid")

    report_id: str = Field(min_length=3, max_length=128)


class EvaluationReportResponse(BaseModel):
    """Published report with explicit claim boundary."""

    report_id: str
    experiment_id: str
    population: str
    payload: dict[str, Any]
    markdown: str
    created_at: float
    checksum: str


class ApiError(RuntimeError):
    """Safe public service error with a stable machine-readable code."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


class RequestContractMiddleware:
    """Bound bodies and attach safe request, trace, metric, and log contracts."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_request_body_bytes: int,
        telemetry: InMemoryServiceTelemetry,
    ) -> None:
        if max_request_body_bytes < 1:
            raise ValueError("HTTP request-body limit must be positive")
        self._app = app
        self._max_request_body_bytes = max_request_body_bytes
        self._telemetry = telemetry

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        supplied = Headers(scope=scope).get("x-request-id", "")
        request_id = supplied if _REQUEST_ID.fullmatch(supplied) else f"req_{uuid.uuid4().hex}"
        trace = resolve_trace_context(Headers(scope=scope).get("traceparent"))
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["trace_id"] = trace.trace_id
        path = str(scope.get("path", ""))
        route_class = classify_http_route(path)
        method = str(scope.get("method", "UNKNOWN")).upper()
        started_at = time.perf_counter()
        status_code = 500
        self._telemetry.request_started()

        async def send_with_contract(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Cache-Control"] = "no-store"
                headers["Traceparent"] = trace.traceparent
                if path.startswith("/v1/"):
                    headers["Content-Security-Policy"] = (
                        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"
                    )
                    headers["Cross-Origin-Resource-Policy"] = "same-origin"
                    headers["Permissions-Policy"] = (
                        "camera=(), microphone=(), geolocation=(), payment=()"
                    )
                    headers["Referrer-Policy"] = "no-referrer"
                    headers["X-Frame-Options"] = "DENY"
                decision = state.get("rate_limit_decision")
                if isinstance(decision, RateLimitDecision):
                    headers["RateLimit-Limit"] = str(decision.limit)
                    headers["RateLimit-Remaining"] = str(decision.remaining)
                    headers["RateLimit-Reset"] = str(decision.reset_after_seconds)
                    if not decision.allowed:
                        headers["Retry-After"] = str(decision.reset_after_seconds)
            await send(message)

        try:
            buffered = await self._bounded_receive(scope, receive)
            if buffered is None:
                status_code = status.HTTP_413_CONTENT_TOO_LARGE
                await self._send_error(
                    send_with_contract,
                    status_code=status_code,
                    request_id=request_id,
                    code="request_body_too_large",
                    message="HTTP request body exceeds the configured size limit",
                )
                return
            await self._app(scope, buffered, send_with_contract)
        finally:
            duration_milliseconds = max(0.0, (time.perf_counter() - started_at) * 1_000)
            decision = state.get("rate_limit_decision")
            rate_limited = isinstance(decision, RateLimitDecision) and not decision.allowed
            self._telemetry.request_finished(
                route_class=route_class,
                status_code=status_code,
                duration_milliseconds=duration_milliseconds,
                rate_limited=rate_limited,
            )
            _LOGGER.info(
                "service_request",
                extra={
                    "duration_milliseconds": round(duration_milliseconds, 3),
                    "http_method": method,
                    "http_status_code": status_code,
                    "request_id": request_id,
                    "route_class": route_class,
                    "trace_id": trace.trace_id,
                },
            )

    async def _bounded_receive(self, scope: Scope, receive: Receive) -> Receive | None:
        headers = Headers(scope=scope)
        declared = headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > self._max_request_body_bytes:
                    return None
            except ValueError:
                pass
        messages: list[Message] = []
        observed_bytes = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            observed_bytes += len(message.get("body", b""))
            if observed_bytes > self._max_request_body_bytes:
                return None
            if not message.get("more_body", False):
                break
        position = 0

        async def replay_receive() -> Message:
            nonlocal position
            if position < len(messages):
                message = messages[position]
                position += 1
                return message
            return await receive()

        return replay_receive

    @staticmethod
    async def _send_error(
        send: Send,
        *,
        status_code: int,
        request_id: str,
        code: str,
        message: str,
    ) -> None:
        content = json.dumps(
            {"error": {"code": code, "message": message, "request_id": request_id}},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(content)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": content})


def _serialize_job(harness: GpuHarness, job: GpuJob) -> JobResponse:
    return JobResponse(
        id=job.id,
        user_id=job.user_id,
        kind=job.kind,
        payload=job.payload,
        state=job.state.value,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        result=job.result,
        error=job.error,
        cancel_requested=job.cancel_requested,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        queue_position=harness.store.queue_position(job.id),
    )


def _serialize_project(project: Project) -> ProjectResponse:
    return ProjectResponse(
        id=str(project.id),
        title=project.title,
        created_at=project.created_at,
    )


def _job_targets_project(job: GpuJob, project_id: ProjectId) -> bool:
    expected = str(project_id)
    for key in ("generation_request", "iteration_request"):
        request = job.payload.get(key)
        if isinstance(request, dict) and request.get("project_id") == expected:
            return True
    return False


def _serialize_project_detail(project: Project, index: ProjectIndex) -> ProjectDetailResponse:
    return ProjectDetailResponse(
        project=_serialize_project(project),
        selections=[
            RevisionSelectionResponse(
                document_type=selection.document_type.value,
                working_revision_id=(
                    str(selection.working_revision_id)
                    if selection.working_revision_id is not None
                    else None
                ),
                accepted_revision_id=(
                    str(selection.accepted_revision_id)
                    if selection.accepted_revision_id is not None
                    else None
                ),
            )
            for selection in index.selections
        ],
    )


def _serialize_revision_summary(revision: Revision) -> RevisionSummaryResponse:
    return RevisionSummaryResponse(
        id=str(revision.id),
        parent_revision_id=(
            str(revision.parent_revision_id) if revision.parent_revision_id is not None else None
        ),
        checksum=revision.checksum,
        actor=revision.actor,
        reason=revision.reason,
        created_at=revision.created_at,
    )


def _serialize_revision(
    repository: ProjectRepository,
    revision: Revision,
) -> RevisionResponse:
    summary = _serialize_revision_summary(revision)
    return RevisionResponse(
        **summary.model_dump(),
        document_type=revision.document_type.value,
        payload=cast(dict[str, Any], repository.revision_payload(revision)),
    )


def _serialize_chat_conversation(
    conversation: ChatConversation,
) -> ChatConversationResponse:
    return ChatConversationResponse(
        id=conversation.id,
        project_id=str(conversation.project_id),
        active_turn_id=conversation.active_turn_id,
        cancel_requested=conversation.cancel_requested,
        last_event_sequence=conversation.last_event_sequence,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


def _serialize_chat_event(event: ChatEvent) -> ChatEventResponse:
    return ChatEventResponse(
        conversation_id=event.conversation_id,
        sequence=event.sequence,
        turn_id=event.turn_id,
        event_type=event.event_type.value,
        payload=cast(dict[str, Any], event.payload),
        created_at=event.created_at,
    )


def _serialize_approval(approval: ApprovalRequest) -> ApprovalResponse:
    return ApprovalResponse(
        approval_id=approval.approval_id,
        action=approval.action,
        risk=approval.risk.value,
        project_id=str(approval.project_id),
        decision=approval.decision.value,
        created_at=approval.created_at,
        decided_at=approval.decided_at,
    )


def _serialize_generation_candidate(
    candidate: GenerationCandidate,
    approval: ApprovalRequest | None,
) -> GenerationCandidateResponse:
    return GenerationCandidateResponse(
        backend_id=candidate.backend.backend_id,
        backend_revision=candidate.backend.backend_revision,
        release_status=candidate.backend.status.value,
        note=candidate.backend.note,
        model_ids=list(candidate.backend.model_ids),
        license_ids=list(candidate.backend.license_ids),
        request_checksum=candidate.request_checksum,
        request=cast(dict[str, Any], request_to_json(candidate.request)),
        approval=_serialize_approval(approval) if approval is not None else None,
    )


def _serialize_iteration_candidate(
    candidate: AudioIterationCandidate,
    *,
    source_take_id: str,
    approval: ApprovalRequest | None,
) -> IterationCandidateResponse:
    return IterationCandidateResponse(
        source_take_id=source_take_id,
        backend_id=candidate.backend.backend_id,
        backend_revision=candidate.backend.source_revision,
        model_ids=list(candidate.backend.model_ids),
        license_ids=list(candidate.backend.license_ids),
        plan=IterationPlanResponse(
            requested_operation=candidate.plan.requested_operation.value,
            executed_operation=(
                candidate.plan.executed_operation.value
                if candidate.plan.executed_operation is not None
                else None
            ),
            execution_mode=candidate.plan.execution_mode.value,
            supported_operations=[item.value for item in candidate.plan.supported_operations],
            explanation=candidate.plan.explanation,
        ),
        request_checksum=candidate.request_checksum,
        request=(
            cast(dict[str, Any], edit_request_to_json(candidate.request))
            if candidate.request is not None
            else None
        ),
        approval=_serialize_approval(approval) if approval is not None else None,
    )


def _serialize_take(take: TakeLibraryEntry) -> ProjectTakeResponse:
    return ProjectTakeResponse(
        id=str(take.id),
        source_job_id=take.source_job_id,
        batch_id=take.batch_id,
        plan_revision_id=str(take.plan_revision_id),
        seed=take.seed,
        parent_take_id=str(take.parent_take_id) if take.parent_take_id is not None else None,
        root_take_id=str(take.root_take_id),
        lineage_depth=take.lineage_depth,
        requested_operation=take.requested_operation,
        executed_operation=take.executed_operation,
        audio_artifact=TakeArtifactResponse(
            id=str(take.audio_artifact.id),
            media_type=take.audio_artifact.media_type,
            size_bytes=take.audio_artifact.size_bytes,
            sha256=take.audio_artifact.sha256,
        ),
        manifest_artifact=TakeArtifactResponse(
            id=str(take.manifest_artifact.id),
            media_type=take.manifest_artifact.media_type,
            size_bytes=take.manifest_artifact.size_bytes,
            sha256=take.manifest_artifact.sha256,
        ),
        manifest=cast(dict[str, Any], take.manifest),
    )


def _serialize_evaluation_experiment(
    spec: ExperimentSpec,
    *,
    candidate_count: int = 0,
    assignment_count: int = 0,
    rating_count: int = 0,
    report_count: int = 0,
) -> EvaluationExperimentResponse:
    return EvaluationExperimentResponse(
        experiment_id=spec.experiment_id,
        dataset_id=spec.dataset_id,
        dataset_checksum=spec.dataset_checksum,
        subset=spec.subset,
        arms=[arm.value for arm in spec.arms],
        hypothesis=spec.hypothesis,
        primary_outcome=spec.primary_outcome,
        population=spec.population,
        confidence_level=spec.confidence_level,
        minimum_native_ratings_per_pair=spec.minimum_native_ratings_per_pair,
        random_seed=spec.random_seed,
        created_at=spec.created_at,
        checksum=spec.checksum,
        candidate_count=candidate_count,
        assignment_count=assignment_count,
        rating_count=rating_count,
        report_count=report_count,
    )


def _serialize_evaluation_candidate(
    candidate: EvaluationCandidate,
) -> EvaluationCandidateResponse:
    return EvaluationCandidateResponse(
        candidate_id=candidate.candidate_id,
        experiment_id=candidate.experiment_id,
        case_id=candidate.case_id,
        arm=candidate.arm.value,
        project_id=candidate.project_id,
        take_id=candidate.take_id,
        audio_sha256=candidate.audio_sha256,
        manifest_sha256=candidate.manifest_sha256,
        created_at=candidate.created_at,
    )


def _serialize_evaluation_report(report: EvaluationReportRecord) -> EvaluationReportResponse:
    return EvaluationReportResponse(
        report_id=report.report_id,
        experiment_id=report.experiment_id,
        population=report.population,
        payload=cast(dict[str, Any], report.payload),
        markdown=report.markdown,
        created_at=report.created_at,
        checksum=report.checksum,
    )


def create_app(
    settings: HarnessSettings | None = None,
    harness: GpuHarness | None = None,
    authenticator: Authenticator | None = None,
    artifact_reader: ArtifactReader | None = None,
    rate_limiter: RateLimiter | None = None,
    telemetry: InMemoryServiceTelemetry | None = None,
    project_repository: ProjectRepository | None = None,
    chat_repository: ChatRepository | None = None,
    chat_executor: ChatExecutor | None = None,
    approval_repository: ApprovalRepository | None = None,
    evaluation_repository: EvaluationRepository | None = None,
    evaluation_product_telemetry: PrivacyControlledEvaluationTelemetry | None = None,
) -> FastAPI:
    """Build an application with owned or explicitly injected service adapters."""

    resolved_settings = settings or HarnessSettings.from_env()
    if authenticator is None:
        if resolved_settings.api_auth_mode != "development":
            raise RuntimeError("API_AUTH_MODE=injected requires an Authenticator")
        authenticator = DevelopmentHeaderAuthenticator()
    resolved_authenticator = authenticator
    resolved_harness = harness or GpuHarness(resolved_settings)
    resolved_artifact_reader = artifact_reader or resolved_harness.artifact_reader
    resolved_rate_limiter = rate_limiter or build_rate_limiter(resolved_settings)
    resolved_telemetry = telemetry or InMemoryServiceTelemetry()
    resolved_project_repository = project_repository
    owns_project_repository = project_repository is None
    resolved_chat_repository = chat_repository
    owns_chat_repository = chat_repository is None
    resolved_approval_repository = approval_repository
    owns_approval_repository = approval_repository is None
    resolved_evaluation_repository = evaluation_repository
    owns_evaluation_repository = evaluation_repository is None
    resolved_evaluation_telemetry = evaluation_product_telemetry
    owns_evaluation_telemetry = evaluation_product_telemetry is None
    resolved_evaluation_service = (
        EvaluationService(evaluation_repository) if evaluation_repository is not None else None
    )
    generation_policies: tuple[BackendPolicy, ...] = DEFAULT_BACKEND_POLICIES
    if resolved_settings.runner == "fake":
        generation_policies = (*generation_policies, FAKE_BACKEND_POLICY)

    def compile_generation_candidates(
        repository: ProjectRepository,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> tuple[GenerationCandidate, ...]:
        return build_generation_candidates(
            repository,
            owner_id=owner_id,
            project_id=project_id,
            policies=generation_policies,
            use_working_contract=True,
        )

    resolved_chat_executor = chat_executor
    owns_chat_executor = False
    resolved_chat_service = (
        ChatService(
            chat_repository,
            chat_executor,
            action_resolver=PendingChatActionResolver(
                chats=chat_repository,
                projects=project_repository,
                approvals=approval_repository,
                jobs=resolved_harness,
                max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
                candidate_builder=compile_generation_candidates,
            ),
        )
        if chat_repository is not None
        and chat_executor is not None
        and project_repository is not None
        and approval_repository is not None
        else None
    )
    chat_tasks: set[asyncio.Task[None]] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal resolved_approval_repository
        nonlocal resolved_evaluation_repository, resolved_evaluation_service
        nonlocal resolved_evaluation_telemetry
        nonlocal owns_chat_executor, resolved_chat_executor
        nonlocal resolved_chat_repository, resolved_chat_service, resolved_project_repository
        app.state.harness = resolved_harness
        if resolved_project_repository is None:
            resolved_project_repository = build_project_repository(resolved_settings)
        app.state.project_repository = resolved_project_repository
        if resolved_approval_repository is None:
            resolved_approval_repository = build_approval_repository(resolved_settings)
        app.state.approval_repository = resolved_approval_repository
        if resolved_evaluation_repository is None:
            resolved_evaluation_repository = build_evaluation_repository(resolved_settings)
        app.state.evaluation_repository = resolved_evaluation_repository
        if resolved_evaluation_service is None:
            resolved_evaluation_service = EvaluationService(resolved_evaluation_repository)
        app.state.evaluation_service = resolved_evaluation_service
        if resolved_evaluation_telemetry is None:
            resolved_evaluation_telemetry = build_evaluation_telemetry(resolved_settings)
        app.state.evaluation_telemetry = resolved_evaluation_telemetry
        if resolved_chat_repository is None:
            resolved_chat_repository = build_chat_repository(resolved_settings)
        if resolved_chat_service is None:
            if resolved_chat_executor is None:
                resolved_chat_executor = build_configured_chat_executor(
                    resolved_settings,
                    resolved_project_repository,
                )
                owns_chat_executor = resolved_chat_executor is not None
            resolved_chat_service = ChatService(
                resolved_chat_repository,
                resolved_chat_executor,
                action_resolver=PendingChatActionResolver(
                    chats=resolved_chat_repository,
                    projects=resolved_project_repository,
                    approvals=resolved_approval_repository,
                    jobs=resolved_harness,
                    max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
                    candidate_builder=compile_generation_candidates,
                ),
            )
        app.state.chat_service = resolved_chat_service
        if resolved_settings.api_embedded_worker:
            await resolved_harness.start()
        try:
            yield
        finally:
            try:
                if chat_tasks:
                    await asyncio.gather(*tuple(chat_tasks), return_exceptions=True)
            finally:
                try:
                    await resolved_harness.close(
                        stop_runner=resolved_settings.api_embedded_worker,
                    )
                finally:
                    try:
                        if owns_chat_executor and resolved_chat_executor is not None:
                            close_executor = getattr(resolved_chat_executor, "close", None)
                            if callable(close_executor):
                                close_executor()
                    finally:
                        try:
                            if owns_chat_repository and resolved_chat_repository is not None:
                                resolved_chat_repository.close()
                        finally:
                            try:
                                if (
                                    owns_project_repository
                                    and resolved_project_repository is not None
                                ):
                                    resolved_project_repository.close()
                            finally:
                                try:
                                    if (
                                        owns_approval_repository
                                        and resolved_approval_repository is not None
                                    ):
                                        resolved_approval_repository.close()
                                finally:
                                    try:
                                        if (
                                            owns_evaluation_repository
                                            and resolved_evaluation_repository is not None
                                        ):
                                            resolved_evaluation_repository.close()
                                    finally:
                                        try:
                                            if (
                                                owns_evaluation_telemetry
                                                and resolved_evaluation_telemetry is not None
                                            ):
                                                resolved_evaluation_telemetry.close()
                                        finally:
                                            resolved_rate_limiter.close()

    app = FastAPI(
        title="Melqivra Service API",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        RequestContractMiddleware,
        max_request_body_bytes=resolved_settings.api_max_request_body_bytes,
        telemetry=resolved_telemetry,
    )
    app.state.telemetry = resolved_telemetry

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, error: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content=_error_body(
                request,
                error.code,
                error.message,
                details=error.details,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        del error
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=_error_body(request, "invalid_request", "Request validation failed"),
        )

    @app.exception_handler(StarletteHttpException)
    async def http_error_handler(
        request: Request,
        error: StarletteHttpException,
    ) -> JSONResponse:
        code = "route_not_found" if error.status_code == 404 else "http_error"
        message = "Route not found" if error.status_code == 404 else "HTTP request failed"
        return JSONResponse(
            status_code=error.status_code,
            content=_error_body(request, code, message),
        )

    def get_harness(request: Request) -> GpuHarness:
        return cast(GpuHarness, request.app.state.harness)

    def get_principal(request: Request) -> Principal:
        try:
            principal = resolved_authenticator.authenticate(request.headers)
        except AuthenticationError as error:
            raise ApiError(
                status.HTTP_401_UNAUTHORIZED,
                "authentication_required",
                str(error),
            ) from error
        if request.method not in {"GET", "HEAD", "OPTIONS"} and principal.csrf_required:
            if principal.csrf_token is None:
                raise ApiError(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "csrf_protection_unavailable",
                    "Session protection is temporarily unavailable",
                )
            supplied_csrf = request.headers.get("x-csrf-token", "")
            if not supplied_csrf or not hmac.compare_digest(supplied_csrf, principal.csrf_token):
                raise ApiError(
                    status.HTTP_403_FORBIDDEN,
                    "csrf_validation_failed",
                    "CSRF validation failed",
                )
        try:
            decision = resolved_rate_limiter.consume(str(principal.user_id))
        except RateLimiterUnavailableError as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "rate_limit_unavailable",
                "Request-rate quota is temporarily unavailable",
            ) from error
        request.state.rate_limit_decision = decision
        if not decision.allowed:
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "request_rate_quota_exceeded",
                "Request-rate quota exceeded",
            )
        return principal

    def get_project_repository(request: Request) -> ProjectRepository:
        repository = resolved_project_repository
        if repository is None:
            repository = getattr(request.app.state, "project_repository", None)
        if repository is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "project_service_unavailable",
                "Project service is temporarily unavailable",
            )
        return repository

    def get_chat_service(request: Request) -> ChatService:
        service = resolved_chat_service
        if service is None:
            service = getattr(request.app.state, "chat_service", None)
        if service is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "chat_service_unavailable",
                "Chat service is temporarily unavailable",
            )
        return service

    def get_approval_repository(request: Request) -> ApprovalRepository:
        repository = resolved_approval_repository
        if repository is None:
            repository = getattr(request.app.state, "approval_repository", None)
        if repository is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "approval_service_unavailable",
                "Approval service is temporarily unavailable",
            )
        return repository

    def get_evaluation_service(request: Request) -> EvaluationService:
        service = resolved_evaluation_service
        if service is None:
            service = getattr(request.app.state, "evaluation_service", None)
        if service is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "evaluation_service_unavailable",
                "Evaluation service is temporarily unavailable",
            )
        return service

    def get_evaluation_repository(request: Request) -> EvaluationRepository:
        repository = resolved_evaluation_repository
        if repository is None:
            repository = getattr(request.app.state, "evaluation_repository", None)
        if repository is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "evaluation_service_unavailable",
                "Evaluation service is temporarily unavailable",
            )
        return repository

    def get_evaluation_telemetry(request: Request) -> PrivacyControlledEvaluationTelemetry:
        product_telemetry = resolved_evaluation_telemetry
        if product_telemetry is None:
            product_telemetry = getattr(request.app.state, "evaluation_telemetry", None)
        if product_telemetry is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "evaluation_telemetry_unavailable",
                "Evaluation telemetry is temporarily unavailable",
            )
        return product_telemetry

    def schedule_chat_execution(
        service: ChatService,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        claim: ChatTurnClaim,
    ) -> None:
        async def execute() -> None:
            await asyncio.to_thread(
                service.execute_turn,
                owner_id=owner_id,
                project_id=project_id,
                claim=claim,
            )

        task = asyncio.create_task(execute())
        chat_tasks.add(task)
        task.add_done_callback(chat_tasks.discard)

    def parse_document_type(value: str) -> DocumentType:
        try:
            return DocumentType(value)
        except ValueError as error:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "document_not_found",
                "Project document not found",
            ) from error

    def parse_revision_id(value: str) -> RevisionId:
        try:
            return RevisionId(validate_identifier(value))
        except ValueError as error:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            ) from error

    async def load_document_state(
        repository: ProjectRepository,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
    ) -> DocumentStateResponse:
        try:
            index, history = await asyncio.gather(
                asyncio.to_thread(
                    repository.get_index,
                    owner_id=owner_id,
                    project_id=project_id,
                ),
                asyncio.to_thread(
                    repository.list_revisions,
                    owner_id=owner_id,
                    project_id=project_id,
                    document_type=document_type,
                ),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        selection = next(
            (item for item in index.selections if item.document_type is document_type),
            None,
        )
        working_id = selection.working_revision_id if selection is not None else None
        accepted_id = selection.accepted_revision_id if selection is not None else None
        by_id = {revision.id: revision for revision in history}
        return DocumentStateResponse(
            document_type=document_type.value,
            working_revision_id=str(working_id) if working_id is not None else None,
            accepted_revision_id=str(accepted_id) if accepted_id is not None else None,
            working=(
                _serialize_revision(repository, by_id[working_id])
                if working_id is not None
                else None
            ),
            accepted=(
                _serialize_revision(repository, by_id[accepted_id])
                if accepted_id is not None
                else None
            ),
            history=[_serialize_revision_summary(revision) for revision in reversed(history)],
        )

    async def revision_conflict_error(
        repository: ProjectRepository,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        document_type: DocumentType,
    ) -> ApiError:
        try:
            index = await asyncio.to_thread(
                repository.get_index,
                owner_id=owner_id,
                project_id=project_id,
            )
        except KeyError:
            return ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            )
        selection = next(
            (item for item in index.selections if item.document_type is document_type),
            None,
        )
        latest = selection.working_revision_id if selection is not None else None
        return ApiError(
            status.HTTP_409_CONFLICT,
            "revision_conflict",
            "The working revision changed; the submitted draft was not saved",
            details={
                "document_type": document_type.value,
                "latest_working_revision_id": str(latest) if latest is not None else None,
            },
        )

    async def load_generation_candidates(
        repository: ProjectRepository,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> tuple[GenerationCandidate, ...]:
        try:
            return await asyncio.to_thread(
                compile_generation_candidates,
                repository,
                owner_id=owner_id,
                project_id=project_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except (CreativePlanningError, GenerationContractError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "generation_contract_incomplete",
                str(error),
            ) from error

    async def select_generation_candidate(
        repository: ProjectRepository,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        backend_id: str,
        request_checksum: str,
    ) -> GenerationCandidate:
        candidates = await load_generation_candidates(
            repository,
            owner_id=owner_id,
            project_id=project_id,
        )
        for candidate in candidates:
            if (
                candidate.backend.backend_id == backend_id
                and candidate.request_checksum == request_checksum
            ):
                return candidate
        if any(candidate.backend.backend_id == backend_id for candidate in candidates):
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "generation_contract_stale",
                "The current song plan changed; review it again",
            )
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "unsupported_generation_backend",
            "The selected backend cannot execute the current song plan",
        )

    def get_artifact_reader() -> ArtifactReader:
        if resolved_artifact_reader is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "artifact_service_unavailable",
                "Artifact service is temporarily unavailable",
            )
        return resolved_artifact_reader

    def all_jobs_for_user(user_id: UserId) -> tuple[GpuJob, ...]:
        items: list[GpuJob] = []
        cursor: str | None = None
        while True:
            page = resolved_harness.store.list_for_user(
                user_id=str(user_id),
                limit=resolved_settings.api_max_page_size,
                cursor=cursor,
            )
            items.extend(page.items)
            if page.next_cursor is None:
                return tuple(items)
            cursor = page.next_cursor

    async def get_project_take(
        *,
        owner_id: UserId,
        project_id: ProjectId,
        take_id: str,
    ) -> TakeLibraryEntry:
        repository = resolved_project_repository
        if repository is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "project_service_unavailable",
                "Project service is temporarily unavailable",
            )
        try:
            validate_identifier(take_id)
            await asyncio.to_thread(
                repository.get_project,
                owner_id=owner_id,
                project_id=project_id,
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "take_not_found",
                "Take not found",
            ) from None
        jobs = await asyncio.to_thread(all_jobs_for_user, owner_id)
        try:
            for job in jobs:
                for take in takes_from_job(job, project_id=project_id):
                    if str(take.id) == take_id:
                        return take
        except (KeyError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "take_library_corrupt",
                "A completed take result is unavailable or invalid",
            ) from error
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            "take_not_found",
            "Take not found",
        )

    async def timeline_for_take(
        *,
        owner_id: UserId,
        project_id: ProjectId,
        take: TakeLibraryEntry,
    ) -> JsonObject:
        repository = resolved_project_repository
        if repository is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "project_service_unavailable",
                "Project service is temporarily unavailable",
            )
        blueprint = None
        lyrics = None
        try:
            for revision_id in take.source_snapshot().source_revision_ids:
                revision = await asyncio.to_thread(
                    repository.get_revision,
                    owner_id=owner_id,
                    project_id=project_id,
                    revision_id=revision_id,
                )
                payload = repository.revision_payload(revision)
                if revision.document_type is DocumentType.BLUEPRINT:
                    blueprint = blueprint_from_json(payload)
                elif revision.document_type is DocumentType.LYRICS:
                    lyrics = lyrics_from_json(payload)
        except (KeyError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "take_timeline_unavailable",
                "The source revision timeline is unavailable",
            ) from error
        if blueprint is None:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "take_timeline_unavailable",
                "The source take has no pinned blueprint timeline",
            )
        return build_audio_timeline(
            blueprint,
            lyrics,
            duration_seconds=take.source_snapshot().duration_seconds,
        )

    async def build_iteration_candidate_for_request(
        *,
        owner_id: UserId,
        project_id: ProjectId,
        source_take_id: str,
        body: IterationReviewRequest,
    ) -> AudioIterationCandidate:
        source = await get_project_take(
            owner_id=owner_id,
            project_id=project_id,
            take_id=source_take_id,
        )
        reference = (
            await get_project_take(
                owner_id=owner_id,
                project_id=project_id,
                take_id=body.reference_take_id,
            )
            if body.reference_take_id is not None
            else None
        )
        backend_id = source.manifest.get("backend")
        backend_revision = source.manifest.get("backend_revision")
        descriptors = (
            HEARTMULA_DESCRIPTOR,
            ACE_STEP_INSTRUMENTAL_DESCRIPTOR,
            FAKE_STUDIO_DESCRIPTOR,
        )
        descriptor = next(
            (
                item
                for item in descriptors
                if item.backend_id == backend_id and item.source_revision == backend_revision
            ),
            None,
        )
        if descriptor is None:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "iteration_backend_unavailable",
                "The source take backend pin is unavailable for capability review",
            )
        try:
            operation = AudioEditOperation(body.requested_operation)
            selection = AudioSelection(
                body.start_seconds,
                body.end_seconds,
                body.section_id,
            )
            selection.validate(
                source_duration_seconds=source.source_snapshot().duration_seconds,
                operation=operation,
            )
            return build_audio_iteration_candidate(
                source=source.source_snapshot(),
                requested_operation=operation,
                selection=selection,
                instruction=body.instruction,
                descriptor=descriptor,
                seed=body.seed,
                reference=reference.source_snapshot() if reference is not None else None,
            )
        except (AudioIterationError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_iteration_request",
                str(error),
            ) from error

    async def select_iteration_candidate(
        *,
        owner_id: UserId,
        project_id: ProjectId,
        source_take_id: str,
        body: IterationCandidateRequest,
    ) -> AudioIterationCandidate:
        candidate = await build_iteration_candidate_for_request(
            owner_id=owner_id,
            project_id=project_id,
            source_take_id=source_take_id,
            body=body,
        )
        if candidate.request_checksum != body.request_checksum:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "iteration_contract_stale",
                "The source take or focused edit changed; review it again",
            )
        return candidate

    PrincipalDependency = Annotated[Principal, Depends(get_principal)]

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/v1/session",
        response_model=SessionResponse,
        responses={401: {"model": ErrorResponse}},
    )
    async def get_session(principal: PrincipalDependency) -> SessionResponse:
        return SessionResponse(
            user_id=str(principal.user_id),
            subject=principal.subject,
            authentication_method=principal.authentication_method,
            csrf_token=principal.csrf_token,
        )

    @app.get(
        "/v1/evaluations/benchmark",
        response_model=EvaluationBenchmarkResponse,
        responses={401: {"model": ErrorResponse}},
    )
    async def get_evaluation_benchmark(
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationBenchmarkResponse:
        del principal
        benchmark = get_evaluation_service(request).benchmark
        return EvaluationBenchmarkResponse(
            dataset_id=benchmark.dataset_id,
            version=benchmark.version,
            title=benchmark.title,
            checksum=benchmark.checksum,
            coverage=cast(dict[str, Any], benchmark_coverage(benchmark.cases)),
        )

    @app.post(
        "/v1/evaluations/experiments",
        response_model=EvaluationExperimentResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def create_evaluation_experiment(
        body: CreateEvaluationExperimentRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationExperimentResponse:
        try:
            spec = preregister_experiment(
                experiment_id=body.experiment_id,
                dataset_id=body.dataset_id,
                dataset_checksum=body.dataset_checksum,
                subset=body.subset,
                arms=tuple(ExperimentArm(value) for value in body.arms),
                hypothesis=body.hypothesis,
                primary_outcome=body.primary_outcome,
                population=body.population,
                confidence_level=body.confidence_level,
                minimum_native_ratings_per_pair=body.minimum_native_ratings_per_pair,
                random_seed=body.random_seed,
                created_at=time.time(),
            )
            registered = await asyncio.to_thread(
                get_evaluation_service(request).preregister,
                owner_id=principal.user_id,
                spec=spec,
            )
        except ImmutableEvaluationConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "evaluation_record_conflict",
                "Evaluation identifier is already bound to different content",
            ) from error
        except (EvaluationPolicyError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_experiment",
                str(error),
            ) from error
        return _serialize_evaluation_experiment(registered)

    @app.get(
        "/v1/evaluations/experiments",
        response_model=EvaluationExperimentPageResponse,
        responses={401: {"model": ErrorResponse}},
    )
    async def list_evaluation_experiments(
        request: Request,
        principal: PrincipalDependency,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
    ) -> EvaluationExperimentPageResponse:
        repository = get_evaluation_repository(request)
        specs = await asyncio.to_thread(
            repository.list_experiments,
            owner_id=principal.user_id,
            limit=limit,
        )
        items: list[EvaluationExperimentResponse] = []
        for spec in specs:
            candidates, assignments, ratings, reports = await asyncio.gather(
                asyncio.to_thread(
                    repository.list_candidates,
                    owner_id=principal.user_id,
                    experiment_id=spec.experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_assignments,
                    owner_id=principal.user_id,
                    experiment_id=spec.experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_ratings,
                    owner_id=principal.user_id,
                    experiment_id=spec.experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_reports,
                    owner_id=principal.user_id,
                    experiment_id=spec.experiment_id,
                ),
            )
            items.append(
                _serialize_evaluation_experiment(
                    spec,
                    candidate_count=len(candidates),
                    assignment_count=len(assignments),
                    rating_count=len(ratings),
                    report_count=len(reports),
                )
            )
        return EvaluationExperimentPageResponse(items=items)

    @app.get(
        "/v1/evaluations/experiments/{experiment_id}",
        response_model=EvaluationExperimentResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_evaluation_experiment(
        experiment_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationExperimentResponse:
        repository = get_evaluation_repository(request)
        try:
            spec, candidates, assignments, ratings, reports = await asyncio.gather(
                asyncio.to_thread(
                    repository.get_experiment,
                    owner_id=principal.user_id,
                    experiment_id=experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_candidates,
                    owner_id=principal.user_id,
                    experiment_id=experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_assignments,
                    owner_id=principal.user_id,
                    experiment_id=experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_ratings,
                    owner_id=principal.user_id,
                    experiment_id=experiment_id,
                ),
                asyncio.to_thread(
                    repository.list_reports,
                    owner_id=principal.user_id,
                    experiment_id=experiment_id,
                ),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_experiment_not_found",
                "Evaluation experiment not found",
            ) from None
        return _serialize_evaluation_experiment(
            spec,
            candidate_count=len(candidates),
            assignment_count=len(assignments),
            rating_count=len(ratings),
            report_count=len(reports),
        )

    @app.post(
        "/v1/evaluations/experiments/{experiment_id}/candidates",
        response_model=EvaluationCandidateResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def register_evaluation_candidate(
        experiment_id: str,
        body: RegisterEvaluationCandidateRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationCandidateResponse:
        repository = get_evaluation_repository(request)
        try:
            spec = await asyncio.to_thread(
                repository.get_experiment,
                owner_id=principal.user_id,
                experiment_id=experiment_id,
            )
            take = await get_project_take(
                owner_id=principal.user_id,
                project_id=ProjectId(body.project_id),
                take_id=body.take_id,
            )
            candidate = EvaluationCandidate(
                candidate_id=body.candidate_id,
                experiment_id=experiment_id,
                experiment_checksum=spec.checksum,
                case_id=body.case_id,
                arm=ExperimentArm(body.arm),
                project_id=body.project_id,
                take_id=body.take_id,
                audio_artifact_id=str(take.audio_artifact.id),
                audio_sha256=take.audio_artifact.sha256,
                manifest_sha256=take.manifest_artifact.sha256,
                created_at=time.time(),
            )
            registered = await asyncio.to_thread(
                get_evaluation_service(request).register_candidate,
                owner_id=principal.user_id,
                candidate=candidate,
            )
        except ImmutableEvaluationConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "evaluation_record_conflict",
                "Evaluation candidate is already bound to different content",
            ) from error
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_candidate_source_not_found",
                "Evaluation experiment or take not found",
            ) from None
        except (EvaluationPolicyError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_candidate",
                str(error),
            ) from error
        return _serialize_evaluation_candidate(registered)

    @app.get(
        "/v1/evaluations/experiments/{experiment_id}/candidates",
        response_model=list[EvaluationCandidateResponse],
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def list_evaluation_candidates(
        experiment_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> list[EvaluationCandidateResponse]:
        try:
            candidates = await asyncio.to_thread(
                get_evaluation_repository(request).list_candidates,
                owner_id=principal.user_id,
                experiment_id=experiment_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_experiment_not_found",
                "Evaluation experiment not found",
            ) from None
        return [_serialize_evaluation_candidate(candidate) for candidate in candidates]

    @app.post(
        "/v1/evaluations/experiments/{experiment_id}/assignments",
        response_model=EvaluationAssignmentResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def create_evaluation_assignment(
        experiment_id: str,
        body: CreateEvaluationAssignmentRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationAssignmentResponse:
        service = get_evaluation_service(request)
        try:
            assignment = await asyncio.to_thread(
                service.create_assignment,
                owner_id=principal.user_id,
                assignment_id=body.assignment_id,
                experiment_id=experiment_id,
                pair_id=body.pair_id,
                case_id=body.case_id,
                reviewer_id=body.reviewer_id,
                first_candidate_id=body.first_candidate_id,
                second_candidate_id=body.second_candidate_id,
                created_at=time.time(),
            )
        except ImmutableEvaluationConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "evaluation_assignment_conflict",
                "Reviewer already has a different assignment for this pair",
            ) from error
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_candidate_not_found",
                "Evaluation candidate not found",
            ) from None
        except (EvaluationPolicyError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_assignment",
                str(error),
            ) from error
        payload = assignment.public_payload()
        return EvaluationAssignmentResponse(
            assignment_id=assignment.assignment_id,
            experiment_id=assignment.experiment_id,
            case_id=assignment.case_id,
            samples=cast(list[str], payload["samples"]),
            completed=False,
        )

    @app.get(
        "/v1/evaluations/assignments/{assignment_id}",
        response_model=EvaluationAssignmentResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_evaluation_assignment(
        assignment_id: str,
        request: Request,
        principal: PrincipalDependency,
        reviewer_id: Annotated[str, Query(min_length=3, max_length=128)],
    ) -> EvaluationAssignmentResponse:
        try:
            payload = await asyncio.to_thread(
                get_evaluation_service(request).get_blind_assignment,
                owner_id=principal.user_id,
                assignment_id=assignment_id,
                reviewer_id=reviewer_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_assignment_not_found",
                "Evaluation assignment not found",
            ) from None
        return EvaluationAssignmentResponse(
            assignment_id=cast(str, payload["assignment_id"]),
            experiment_id=cast(str, payload["experiment_id"]),
            case_id=cast(str, payload["case_id"]),
            samples=cast(list[str], payload["samples"]),
            completed=cast(bool, payload["completed"]),
        )

    @app.get(
        "/v1/evaluations/assignments/{assignment_id}/samples/{sample}",
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def download_evaluation_sample(
        assignment_id: str,
        sample: str,
        request: Request,
        principal: PrincipalDependency,
        reviewer_id: Annotated[str, Query(min_length=3, max_length=128)],
    ) -> Response:
        try:
            candidate = await asyncio.to_thread(
                get_evaluation_service(request).resolve_blind_sample,
                owner_id=principal.user_id,
                assignment_id=assignment_id,
                reviewer_id=reviewer_id,
                sample=sample,
            )
            download = await asyncio.to_thread(
                get_artifact_reader().read_for_owner,
                owner_id=principal.user_id,
                artifact_id=ArtifactId(candidate.audio_artifact_id),
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_sample_not_found",
                "Evaluation sample not found",
            ) from None
        except EvaluationPolicyError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_sample",
                str(error),
            ) from error
        except Exception as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "evaluation_sample_unavailable",
                "Evaluation sample is temporarily unavailable",
            ) from error
        if download.sha256 != candidate.audio_sha256:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "evaluation_sample_corrupt",
                "Evaluation sample checksum does not match registered evidence",
            )
        return Response(
            content=download.content,
            media_type=download.media_type,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post(
        "/v1/evaluations/assignments/{assignment_id}/rating",
        response_model=EvaluationRatingResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def submit_evaluation_rating(
        assignment_id: str,
        body: SubmitEvaluationRatingRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationRatingResponse:
        try:
            rating = PairwiseRating(
                rating_id=body.rating_id,
                assignment_id=assignment_id,
                reviewer_id=body.reviewer_id,
                source=RatingSource(body.source),
                reviewer_region=body.reviewer_region,
                consented=body.consented,
                preference=PairwisePreference(body.preference),
                sample_a_scores=RubricScores(**body.sample_a_scores.model_dump()),
                sample_b_scores=RubricScores(**body.sample_b_scores.model_dump()),
                note=body.note,
                submitted_at=time.time(),
            )
            submitted = await asyncio.to_thread(
                get_evaluation_service(request).submit_rating,
                owner_id=principal.user_id,
                rating=rating,
            )
        except ImmutableEvaluationConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "evaluation_rating_conflict",
                "Assignment already has a final rating",
            ) from error
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_assignment_not_found",
                "Evaluation assignment not found",
            ) from None
        except (EvaluationPolicyError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_rating",
                str(error),
            ) from error
        get_evaluation_telemetry(request).record(
            "rating_submitted",
            {
                "native_declared": submitted.source is RatingSource.NATIVE_HUMAN,
                "note_supplied": submitted.note is not None,
            },
        )
        return EvaluationRatingResponse(
            rating_id=submitted.rating_id,
            assignment_id=submitted.assignment_id,
            source=submitted.source.value,
            submitted_at=submitted.submitted_at,
            claim_eligible=submitted.claim_eligible,
        )

    @app.post(
        "/v1/evaluations/experiments/{experiment_id}/reports",
        response_model=EvaluationReportResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def create_evaluation_report(
        experiment_id: str,
        body: CreateEvaluationReportRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> EvaluationReportResponse:
        try:
            report = await asyncio.to_thread(
                get_evaluation_service(request).publish_report,
                owner_id=principal.user_id,
                experiment_id=experiment_id,
                report_id=body.report_id,
                created_at=time.time(),
            )
        except ImmutableEvaluationConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "evaluation_report_conflict",
                "Evaluation report ID is already bound to different evidence",
            ) from error
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_experiment_not_found",
                "Evaluation experiment not found",
            ) from None
        except (EvaluationPolicyError, ValueError) as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_evaluation_report",
                str(error),
            ) from error
        get_evaluation_telemetry(request).record(
            "report_generated",
            {
                "eligible_native_ratings": int(
                    cast(int, report.payload["eligible_native_rating_count"])
                ),
                "excluded_ratings": int(cast(int, report.payload["excluded_rating_count"])),
                "claim_eligible": bool(cast(bool, report.payload["claim_eligible"])),
            },
        )
        return _serialize_evaluation_report(report)

    @app.get(
        "/v1/evaluations/experiments/{experiment_id}/reports",
        response_model=list[EvaluationReportResponse],
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def list_evaluation_reports(
        experiment_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> list[EvaluationReportResponse]:
        try:
            reports = await asyncio.to_thread(
                get_evaluation_repository(request).list_reports,
                owner_id=principal.user_id,
                experiment_id=experiment_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "evaluation_experiment_not_found",
                "Evaluation experiment not found",
            ) from None
        return [_serialize_evaluation_report(report) for report in reports]

    @app.post(
        "/v1/projects",
        response_model=ProjectResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def create_project(
        body: CreateProjectRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ProjectResponse:
        try:
            project = await asyncio.to_thread(
                get_project_repository(request).create_project,
                owner_id=principal.user_id,
                title=body.title,
            )
        except ValueError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_project",
                "Project title is invalid",
            ) from error
        return _serialize_project(project)

    @app.get(
        "/v1/projects",
        response_model=ProjectPageResponse,
        responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse}},
    )
    async def list_projects(
        request: Request,
        principal: PrincipalDependency,
        limit: Annotated[int | None, Query(ge=1)] = None,
        cursor: str | None = None,
    ) -> ProjectPageResponse:
        page_limit = limit or min(20, resolved_settings.api_max_page_size)
        if page_limit > resolved_settings.api_max_page_size:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_page_size",
                "Requested page size exceeds the configured maximum",
            )
        try:
            page = await asyncio.to_thread(
                get_project_repository(request).list_projects,
                owner_id=principal.user_id,
                limit=page_limit,
                cursor=cursor,
            )
        except InvalidProjectCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_cursor",
                "Project cursor is invalid",
            ) from error
        return ProjectPageResponse(
            items=[_serialize_project(project) for project in page.items],
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/v1/projects/import",
        response_model=ProjectDetailResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            413: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def import_project(
        request: Request,
        principal: PrincipalDependency,
    ) -> ProjectDetailResponse:
        repository = get_project_repository(request)
        archive = await request.body()
        try:
            project_id = await asyncio.to_thread(
                import_project_archive_bytes,
                repository,
                owner_id=principal.user_id,
                source=archive,
            )
        except InvalidProjectArchiveError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_project_archive",
                "Project archive is invalid",
            ) from error
        except ProjectImportConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "project_import_conflict",
                "Project archive conflicts with stored data",
            ) from error
        project, index = await asyncio.gather(
            asyncio.to_thread(
                repository.get_project,
                owner_id=principal.user_id,
                project_id=project_id,
            ),
            asyncio.to_thread(
                repository.get_index,
                owner_id=principal.user_id,
                project_id=project_id,
            ),
        )
        return _serialize_project_detail(project, index)

    @app.get(
        "/v1/projects/{project_id}",
        response_model=ProjectDetailResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_project(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> ProjectDetailResponse:
        repository = get_project_repository(request)
        try:
            project = await asyncio.to_thread(
                repository.get_project,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
            )
            index = await asyncio.to_thread(
                repository.get_index,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        return _serialize_project_detail(project, index)

    @app.patch(
        "/v1/projects/{project_id}",
        response_model=ProjectResponse,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def rename_project(
        project_id: str,
        body: UpdateProjectRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ProjectResponse:
        repository = get_project_repository(request)
        try:
            project = await asyncio.to_thread(
                repository.rename_project,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
                title=body.title,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except ValueError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_project",
                "Project title is invalid",
            ) from error
        return _serialize_project(project)

    @app.delete(
        "/v1/projects/{project_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
        },
    )
    async def delete_project(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> Response:
        repository = get_project_repository(request)
        resolved_project_id = ProjectId(project_id)
        try:
            await asyncio.to_thread(
                repository.get_project,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        jobs = await asyncio.to_thread(all_jobs_for_user, principal.user_id)
        if any(
            job.state not in _TERMINAL_JOB_STATES and _job_targets_project(job, resolved_project_id)
            for job in jobs
        ):
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "project_busy",
                "Cancel or finish active project work before deleting this project",
            )
        try:
            await asyncio.to_thread(
                repository.delete_project,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except ProjectBusyError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "project_busy",
                "Stop the active agent response before deleting this project",
            ) from error
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get(
        "/v1/projects/{project_id}/chat",
        response_model=ChatConversationResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_chat_conversation(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> ChatConversationResponse:
        service = get_chat_service(request)
        try:
            conversation = await asyncio.to_thread(
                service.open_conversation,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        return _serialize_chat_conversation(conversation)

    @app.post(
        "/v1/projects/{project_id}/chat/messages",
        response_model=ChatSubmissionResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            413: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def submit_chat_message(
        project_id: str,
        body: SubmitChatMessageRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ChatSubmissionResponse:
        service = get_chat_service(request)
        if not body.content.strip():
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_chat_message",
                "Chat message must not be blank",
            )
        resolved_project_id = ProjectId(project_id)
        try:
            claim = await asyncio.to_thread(
                service.submit,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                content=body.content,
                client_message_id=body.client_message_id,
            )
        except ActiveChatTurnError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "chat_turn_active",
                "Another chat response is already in progress",
            ) from error
        except ChatMessageConflictError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "chat_idempotency_conflict",
                "Client message ID was reused with different content",
            ) from error
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except ValueError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_chat_message",
                "Chat message validation failed",
            ) from error
        if claim.created:
            schedule_chat_execution(
                service,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                claim=claim,
            )
        return ChatSubmissionResponse(
            conversation=_serialize_chat_conversation(claim.conversation),
            turn_id=claim.turn.id,
            replayed=not claim.created,
        )

    @app.get(
        "/v1/projects/{project_id}/chat/events",
        response_model=ChatEventPageResponse,
        responses={
            400: {"model": ErrorResponse},
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
        },
    )
    async def replay_chat_events(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
        after: str | None = None,
        limit: Annotated[int | None, Query(ge=1)] = None,
    ) -> ChatEventPageResponse:
        page_limit = limit or min(50, resolved_settings.api_max_page_size)
        if page_limit > min(100, resolved_settings.api_max_page_size):
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_page_size",
                "Requested page size exceeds the configured maximum",
            )
        after_sequence = _parse_chat_event_cursor(after)
        service = get_chat_service(request)
        resolved_project_id = ProjectId(project_id)
        try:
            page = await asyncio.to_thread(
                service.replay,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                after_sequence=after_sequence,
                limit=page_limit,
            )
            conversation = await asyncio.to_thread(
                service.open_conversation,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
            )
        except InvalidChatCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_chat_cursor",
                "Chat event cursor is invalid",
            ) from error
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        return ChatEventPageResponse(
            conversation=_serialize_chat_conversation(conversation),
            items=[_serialize_chat_event(event) for event in page.items],
            next_cursor=page.next_cursor,
        )

    @app.delete(
        "/v1/projects/{project_id}/chat/turns/{turn_id}",
        response_model=ChatConversationResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def cancel_chat_turn(
        project_id: str,
        turn_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> ChatConversationResponse:
        service = get_chat_service(request)
        try:
            conversation = await asyncio.to_thread(
                service.cancel,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
                user_turn_id=turn_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "chat_turn_not_found",
                "Active chat turn not found",
            ) from None
        return _serialize_chat_conversation(conversation)

    @app.get(
        "/v1/projects/{project_id}/documents/{document_type}",
        response_model=DocumentStateResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_document(
        project_id: str,
        document_type: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> DocumentStateResponse:
        return await load_document_state(
            get_project_repository(request),
            owner_id=principal.user_id,
            project_id=ProjectId(project_id),
            document_type=parse_document_type(document_type),
        )

    @app.get(
        "/v1/projects/{project_id}/documents/{document_type}/revisions/{revision_id}",
        response_model=RevisionResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_document_revision(
        project_id: str,
        document_type: str,
        revision_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> RevisionResponse:
        repository = get_project_repository(request)
        resolved_type = parse_document_type(document_type)
        try:
            revision = await asyncio.to_thread(
                repository.get_revision,
                owner_id=principal.user_id,
                project_id=ProjectId(project_id),
                revision_id=parse_revision_id(revision_id),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            ) from None
        if revision.document_type is not resolved_type:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            )
        return _serialize_revision(repository, revision)

    @app.post(
        "/v1/projects/{project_id}/documents/{document_type}/revisions",
        response_model=DocumentStateResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def commit_document_revision(
        project_id: str,
        document_type: str,
        body: CommitRevisionRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> DocumentStateResponse:
        repository = get_project_repository(request)
        resolved_project_id = ProjectId(project_id)
        resolved_type = parse_document_type(document_type)
        state = await load_document_state(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            document_type=resolved_type,
        )
        if state.working_revision_id != body.expected_working_revision_id:
            raise await revision_conflict_error(
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
            )
        current_payload = (
            cast(JsonObject, state.working.payload) if state.working is not None else None
        )
        try:
            normalized = normalize_editable_document(
                resolved_type,
                cast(JsonObject, body.payload),
                current_payload=current_payload,
            )
        except ReadOnlyDocumentError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "document_read_only",
                "Generation plans are read-only in the studio editor",
            ) from error
        except LockedDocumentError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "locked_content_changed",
                "A locked lyric line cannot be changed or removed",
            ) from error
        except DocumentValidationError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_document",
                "Project document validation failed",
            ) from error
        try:
            await asyncio.to_thread(
                repository.commit_revision,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
                payload=normalized,
                expected_working_revision_id=(
                    RevisionId(body.expected_working_revision_id)
                    if body.expected_working_revision_id is not None
                    else None
                ),
                actor=str(principal.user_id),
                reason=body.reason,
            )
        except RevisionConflictError:
            raise await revision_conflict_error(
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
            ) from None
        return await load_document_state(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            document_type=resolved_type,
        )

    @app.post(
        "/v1/projects/{project_id}/documents/{document_type}/accept",
        response_model=DocumentStateResponse,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def accept_document_revision(
        project_id: str,
        document_type: str,
        body: AcceptRevisionRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> DocumentStateResponse:
        repository = get_project_repository(request)
        resolved_project_id = ProjectId(project_id)
        resolved_type = parse_document_type(document_type)
        try:
            await asyncio.to_thread(
                repository.accept_revision,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
                revision_id=parse_revision_id(body.revision_id),
                expected_working_revision_id=parse_revision_id(body.expected_working_revision_id),
            )
        except RevisionConflictError:
            raise await revision_conflict_error(
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
            ) from None
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            ) from None
        return await load_document_state(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            document_type=resolved_type,
        )

    @app.post(
        "/v1/projects/{project_id}/documents/{document_type}/restore",
        response_model=DocumentStateResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def restore_document_revision(
        project_id: str,
        document_type: str,
        body: RestoreRevisionRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> DocumentStateResponse:
        repository = get_project_repository(request)
        resolved_project_id = ProjectId(project_id)
        resolved_type = parse_document_type(document_type)
        state = await load_document_state(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            document_type=resolved_type,
        )
        if state.working_revision_id != body.expected_working_revision_id:
            raise await revision_conflict_error(
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
            )
        try:
            source_revision = await asyncio.to_thread(
                repository.get_revision,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                revision_id=parse_revision_id(body.revision_id),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            ) from None
        if source_revision.document_type is not resolved_type:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "revision_not_found",
                "Project revision not found",
            )
        current_payload = (
            cast(JsonObject, state.working.payload) if state.working is not None else None
        )
        try:
            normalized = normalize_editable_document(
                resolved_type,
                repository.revision_payload(source_revision),
                current_payload=current_payload,
            )
        except ReadOnlyDocumentError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "document_read_only",
                "Generation plans are read-only in the studio editor",
            ) from error
        except LockedDocumentError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "locked_content_changed",
                "Unlock protected lyric lines before restoring older content",
            ) from error
        except DocumentValidationError as error:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_document",
                "Historical project document validation failed",
            ) from error
        try:
            await asyncio.to_thread(
                repository.commit_revision,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
                payload=normalized,
                expected_working_revision_id=(
                    RevisionId(body.expected_working_revision_id)
                    if body.expected_working_revision_id is not None
                    else None
                ),
                actor=str(principal.user_id),
                reason=body.reason,
            )
        except RevisionConflictError:
            raise await revision_conflict_error(
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                document_type=resolved_type,
            ) from None
        return await load_document_state(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            document_type=resolved_type,
        )

    @app.get(
        "/v1/projects/{project_id}/generation",
        response_model=GenerationOverviewResponse,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
        },
    )
    async def generation_overview(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> GenerationOverviewResponse:
        repository = get_project_repository(request)
        resolved_project_id = ProjectId(project_id)
        candidates = await load_generation_candidates(
            repository,
            owner_id=principal.user_id,
            project_id=resolved_project_id,
        )
        try:
            contract = await asyncio.to_thread(
                pin_working_contract,
                repository,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except (CreativePlanningError, ValueError) as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "generation_contract_incomplete",
                str(error),
            ) from error
        approvals = get_approval_repository(request)
        serialized: list[GenerationCandidateResponse] = []
        for candidate in candidates:
            approval = await asyncio.to_thread(
                approvals.latest_for_action,
                user_id=principal.user_id,
                project_id=resolved_project_id,
                action=generation_approval_action(candidate.request_checksum),
                risk=RiskClass.GPU,
            )
            serialized.append(_serialize_generation_candidate(candidate, approval))
        return GenerationOverviewResponse(
            project_id=str(resolved_project_id),
            contract_checksum=contract.checksum,
            brief_revision_id=str(contract.brief_revision_id),
            blueprint_revision_id=str(contract.blueprint_revision_id),
            lyrics_revision_id=(
                str(contract.lyrics_revision_id)
                if contract.lyrics_revision_id is not None
                else None
            ),
            plan_revision_id=str(contract.plan_revision_id),
            candidates=serialized,
        )

    @app.post(
        "/v1/projects/{project_id}/generation/approvals",
        response_model=ApprovalResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def propose_generation_approval(
        project_id: str,
        body: GenerationCandidateRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ApprovalResponse:
        resolved_project_id = ProjectId(project_id)
        candidate = await select_generation_candidate(
            get_project_repository(request),
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            backend_id=body.backend_id,
            request_checksum=body.request_checksum,
        )
        service = GenerationSubmissionService(
            get_approval_repository(request),
            get_harness(request),
        )
        approval = await asyncio.to_thread(
            service.propose_approval,
            user_id=principal.user_id,
            candidate=candidate,
        )
        return _serialize_approval(approval)

    @app.post(
        "/v1/projects/{project_id}/generation/approvals/{approval_id}/decision",
        response_model=ApprovalResponse,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def decide_generation_approval(
        project_id: str,
        approval_id: str,
        body: DecideGenerationApprovalRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ApprovalResponse:
        resolved_project_id = ProjectId(project_id)
        candidate = await select_generation_candidate(
            get_project_repository(request),
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            backend_id=body.backend_id,
            request_checksum=body.request_checksum,
        )
        approvals = get_approval_repository(request)
        try:
            current = await asyncio.to_thread(
                approvals.get_for_user,
                approval_id=approval_id,
                user_id=principal.user_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "approval_not_found",
                "Approval not found",
            ) from None
        if (
            current.project_id != resolved_project_id
            or current.action != generation_approval_action(candidate.request_checksum)
            or current.risk is not RiskClass.GPU
        ):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "approval_not_found",
                "Approval not found",
            )
        if current.decision is not ApprovalDecision.PENDING:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "approval_final",
                "Approval is already decided",
            )
        try:
            decided = await asyncio.to_thread(
                approvals.decide,
                approval_id=approval_id,
                user_id=principal.user_id,
                approved=body.approved,
            )
        except ValueError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "approval_final",
                "Approval is already decided",
            ) from error
        return _serialize_approval(decided)

    @app.post(
        "/v1/projects/{project_id}/generation/jobs",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
            429: {"model": ErrorResponse},
        },
    )
    async def submit_generation_job(
        project_id: str,
        body: SubmitGenerationRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        resolved_project_id = ProjectId(project_id)
        candidate = await select_generation_candidate(
            get_project_repository(request),
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            backend_id=body.backend_id,
            request_checksum=body.request_checksum,
        )
        service = GenerationSubmissionService(
            get_approval_repository(request),
            get_harness(request),
        )
        try:
            job = service.submit(
                user_id=principal.user_id,
                contract=candidate.contract,
                request=candidate.request,
                approval_id=body.approval_id,
                idempotency_key=f"generation:{body.approval_id}",
                max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
            )
        except ToolPolicyError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "generation_approval_required",
                str(error),
            ) from error
        except UserJobQuotaExceededError as error:
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "active_job_quota_exceeded",
                "Active GPU job quota exceeded",
            ) from error
        return _serialize_job(get_harness(request), job)

    @app.get(
        "/v1/projects/{project_id}/takes",
        response_model=TakePageResponse,
        responses={
            400: {"model": ErrorResponse},
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def list_project_takes(
        project_id: str,
        request: Request,
        principal: PrincipalDependency,
        limit: Annotated[int | None, Query(ge=1)] = None,
        cursor: str | None = None,
    ) -> TakePageResponse:
        page_limit = limit or min(20, resolved_settings.api_max_page_size)
        if page_limit > resolved_settings.api_max_page_size:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_page_size",
                "Requested page size exceeds the configured maximum",
            )
        resolved_project_id = ProjectId(project_id)
        try:
            await asyncio.to_thread(
                get_project_repository(request).get_project,
                owner_id=principal.user_id,
                project_id=resolved_project_id,
            )
            page = await asyncio.to_thread(
                get_harness(request).store.list_for_user,
                user_id=str(principal.user_id),
                limit=page_limit,
                cursor=cursor,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "project_not_found",
                "Project not found",
            ) from None
        except InvalidJobCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_cursor",
                "Take cursor is invalid",
            ) from error
        items: list[ProjectTakeResponse] = []
        try:
            for job in page.items:
                items.extend(
                    _serialize_take(take)
                    for take in takes_from_job(job, project_id=resolved_project_id)
                )
        except (KeyError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "take_library_corrupt",
                "A completed generation result is unavailable or invalid",
            ) from error
        return TakePageResponse(items=items, next_cursor=page.next_cursor)

    @app.get(
        "/v1/projects/{project_id}/takes/{take_id}/edit-context",
        response_model=TakeEditContextResponse,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def take_edit_context(
        project_id: str,
        take_id: str,
        principal: PrincipalDependency,
    ) -> TakeEditContextResponse:
        resolved_project_id = ProjectId(project_id)
        take = await get_project_take(
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            take_id=take_id,
        )
        try:
            download = await asyncio.to_thread(
                get_artifact_reader().read_for_owner,
                owner_id=principal.user_id,
                artifact_id=take.audio_artifact.id,
            )
            peaks = await asyncio.to_thread(waveform_peaks, download.content)
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "take_not_found",
                "Take not found",
            ) from None
        except Exception as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "artifact_unavailable",
                "Take audio is temporarily unavailable",
            ) from error
        timeline = await timeline_for_take(
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            take=take,
        )
        backend_id = take.manifest.get("backend")
        backend_revision = take.manifest.get("backend_revision")
        descriptor = next(
            (
                item
                for item in (
                    HEARTMULA_DESCRIPTOR,
                    ACE_STEP_INSTRUMENTAL_DESCRIPTOR,
                    FAKE_STUDIO_DESCRIPTOR,
                )
                if item.backend_id == backend_id and item.source_revision == backend_revision
            ),
            None,
        )
        operations: list[str] = (
            [
                operation.value
                for operation in AudioEditOperation
                if descriptor is not None and operation.value in descriptor.operations
            ]
            if descriptor is not None
            else []
        )
        return TakeEditContextResponse(
            take=_serialize_take(take),
            waveform_peaks=list(peaks),
            timeline=cast(dict[str, Any], timeline),
            backend_id=str(backend_id or "unavailable"),
            backend_revision=str(backend_revision or "unavailable"),
            supported_operations=operations,
            local_edit_available=bool(operations),
            fallback_message=(
                "Focused local editing is available for the declared operations."
                if operations
                else (
                    "This backend has no verified local editing capability. Use Generate to "
                    "review a separate whole-song contract; Melqivra will not fall back silently."
                )
            ),
        )

    @app.get(
        "/v1/projects/{project_id}/takes/{take_id}/export",
        responses={
            400: {"model": ErrorResponse},
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def export_take(
        project_id: str,
        take_id: str,
        principal: PrincipalDependency,
        format_name: Annotated[str, Query(alias="format", max_length=16)] = "wav",
    ) -> Response:
        format_name = format_name.casefold()
        if format_name not in {"wav", "flac", "mp3", "manifest", "lrc", "vtt"}:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "unsupported_export_format",
                "Export format must be wav, flac, mp3, manifest, lrc, or vtt",
            )
        resolved_project_id = ProjectId(project_id)
        take = await get_project_take(
            owner_id=principal.user_id,
            project_id=resolved_project_id,
            take_id=take_id,
        )
        extension = format_name
        if format_name == "manifest":
            content = (
                json.dumps(
                    take.manifest,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n"
            ).encode("utf-8")
            media_type = "application/json"
            extension = "json"
        elif format_name in {"lrc", "vtt"}:
            timeline = await timeline_for_take(
                owner_id=principal.user_id,
                project_id=resolved_project_id,
                take=take,
            )
            try:
                content = render_alignment_export(timeline, format_name=format_name)
            except AudioExportError as error:
                raise ApiError(
                    status.HTTP_409_CONFLICT,
                    "alignment_unavailable",
                    str(error),
                    details={"threshold": 0.92},
                ) from error
            media_type = "application/x-subrip" if format_name == "lrc" else "text/vtt"
        else:
            try:
                download = await asyncio.to_thread(
                    get_artifact_reader().read_for_owner,
                    owner_id=principal.user_id,
                    artifact_id=take.audio_artifact.id,
                )
                content, media_type = await asyncio.to_thread(
                    transcode_audio,
                    download.content,
                    format_name=format_name,
                    provenance={
                        "project_id": project_id,
                        "take_id": take_id,
                        "manifest_artifact_id": str(take.manifest_artifact.id),
                        "source_sha256": take.audio_artifact.sha256,
                    },
                )
            except (KeyError, ValueError):
                raise ApiError(
                    status.HTTP_404_NOT_FOUND,
                    "take_not_found",
                    "Take not found",
                ) from None
            except AudioExportError as error:
                raise ApiError(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "export_unavailable",
                    str(error),
                ) from error
        checksum = export_checksum(content)
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="{take_id}.{extension}"',
                "X-Export-SHA256": checksum,
                "X-Provenance-Manifest-ID": str(take.manifest_artifact.id),
            },
        )

    @app.post(
        "/v1/projects/{project_id}/takes/{take_id}/iterations/review",
        response_model=IterationCandidateResponse,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def review_audio_iteration(
        project_id: str,
        take_id: str,
        body: IterationReviewRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> IterationCandidateResponse:
        candidate = await build_iteration_candidate_for_request(
            owner_id=principal.user_id,
            project_id=ProjectId(project_id),
            source_take_id=take_id,
            body=body,
        )
        approval = None
        if candidate.request_checksum is not None:
            approval = await asyncio.to_thread(
                get_approval_repository(request).latest_for_action,
                user_id=principal.user_id,
                project_id=ProjectId(project_id),
                action=audio_edit_approval_action(candidate.request_checksum),
                risk=RiskClass.GPU,
            )
        return _serialize_iteration_candidate(
            candidate,
            source_take_id=take_id,
            approval=approval,
        )

    @app.post(
        "/v1/projects/{project_id}/takes/{take_id}/iterations/approvals",
        response_model=ApprovalResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def propose_iteration_approval(
        project_id: str,
        take_id: str,
        body: IterationCandidateRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ApprovalResponse:
        candidate = await select_iteration_candidate(
            owner_id=principal.user_id,
            project_id=ProjectId(project_id),
            source_take_id=take_id,
            body=body,
        )
        if candidate.request is None:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "whole_song_generation_required",
                candidate.plan.explanation,
            )
        service = AudioIterationSubmissionService(
            get_approval_repository(request),
            get_harness(request),
            get_artifact_reader(),
            resolved_settings.transfer_root,
        )
        try:
            approval = await asyncio.to_thread(
                service.propose_approval,
                user_id=principal.user_id,
                candidate=candidate,
            )
        except ToolPolicyError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "iteration_approval_invalid",
                str(error),
            ) from error
        return _serialize_approval(approval)

    @app.post(
        "/v1/projects/{project_id}/takes/{take_id}/iterations/approvals/{approval_id}/decision",
        response_model=ApprovalResponse,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
    )
    async def decide_iteration_approval(
        project_id: str,
        take_id: str,
        approval_id: str,
        body: DecideIterationApprovalRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> ApprovalResponse:
        candidate = await select_iteration_candidate(
            owner_id=principal.user_id,
            project_id=ProjectId(project_id),
            source_take_id=take_id,
            body=body,
        )
        if candidate.request_checksum is None:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "whole_song_generation_required",
                candidate.plan.explanation,
            )
        approvals = get_approval_repository(request)
        try:
            current = await asyncio.to_thread(
                approvals.get_for_user,
                approval_id=approval_id,
                user_id=principal.user_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "approval_not_found",
                "Approval not found",
            ) from None
        if (
            current.project_id != ProjectId(project_id)
            or current.action != audio_edit_approval_action(candidate.request_checksum)
            or current.risk is not RiskClass.GPU
        ):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "approval_not_found",
                "Approval not found",
            )
        try:
            decided = await asyncio.to_thread(
                approvals.decide,
                approval_id=approval_id,
                user_id=principal.user_id,
                approved=body.approved,
                actor=principal.subject,
            )
        except ValueError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "approval_final",
                "Approval is already decided",
            ) from error
        return _serialize_approval(decided)

    @app.post(
        "/v1/projects/{project_id}/takes/{take_id}/iterations/jobs",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
            429: {"model": ErrorResponse},
        },
    )
    async def submit_iteration_job(
        project_id: str,
        take_id: str,
        body: SubmitIterationRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        candidate = await select_iteration_candidate(
            owner_id=principal.user_id,
            project_id=ProjectId(project_id),
            source_take_id=take_id,
            body=body,
        )
        service = AudioIterationSubmissionService(
            get_approval_repository(request),
            get_harness(request),
            get_artifact_reader(),
            resolved_settings.transfer_root,
        )
        try:
            job = service.submit(
                user_id=principal.user_id,
                candidate=candidate,
                approval_id=body.approval_id,
                idempotency_key=f"iteration:{body.approval_id}",
                max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
            )
        except ToolPolicyError as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "iteration_approval_required",
                str(error),
            ) from error
        except UserJobQuotaExceededError as error:
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "active_job_quota_exceeded",
                "Active GPU job quota exceeded",
            ) from error
        return _serialize_job(get_harness(request), job)

    @app.get(
        "/v1/operations/metrics",
        response_model=ServiceMetricsResponse,
        responses={401: {"model": ErrorResponse}, 429: {"model": ErrorResponse}},
    )
    async def operations_metrics(
        principal: PrincipalDependency,
    ) -> ServiceMetricsResponse:
        del principal
        snapshot = resolved_telemetry.snapshot()
        return ServiceMetricsResponse(
            schema_version=snapshot.schema_version,
            process_started_at=snapshot.process_started_at,
            active_requests=snapshot.active_requests,
            requests_total=snapshot.requests_total,
            rate_limited_total=snapshot.rate_limited_total,
            responses_by_status_class=snapshot.responses_by_status_class,
            routes={
                route: RouteMetricsResponse(**asdict(metric))
                for route, metric in snapshot.routes.items()
            },
        )

    @app.get("/v1/gpu/runner")
    async def runner_status(
        request: Request,
        principal: PrincipalDependency,
    ) -> dict[str, Any]:
        del principal
        active = get_harness(request)
        snapshot = active.snapshot()
        return {
            **asdict(snapshot),
            "state": snapshot.state.value,
            "strategy": active.settings.runner,
            "idle_timeout_seconds": active.settings.idle_timeout_seconds,
            "max_concurrency": active.settings.gpu_max_concurrency,
            "worker_mode": ("embedded" if resolved_settings.api_embedded_worker else "external"),
        }

    @app.post(
        "/v1/gpu/jobs",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorResponse},
            413: {"model": ErrorResponse},
            429: {"model": ErrorResponse},
        },
    )
    async def submit_job(
        body: SubmitJobRequest,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        active = get_harness(request)
        if body.kind in {"music.generate", "music.iterate"}:
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "generation_approval_required",
                "Music generation and iteration must use an exact project approval workflow",
            )
        payload_bytes = len(
            json.dumps(
                body.payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
        if payload_bytes > resolved_settings.api_max_job_payload_bytes:
            raise ApiError(
                status.HTTP_413_CONTENT_TOO_LARGE,
                "payload_too_large",
                "Job payload exceeds the configured size limit",
            )
        try:
            job = active.enqueue(
                user_id=str(principal.user_id),
                kind=body.kind,
                payload=body.payload,
                idempotency_key=body.idempotency_key,
                max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
            )
        except UserJobQuotaExceededError as error:
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "active_job_quota_exceeded",
                "Active GPU job quota exceeded",
            ) from error
        return _serialize_job(active, job)

    @app.get(
        "/v1/gpu/jobs",
        response_model=JobPageResponse,
        responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse}},
    )
    async def list_jobs(
        request: Request,
        principal: PrincipalDependency,
        limit: Annotated[int | None, Query(ge=1)] = None,
        cursor: str | None = None,
    ) -> JobPageResponse:
        page_limit = limit or min(20, resolved_settings.api_max_page_size)
        if page_limit > resolved_settings.api_max_page_size:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_page_size",
                "Requested page size exceeds the configured maximum",
            )
        active = get_harness(request)
        try:
            page = active.store.list_for_user(
                user_id=str(principal.user_id),
                limit=page_limit,
                cursor=cursor,
            )
        except InvalidJobCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_cursor",
                "Job cursor is invalid",
            ) from error
        return JobPageResponse(
            items=[_serialize_job(active, job) for job in page.items],
            next_cursor=page.next_cursor,
        )

    @app.get(
        "/v1/gpu/jobs/{job_id}/events/replay",
        response_model=JobEventPageResponse,
        responses={
            400: {"model": ErrorResponse},
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
        },
    )
    async def replay_job_events(
        job_id: str,
        request: Request,
        principal: PrincipalDependency,
        after: str | None = None,
        limit: Annotated[int | None, Query(ge=1)] = None,
    ) -> JobEventPageResponse:
        page_limit = limit or min(50, resolved_settings.api_sse_batch_size)
        if page_limit > resolved_settings.api_sse_batch_size:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_page_size",
                "Requested event page size exceeds the configured maximum",
            )
        after_sequence = _parse_event_cursor(after)
        active = get_harness(request)
        user_id = str(principal.user_id)
        try:
            job = active.get_job_for_user(user_id=user_id, job_id=job_id)
            events = active.store.list_events_for_user(
                user_id=user_id,
                job_id=job_id,
                after_sequence=after_sequence,
                limit=page_limit,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "job_not_found",
                "Job not found",
            ) from None
        except InvalidJobEventCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_event_cursor",
                "Job event cursor is invalid",
            ) from error
        next_cursor = str(events[-1].sequence) if len(events) == page_limit else None
        return JobEventPageResponse(
            job=_serialize_job(active, job),
            items=[
                JobEventResponse(
                    job_id=event.job_id,
                    sequence=event.sequence,
                    event_type=event.event_type,
                    payload=event.payload,
                    job_state=event.job_state.value,
                    attempt_number=event.attempt_number,
                    created_at=event.created_at,
                )
                for event in events
            ],
            next_cursor=next_cursor,
        )

    @app.get(
        "/v1/gpu/jobs/{job_id}/events",
        responses={
            400: {"model": ErrorResponse},
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
        },
    )
    async def stream_job_events(
        job_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> Response:
        active = get_harness(request)
        user_id = str(principal.user_id)
        after_sequence = _parse_event_cursor(request.headers.get("last-event-id"))
        try:
            initial_job = active.get_job_for_user(user_id=user_id, job_id=job_id)
            initial_events = active.store.list_events_for_user(
                user_id=user_id,
                job_id=job_id,
                after_sequence=after_sequence,
                limit=resolved_settings.api_sse_batch_size,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "job_not_found",
                "Job not found",
            ) from None
        except InvalidJobEventCursorError as error:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                "invalid_event_cursor",
                "Job event cursor is invalid",
            ) from error

        response_headers = {"X-Accel-Buffering": "no"}
        if initial_job.state in _TERMINAL_JOB_STATES:
            return Response(
                content="".join(_serialize_sse_event(event) for event in initial_events),
                media_type="text/event-stream",
                headers=response_headers,
            )

        async def event_stream() -> AsyncIterator[str]:
            cursor = after_sequence
            pending = initial_events
            loop = asyncio.get_running_loop()
            keepalive_at = loop.time() + resolved_settings.api_sse_keepalive_seconds
            while True:
                for event in pending:
                    cursor = event.sequence
                    yield _serialize_sse_event(event)

                job = await asyncio.to_thread(
                    active.get_job_for_user,
                    user_id=user_id,
                    job_id=job_id,
                )
                pending = await asyncio.to_thread(
                    active.store.list_events_for_user,
                    user_id=user_id,
                    job_id=job_id,
                    after_sequence=cursor,
                    limit=resolved_settings.api_sse_batch_size,
                )
                if pending:
                    continue
                if job.state in _TERMINAL_JOB_STATES:
                    return
                if await request.is_disconnected():
                    return

                await asyncio.sleep(resolved_settings.api_sse_poll_seconds)
                if loop.time() >= keepalive_at:
                    yield ": keepalive\n\n"
                    keepalive_at = loop.time() + resolved_settings.api_sse_keepalive_seconds

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers=response_headers,
        )

    @app.get(
        "/v1/artifacts/{artifact_id}",
        responses={
            401: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def download_artifact(
        artifact_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> Response:
        if resolved_artifact_reader is None:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "artifact_not_found",
                "Artifact not found",
            )
        try:
            download = await asyncio.to_thread(
                resolved_artifact_reader.read_for_owner,
                owner_id=UserId(str(principal.user_id)),
                artifact_id=ArtifactId(artifact_id),
            )
        except (KeyError, ValueError):
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "artifact_not_found",
                "Artifact not found",
            ) from None
        except Exception as error:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "artifact_unavailable",
                "Artifact is temporarily unavailable",
            ) from error
        return Response(
            content=download.content,
            media_type=download.media_type,
            headers={
                "Cache-Control": "private, no-store",
                "ETag": f'"sha256:{download.sha256}"',
                "X-Artifact-SHA256": download.sha256,
            },
        )

    @app.get(
        "/v1/gpu/jobs/{job_id}",
        response_model=JobResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def get_job(
        job_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        active = get_harness(request)
        try:
            job = active.get_job_for_user(user_id=str(principal.user_id), job_id=job_id)
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "job_not_found",
                "Job not found",
            ) from None
        return _serialize_job(active, job)

    @app.delete(
        "/v1/gpu/jobs/{job_id}",
        response_model=JobResponse,
        responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    )
    async def cancel_job(
        job_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        active = get_harness(request)
        try:
            job = await active.cancel_for_user(
                user_id=str(principal.user_id),
                job_id=job_id,
            )
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "job_not_found",
                "Job not found",
            ) from None
        return _serialize_job(active, job)

    @app.post(
        "/v1/gpu/jobs/{job_id}/retry",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorResponse},
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            429: {"model": ErrorResponse},
        },
    )
    async def retry_job(
        job_id: str,
        request: Request,
        principal: PrincipalDependency,
    ) -> JobResponse:
        active = get_harness(request)
        user_id = str(principal.user_id)
        try:
            source = active.get_job_for_user(user_id=user_id, job_id=job_id)
        except KeyError:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "job_not_found",
                "Job not found",
            ) from None
        if source.kind == "music.iterate":
            if source.state not in {
                JobState.FAILED,
                JobState.CANCELLED,
                JobState.DEAD_LETTERED,
            }:
                raise ApiError(
                    status.HTTP_409_CONFLICT,
                    "job_not_retryable",
                    "Only failed, cancelled, or dead-lettered jobs can be retried",
                )
            try:
                raw_iteration = source.payload.get("iteration_request")
                approval_id = source.payload.get("approval_id")
                stored_checksum = source.payload.get("iteration_request_checksum")
                if not isinstance(raw_iteration, dict) or not isinstance(approval_id, str):
                    raise AudioIterationError("Iteration request is unavailable")
                iteration = edit_request_from_json(cast(JsonObject, raw_iteration))
                exact_checksum = audio_edit_request_checksum(iteration)
                if stored_checksum != exact_checksum:
                    raise AudioIterationError("Iteration approval binding is invalid")
                descriptor = next(
                    item
                    for item in (
                        HEARTMULA_DESCRIPTOR,
                        ACE_STEP_INSTRUMENTAL_DESCRIPTOR,
                        FAKE_STUDIO_DESCRIPTOR,
                    )
                    if item.backend_id == iteration.backend_id
                    and item.source_revision == iteration.backend_revision
                )
                candidate = build_audio_iteration_candidate(
                    source=iteration.source,
                    requested_operation=iteration.requested_operation,
                    selection=iteration.selection,
                    instruction=iteration.instruction,
                    descriptor=descriptor,
                    seed=iteration.seed,
                    reference=iteration.reference,
                )
                if candidate.request_checksum != exact_checksum:
                    raise AudioIterationError("Iteration request changed before retry")
                retried = AudioIterationSubmissionService(
                    get_approval_repository(request),
                    active,
                    get_artifact_reader(),
                    resolved_settings.transfer_root,
                ).submit(
                    user_id=principal.user_id,
                    candidate=candidate,
                    approval_id=approval_id,
                    idempotency_key=f"retry:{source.id}",
                    max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
                )
            except (
                ApprovalPolicyError,
                AudioIterationError,
                StopIteration,
                ToolPolicyError,
                TypeError,
                ValueError,
            ) as error:
                raise ApiError(
                    status.HTTP_409_CONFLICT,
                    "iteration_approval_required",
                    "The original exact iteration approval is unavailable",
                ) from error
            except UserJobQuotaExceededError as error:
                raise ApiError(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    "active_job_quota_exceeded",
                    "Active GPU job quota exceeded",
                ) from error
            return _serialize_job(active, retried)
        if source.kind != "music.generate":
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "job_retry_not_supported",
                "Only approval-bound generation jobs can be retried here",
            )
        generation_payload = source.payload.get("generation_request")
        approval_id = source.payload.get("approval_id")
        stored_checksum = source.payload.get("generation_request_checksum")
        try:
            if not isinstance(generation_payload, dict):
                raise GenerationContractError("Generation request is unavailable")
            generation_request = request_from_json(generation_payload)
            exact_checksum = generation_request_checksum(generation_request)
            if not isinstance(approval_id, str) or stored_checksum != exact_checksum:
                raise GenerationContractError("Generation approval binding is invalid")
            get_approval_repository(request).require_approved(
                approval_id=approval_id,
                user_id=principal.user_id,
                project_id=generation_request.project_id,
                action=generation_approval_action(exact_checksum),
                risk=RiskClass.GPU,
            )
        except (ApprovalPolicyError, GenerationContractError, TypeError, ValueError) as error:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "generation_approval_required",
                "The original exact generation approval is unavailable",
            ) from error
        if source.state not in {
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.DEAD_LETTERED,
        }:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "job_not_retryable",
                "Only failed, cancelled, or dead-lettered jobs can be retried",
            )
        payload = dict(source.payload)
        payload["retry_of_job_id"] = source.id
        try:
            retried = active.enqueue(
                user_id=user_id,
                kind=source.kind,
                payload=payload,
                idempotency_key=f"retry:{source.id}",
                max_active_jobs=resolved_settings.api_max_active_jobs_per_user,
            )
        except UserJobQuotaExceededError as error:
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "active_job_quota_exceeded",
                "Active GPU job quota exceeded",
            ) from error
        return _serialize_job(active, retried)

    def service_openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            routes=app.routes,
        )
        components = schema.setdefault("components", {})
        security_schemes = components.setdefault("securitySchemes", {})
        if resolved_settings.api_auth_mode == "development":
            security_name = "DevelopmentUserHeader"
            security_schemes[security_name] = {
                "type": "apiKey",
                "in": "header",
                "name": "X-User-Id",
                "description": "Local development identity only",
            }
        elif isinstance(resolved_authenticator, StaticCookieSessionAuthenticator):
            security_name = "BrowserSessionCookie"
            security_schemes[security_name] = {
                "type": "apiKey",
                "in": "cookie",
                "name": resolved_authenticator.cookie_name,
                "description": "Deployment-issued secure HttpOnly browser session",
            }
        else:
            security_name = "BearerAuth"
            security_schemes[security_name] = {
                "type": "http",
                "scheme": "bearer",
            }
        paths = schema.get("paths", {})
        if isinstance(paths, dict):
            for path, operations in paths.items():
                if not isinstance(path, str) or not path.startswith("/v1/"):
                    continue
                if not isinstance(operations, dict):
                    continue
                for operation in operations.values():
                    if isinstance(operation, dict):
                        operation["security"] = [{security_name: []}]
                        responses = operation.setdefault("responses", {})
                        if isinstance(responses, dict):
                            responses.setdefault(
                                "429",
                                {
                                    "description": "Request-rate quota exceeded",
                                    "content": {
                                        "application/json": {
                                            "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                                        }
                                    },
                                },
                            )
        app.openapi_schema = schema
        return schema

    app.openapi = service_openapi  # type: ignore[method-assign]

    return app


def _error_body(
    request: Request,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    request_id = getattr(request.state, "request_id", "req_unknown")
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": request_id,
    }
    if details is not None:
        error["details"] = details
    return {"error": error}


def _parse_event_cursor(value: str | None) -> int:
    if value is None or value == "":
        return 0
    if _EVENT_CURSOR.fullmatch(value) is None:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "invalid_event_cursor",
            "Job event cursor is invalid",
        )
    sequence = int(value)
    if sequence > 9_223_372_036_854_775_807:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "invalid_event_cursor",
            "Job event cursor is invalid",
        )
    return sequence


def _parse_chat_event_cursor(value: str | None) -> int:
    if value is None or value == "":
        return 0
    if _EVENT_CURSOR.fullmatch(value) is None:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "invalid_chat_cursor",
            "Chat event cursor is invalid",
        )
    sequence = int(value)
    if sequence > 9_223_372_036_854_775_807:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "invalid_chat_cursor",
            "Chat event cursor is invalid",
        )
    return sequence


def _serialize_sse_event(event: JobEvent) -> str:
    body = JobEventResponse(
        job_id=event.job_id,
        sequence=event.sequence,
        event_type=event.event_type,
        payload=event.payload,
        job_state=event.job_state.value,
        attempt_number=event.attempt_number,
        created_at=event.created_at,
    )
    data = json.dumps(
        body.model_dump(mode="json"),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"id: {event.sequence}\nevent: {event.event_type}\ndata: {data}\n\n"
