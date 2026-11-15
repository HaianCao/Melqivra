"""Deterministic user confirmations for exact pending chat actions."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from agent_music.agent_harness import AgentEvent, EventKind, ToolPolicyError
from agent_music.approval_repository import (
    ApprovalDecision,
    ApprovalPolicyError,
    ApprovalRepository,
    RiskClass,
)
from agent_music.chat_repository import ChatEvent, ChatEventKind, ChatRepository
from agent_music.creative import CreativePlanningError
from agent_music.domain import DocumentType, JsonValue, ProjectId, RevisionId, UserId
from agent_music.generation_service import (
    GenerationCandidate,
    GenerationSubmissionService,
    JobSubmitter,
    build_generation_candidates,
    generation_approval_action,
)
from agent_music.job_store import UserJobQuotaExceededError
from agent_music.project_repository import ProjectRepository, RevisionConflictError

_REVISION_CONFIRMATIONS = frozenset(
    {
        "accept",
        "accept it",
        "approve",
        "approve it",
        "chấp nhận",
        "chấp nhận đi",
        "đồng ý",
        "đồng ý duyệt",
        "duyệt",
        "duyệt đi",
    }
)
_GENERATION_CONFIRMATIONS = frozenset(
    {
        "approve and generate",
        "create audio",
        "generate",
        "generate audio",
        "generate it",
        "generate music",
        "generate đi",
        "bắt đầu tạo nhạc",
        "duyệt và tạo nhạc",
        "tạo audio",
        "tạo bài hát",
        "tạo nhạc",
        "tạo nhạc đi",
    }
)
_DOCUMENT_LABELS = {
    DocumentType.BRIEF: "Brief",
    DocumentType.BLUEPRINT: "Blueprint",
    DocumentType.LYRICS: "Lyrics",
    DocumentType.GENERATION_PLAN: "Generation plan",
}
_DOCUMENT_COMMANDS = {
    "brief": DocumentType.BRIEF,
    "blueprint": DocumentType.BLUEPRINT,
    "lyrics": DocumentType.LYRICS,
    "generation plan": DocumentType.GENERATION_PLAN,
}
_TARGETED_GENERATION = re.compile(
    r"^(?:approve and generate|generate) with "
    r"(?P<backend>[a-z0-9][a-z0-9_.-]{0,99})$"
)


@dataclass(frozen=True, slots=True)
class _PendingRevision:
    document_type: DocumentType
    revision_id: RevisionId


class PendingChatActionResolver:
    """Resolve exact chat confirmations without asking the planner to interpret them."""

    def __init__(
        self,
        *,
        chats: ChatRepository,
        projects: ProjectRepository,
        approvals: ApprovalRepository,
        jobs: JobSubmitter,
        max_active_jobs: int | None = None,
        candidate_builder: Callable[..., tuple[GenerationCandidate, ...]] = (
            build_generation_candidates
        ),
    ) -> None:
        self._chats = chats
        self._projects = projects
        self._approvals = approvals
        self._jobs = jobs
        self._max_active_jobs = max_active_jobs
        self._candidate_builder = candidate_builder

    def resolve(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        content: str,
    ) -> tuple[AgentEvent, ...] | None:
        """Return authoritative action events, or ``None`` for a normal planner turn."""

        command = _normalized_command(content)
        targeted_revision = _targeted_revision(command)
        if targeted_revision is not None:
            return self._accept_pending_revision(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                document_type=targeted_revision,
            )
        if command in _REVISION_CONFIRMATIONS:
            return self._accept_pending_revision(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
            )
        targeted_backend = _targeted_generation_backend(command)
        if targeted_backend is not None:
            return self._approve_and_generate(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                backend_id=targeted_backend,
            )
        if command in _GENERATION_CONFIRMATIONS:
            return self._approve_and_generate(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
            )
        return None

    def _accept_pending_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        document_type: DocumentType | None = None,
    ) -> tuple[AgentEvent, ...]:
        pending = self._pending_revisions(owner_id=owner_id, project_id=project_id)
        if document_type is not None:
            pending = tuple(item for item in pending if item.document_type is document_type)
        if not pending:
            target_label = (
                f" for {_DOCUMENT_LABELS[document_type]}" if document_type is not None else ""
            )
            return _text_events(
                f"There is no current revision{target_label} waiting for acceptance. Ask me to "
                "prepare a revision first, or review the current documents."
            )
        if len(pending) > 1:
            labels = ", ".join(_DOCUMENT_LABELS[item.document_type] for item in pending)
            return _text_events(
                f"I found {len(pending)} revisions waiting for a decision: {labels}. "
                "Choose the Accept button on the specific revision you want; a general "
                "confirmation cannot choose among them."
            )
        target = pending[0]
        try:
            self._projects.accept_revision(
                owner_id=owner_id,
                project_id=project_id,
                document_type=target.document_type,
                revision_id=target.revision_id,
                expected_working_revision_id=target.revision_id,
            )
        except (KeyError, RevisionConflictError, ValueError):
            return _text_events(
                "That revision changed before it could be accepted. I did not accept "
                "anything; review the newest revision and confirm again."
            )
        label = _DOCUMENT_LABELS[target.document_type]
        return (
            _result_event(
                user_turn_id,
                "revision.accept",
                {
                    "accepted": True,
                    "document_type": target.document_type.value,
                    "revision_id": str(target.revision_id),
                },
            ),
            AgentEvent(
                EventKind.TEXT,
                {
                    "text": (
                        f"{label} accepted. This only accepts that exact document revision; "
                        "it does not start audio generation."
                    ),
                    "finish_reason": "action_resolved",
                },
            ),
        )

    def _pending_revisions(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> tuple[_PendingRevision, ...]:
        proposed: dict[tuple[DocumentType, RevisionId], _PendingRevision] = {}
        for event in self._events(owner_id=owner_id, project_id=project_id):
            target = _revision_target(event)
            if target is not None:
                proposed[(target.document_type, target.revision_id)] = target
        index = self._projects.get_index(owner_id=owner_id, project_id=project_id)
        selections = {selection.document_type: selection for selection in index.selections}
        return tuple(
            target
            for target in proposed.values()
            if (selection := selections.get(target.document_type)) is not None
            and selection.working_revision_id == target.revision_id
            and selection.accepted_revision_id != target.revision_id
        )

    def _events(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> Iterator[ChatEvent]:
        after = 0
        while True:
            page = self._chats.list_events(
                owner_id=owner_id,
                project_id=project_id,
                after_sequence=after,
                limit=100,
            )
            yield from page.items
            if page.next_cursor is None:
                return
            after = int(page.next_cursor)

    def _approve_and_generate(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        backend_id: str | None = None,
    ) -> tuple[AgentEvent, ...]:
        try:
            candidates = self._candidate_builder(
                self._projects,
                owner_id=owner_id,
                project_id=project_id,
            )
        except (CreativePlanningError, KeyError, ValueError):
            return _text_events(
                "Audio generation is not ready yet. Ask me to complete the Brief, Blueprint, "
                "Lyrics when needed, and Generation plan first."
            )
        if backend_id is not None:
            candidates = tuple(
                candidate
                for candidate in candidates
                if candidate.backend.backend_id.casefold() == backend_id
            )
        if not candidates:
            if backend_id is not None:
                return _text_events(
                    "That exact generation backend is no longer available for the current "
                    "song plan. I did not schedule GPU work."
                )
            return _text_events(
                "No verified backend supports this language, duration, and vocal "
                "mode. I did not schedule GPU work."
            )
        if len(candidates) > 1:
            backends = ", ".join(candidate.backend.backend_id for candidate in candidates)
            return _text_events(
                "More than one exact generation backend is available: "
                f"{backends}. Choose the Generate button for the backend you want."
            )
        candidate = candidates[0]
        service = GenerationSubmissionService(self._approvals, self._jobs)
        action = generation_approval_action(candidate.request_checksum)
        try:
            approval = self._approvals.latest_for_action(
                user_id=owner_id,
                project_id=project_id,
                action=action,
                risk=RiskClass.GPU,
            )
            if approval is None or approval.decision is ApprovalDecision.REJECTED:
                approval = service.propose_approval(user_id=owner_id, candidate=candidate)
            if approval.decision is ApprovalDecision.PENDING:
                approval = self._approvals.decide(
                    approval_id=approval.approval_id,
                    user_id=owner_id,
                    approved=True,
                    actor="chat_user",
                )
            job = service.submit(
                user_id=owner_id,
                contract=candidate.contract,
                request=candidate.request,
                approval_id=approval.approval_id,
                idempotency_key=f"generation:{approval.approval_id}",
                max_active_jobs=self._max_active_jobs,
            )
        except (
            ApprovalPolicyError,
            ToolPolicyError,
            UserJobQuotaExceededError,
            ValueError,
        ):
            return _text_events(
                "The exact generation request was not queued, and no backend fallback was used. "
                "Review the current generation contract and try again."
            )
        return (
            _result_event(
                user_turn_id,
                "music.generate",
                {
                    "approval_id": approval.approval_id,
                    "backend_id": candidate.backend.backend_id,
                    "job_id": job.id,
                    "job_state": job.state.value,
                    "request_checksum": candidate.request_checksum,
                },
            ),
            AgentEvent(
                EventKind.TEXT,
                {
                    "text": (
                        "The exact generation contract is approved and queued with "
                        f"{candidate.backend.backend_id}. Job {job.id} is {job.state.value}; "
                        "you can follow its durable progress in Generate."
                    ),
                    "finish_reason": "action_resolved",
                },
            ),
        )


def _normalized_command(content: str) -> str:
    normalized = unicodedata.normalize("NFKC", content).casefold().strip()
    normalized = re.sub(r"[.!?…]+$", "", normalized).strip()
    return re.sub(r"\s+", " ", normalized)


def _targeted_revision(command: str) -> DocumentType | None:
    for prefix in ("accept ", "approve ", "chấp nhận ", "duyệt "):
        if command.startswith(prefix):
            return _DOCUMENT_COMMANDS.get(command.removeprefix(prefix))
    return None


def _targeted_generation_backend(command: str) -> str | None:
    match = _TARGETED_GENERATION.fullmatch(command)
    return match.group("backend") if match is not None else None


def _revision_target(event: ChatEvent) -> _PendingRevision | None:
    if event.event_type is not ChatEventKind.APPROVAL:
        return None
    action = event.payload.get("action")
    document_type = event.payload.get("document_type")
    revision_id = event.payload.get("revision_id")
    if action != "revision.accept" or not isinstance(document_type, str):
        return None
    if not isinstance(revision_id, str):
        return None
    try:
        return _PendingRevision(DocumentType(document_type), RevisionId(revision_id))
    except ValueError:
        return None


def _result_event(
    user_turn_id: str,
    tool_name: str,
    payload: dict[str, JsonValue],
) -> AgentEvent:
    return AgentEvent(
        EventKind.RESULT,
        {
            **payload,
            "tool_name": tool_name,
            "tool_call_id": f"chat_action_{user_turn_id}",
        },
    )


def _text_events(text: str) -> tuple[AgentEvent, ...]:
    return (
        AgentEvent(
            EventKind.TEXT,
            {"text": text, "finish_reason": "action_not_available"},
        ),
    )
