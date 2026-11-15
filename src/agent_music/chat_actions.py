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

_GENERATION_CONFIRMATIONS = frozenset(
    {
        "accept",
        "accept it",
        "approve",
        "approve it",
        "approve and generate",
        "create audio",
        "generate",
        "generate audio",
        "generate it",
        "generate music",
        "generate đi",
        "go ahead",
        "ok",
        "okay",
        "yes",
        "yes please",
        "bắt đầu tạo nhạc",
        "chấp nhận",
        "chấp nhận đi",
        "có",
        "duyệt",
        "duyệt đi",
        "duyệt và tạo nhạc",
        "được",
        "được rồi",
        "đồng ý",
        "đồng ý đi",
        "đồng ý duyệt",
        "tạo audio",
        "tạo bài hát",
        "tạo nhạc",
        "tạo nhạc đi",
        "ừ",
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
                vietnamese=_is_vietnamese_command(command),
            )
        targeted_backend = _targeted_generation_backend(command)
        if targeted_backend is not None:
            return self._approve_and_generate(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                backend_id=targeted_backend,
                vietnamese=_is_vietnamese_command(command),
            )
        if command in _GENERATION_CONFIRMATIONS:
            return self._approve_and_generate(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                vietnamese=_is_vietnamese_command(command),
            )
        return None

    def _accept_pending_revision(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        document_type: DocumentType | None = None,
        vietnamese: bool = False,
    ) -> tuple[AgentEvent, ...]:
        pending = self._pending_revisions(owner_id=owner_id, project_id=project_id)
        if document_type is not None:
            pending = tuple(item for item in pending if item.document_type is document_type)
        if not pending:
            target_label = (
                (
                    f" cho {_DOCUMENT_LABELS[document_type]}"
                    if vietnamese
                    else f" for {_DOCUMENT_LABELS[document_type]}"
                )
                if document_type is not None
                else ""
            )
            return _text_events(
                f"Không có phiên bản hiện tại{target_label} đang chờ chọn. Hãy yêu cầu tôi "
                "chuẩn bị nội dung trước hoặc xem lại trong Documents."
                if vietnamese
                else (
                    f"There is no current revision{target_label} waiting for acceptance. "
                    "Ask me to prepare a revision first, or review the current documents."
                )
            )
        if len(pending) > 1:
            labels = ", ".join(_DOCUMENT_LABELS[item.document_type] for item in pending)
            return _text_events(
                f"Có {len(pending)} tài liệu đang chờ chọn: {labels}. Hãy mở đúng tài liệu "
                "trong Documents; tôi sẽ không đoán thay bạn."
                if vietnamese
                else (
                    f"I found {len(pending)} revisions waiting for a decision: {labels}. "
                    "Open the exact document in Documents; I will not guess among them."
                )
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
                "Tài liệu đã thay đổi trước khi được chọn. Tôi không thay đổi lựa chọn nào; "
                "hãy xem phiên bản mới nhất rồi thử lại."
                if vietnamese
                else (
                    "That revision changed before it could be accepted. I did not accept "
                    "anything; review the newest revision and confirm again."
                )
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
                        f"Đã chọn {label}. Thao tác này chỉ chọn đúng phiên bản tài liệu; "
                        "chưa bắt đầu tạo audio."
                        if vietnamese
                        else (
                            f"{label} accepted. This only accepts that exact document "
                            "revision; it does not start audio generation."
                        )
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
        vietnamese: bool = False,
    ) -> tuple[AgentEvent, ...]:
        try:
            candidates = self._candidate_builder(
                self._projects,
                owner_id=owner_id,
                project_id=project_id,
            )
        except (CreativePlanningError, KeyError, ValueError):
            return _text_events(
                "Chưa thể tạo audio. Hãy yêu cầu tôi hoàn thiện Brief, Blueprint, Lyrics "
                "nếu cần và Generation Plan trước."
                if vietnamese
                else (
                    "Audio generation is not ready yet. Ask me to complete the Brief, "
                    "Blueprint, Lyrics when needed, and Generation Plan first."
                )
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
                    "Engine tạo nhạc đã chọn không còn phù hợp với kế hoạch hiện tại. "
                    "Tôi chưa xếp hàng công việc GPU."
                    if vietnamese
                    else (
                        "That exact generation backend is no longer available for the "
                        "current song plan. I did not schedule GPU work."
                    )
                )
            return _text_events(
                "Chưa có engine đã được xác minh hỗ trợ ngôn ngữ, thời lượng và chế độ "
                "giọng hát này. Tôi chưa xếp hàng công việc GPU."
                if vietnamese
                else (
                    "No verified backend supports this language, duration, and vocal "
                    "mode. I did not schedule GPU work."
                )
            )
        if len(candidates) > 1:
            return _text_events(
                "Có nhiều engine phù hợp. Hãy chọn một nút Generate cụ thể để tôi không "
                "đoán hoặc tự đổi engine."
                if vietnamese
                else (
                    "More than one exact generation backend is available. Choose the "
                    "Generate button for the engine you want."
                )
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
                "Yêu cầu tạo nhạc chưa được xếp hàng và hệ thống không tự đổi engine. "
                "Hãy xem lại kế hoạch hiện tại rồi thử lại."
                if vietnamese
                else (
                    "The exact generation request was not queued, and no backend fallback "
                    "was used. Review the current song plan and try again."
                )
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
                        "Đã duyệt đúng kế hoạch hiện tại và đưa yêu cầu tạo nhạc vào hàng "
                        "đợi. Bạn có thể theo dõi tiến trình trong Generate."
                        if vietnamese
                        else (
                            "The current song plan is approved and queued. You can follow "
                            "its durable progress in Generate."
                        )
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


def _is_vietnamese_command(command: str) -> bool:
    vietnamese_markers = (
        "bắt đầu",
        "chấp nhận",
        "đồng ý",
        "được",
        "duyệt",
        "tạo ",
        "ừ",
    )
    return any(marker in command for marker in vietnamese_markers)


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
