"""Application service binding durable chat history to the bounded agent harness."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Protocol

from agent_music.agent_harness import (
    AgentCancelledError,
    AgentEvent,
    EventKind,
    Message,
    PlannerError,
    Role,
    ToolContext,
)
from agent_music.chat_repository import (
    ChatConversation,
    ChatEvent,
    ChatEventKind,
    ChatEventPage,
    ChatRepository,
    ChatRole,
    ChatTurnClaim,
    StaleChatLeaseError,
)
from agent_music.domain import JsonValue, ProjectId, UserId

_INTERNAL_REFERENCE_PREFIX = r"rev|prj|approval|job|turn|call|cnv|artifact|take"
_INTERNAL_REFERENCE_PATTERN = (
    rf"(?:{_INTERNAL_REFERENCE_PREFIX})_"
    r"[A-Za-z0-9][A-Za-z0-9_-]{2,}"
    r"|call-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
)
_INTERNAL_REFERENCE = re.compile(rf"\b(?:{_INTERNAL_REFERENCE_PATTERN})\b", re.IGNORECASE)
_INTERNAL_REFERENCE_PARENTHETICAL = re.compile(
    rf"\s*\((?:`)?(?:{_INTERNAL_REFERENCE_PATTERN})(?:`)?\)",
    re.IGNORECASE,
)
_LABELED_INTERNAL_REFERENCE = re.compile(
    r"\b(?P<label>revision|brief|blueprint|lyrics|generation plan|project|approval|job|"
    r"turn|tool call|call|conversation|artifact|take)\s*(?::|#)?\s*(?:`)?"
    rf"(?:{_INTERNAL_REFERENCE_PATTERN})(?:`)?",
    re.IGNORECASE,
)
_CHECKSUM_REFERENCE = re.compile(r"\b[0-9a-f]{64}\b", re.IGNORECASE)
_REFERENCE_LABELS = {
    "rev": "the saved version",
    "prj": "this project",
    "approval": "the approval",
    "job": "the queued job",
    "turn": "the conversation step",
    "call": "the tool action",
    "cnv": "the conversation",
    "artifact": "the generated artifact",
    "take": "the generated take",
}
_VIETNAMESE_CHARACTERS = frozenset(
    "ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
)


class ChatExecutor(Protocol):
    """Bounded agent execution contract used by the durable chat service."""

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]: ...


class ChatActionResolver(Protocol):
    """Deterministic exact-action resolver checked before planner execution."""

    def resolve(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        content: str,
    ) -> tuple[AgentEvent, ...] | None: ...


class UnavailableChatExecutor:
    """Safe service behavior when no planner has been configured."""

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]:
        del context, messages
        if is_cancelled is not None and is_cancelled():
            raise AgentCancelledError("Agent execution cancelled")
        yield AgentEvent(
            EventKind.WARNING,
            {
                "code": "planner_unavailable",
                "message": "The planner is not configured for this service process.",
            },
        )
        yield AgentEvent(
            EventKind.TEXT,
            {
                "text": (
                    "Chat history is available, but this service process has no configured "
                    "planner. Your project revisions were not changed."
                ),
                "finish_reason": "unavailable",
            },
        )


class ChatService:
    """Persist user turns before execution and every event before publication."""

    def __init__(
        self,
        repository: ChatRepository,
        executor: ChatExecutor | None = None,
        *,
        action_resolver: ChatActionResolver | None = None,
        lease_seconds: float = 300.0,
        stream_chunk_words: int = 1,
        stream_max_chunks: int = 60,
        stream_interval_seconds: float = 0.12,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("Chat lease duration must be positive")
        if stream_chunk_words <= 0 or stream_max_chunks <= 0:
            raise ValueError("Chat response stream bounds must be positive")
        if not math.isfinite(stream_interval_seconds) or stream_interval_seconds < 0:
            raise ValueError("Chat response stream interval cannot be negative")
        self._repository = repository
        self._executor = executor or UnavailableChatExecutor()
        self._action_resolver = action_resolver
        self._lease_seconds = lease_seconds
        self._stream_chunk_words = stream_chunk_words
        self._stream_max_chunks = stream_max_chunks
        self._stream_interval_seconds = stream_interval_seconds
        self._sleeper = sleeper

    def open_conversation(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
    ) -> ChatConversation:
        """Create the project conversation if needed and recover expired work."""

        self._repository.get_or_create_conversation(
            owner_id=owner_id,
            project_id=project_id,
        )
        self._repository.recover_expired(owner_id=owner_id, project_id=project_id)
        return self._repository.get_conversation(owner_id=owner_id, project_id=project_id)

    def submit(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        content: str,
        client_message_id: str,
    ) -> ChatTurnClaim:
        """Durably accept one idempotent message before planner execution."""

        self._repository.get_or_create_conversation(owner_id=owner_id, project_id=project_id)
        return self._repository.begin_user_turn(
            owner_id=owner_id,
            project_id=project_id,
            content=content,
            client_message_id=client_message_id,
            lease_seconds=self._lease_seconds,
        )

    def execute_turn(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        claim: ChatTurnClaim,
    ) -> None:
        """Run a claimed turn and durably append safe card events."""

        if not claim.created or claim.lease_token is None:
            return
        user_turn_id = claim.turn.id
        lease_token = claim.lease_token
        turns = self._repository.list_turns(owner_id=owner_id, project_id=project_id)
        messages = tuple(
            Message(
                Role.USER if turn.role is ChatRole.USER else Role.ASSISTANT,
                turn.content,
            )
            for turn in turns
        )
        context = ToolContext(
            user_id=owner_id,
            project_id=project_id,
            actor=str(owner_id),
            turn_id=user_turn_id,
        )
        emitted_text = False

        def is_cancelled() -> bool:
            return self._repository.is_cancel_requested(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
            )

        try:
            if is_cancelled():
                raise AgentCancelledError("Agent execution cancelled")
            resolved_events = (
                self._action_resolver.resolve(
                    owner_id=owner_id,
                    project_id=project_id,
                    user_turn_id=user_turn_id,
                    content=claim.turn.content,
                )
                if self._action_resolver is not None
                else None
            )
            event_stream: Iterator[AgentEvent]
            if resolved_events is None:
                event_stream = self._executor.run_stream(
                    context,
                    messages,
                    is_cancelled=is_cancelled,
                )
            else:
                event_stream = iter(resolved_events)
            for event in event_stream:
                event_type = ChatEventKind(event.kind.value)
                if event.kind is EventKind.TEXT:
                    text = event.data.get("text")
                    if not isinstance(text, str) or not text.strip():
                        raise PlannerError("Planner returned an empty final response")
                    text = _sanitize_assistant_text(text)
                    self._publish_text_response(
                        owner_id=owner_id,
                        project_id=project_id,
                        user_turn_id=user_turn_id,
                        lease_token=lease_token,
                        text=text,
                        final_payload={**event.data, "text": text},
                        is_cancelled=is_cancelled,
                    )
                    emitted_text = True
                    continue
                self._repository.append_event(
                    owner_id=owner_id,
                    project_id=project_id,
                    user_turn_id=user_turn_id,
                    lease_token=lease_token,
                    event_type=event_type,
                    payload=event.data,
                    lease_seconds=self._lease_seconds,
                )
            if not emitted_text:
                self._append_safe_event(
                    owner_id=owner_id,
                    project_id=project_id,
                    user_turn_id=user_turn_id,
                    lease_token=lease_token,
                    event_type=ChatEventKind.WARNING,
                    payload={
                        "code": "response_without_text",
                        "message": "The agent finished without a final text response.",
                    },
                )
        except AgentCancelledError:
            self._append_safe_event(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                event_type=ChatEventKind.RECOVERY,
                payload={
                    "code": "response_cancelled",
                    "message": (
                        "The response was cancelled. Any committed project revision remains "
                        "authoritative and visible in document history."
                    ),
                },
            )
        except PlannerError as error:
            self._append_safe_event(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                event_type=ChatEventKind.ERROR,
                payload={"code": "planner_failed", "message": str(error)},
            )
            recovery_text = _planner_failure_response(claim.turn.content)
            self._publish_text_response(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                text=recovery_text,
                final_payload={
                    "text": recovery_text,
                    "finish_reason": "planner_failed",
                },
                is_cancelled=is_cancelled,
            )
        except StaleChatLeaseError:
            return
        except Exception:
            self._append_safe_event(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                event_type=ChatEventKind.ERROR,
                payload={
                    "code": "agent_failed",
                    "message": "The agent response failed safely; project authority is intact.",
                },
            )
        try:
            self._repository.finish_turn(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
            )
        except StaleChatLeaseError:
            return

    def cancel(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
    ) -> ChatConversation:
        """Request bounded cooperative cancellation of the active response."""

        return self._repository.request_cancel(
            owner_id=owner_id,
            project_id=project_id,
            user_turn_id=user_turn_id,
        )

    def replay(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        after_sequence: int,
        limit: int,
    ) -> ChatEventPage:
        """Recover expired work and replay events from an exclusive cursor."""

        self.open_conversation(owner_id=owner_id, project_id=project_id)
        return self._repository.list_events(
            owner_id=owner_id,
            project_id=project_id,
            after_sequence=after_sequence,
            limit=limit,
        )

    def _append_safe_event(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
        event_type: ChatEventKind,
        payload: dict[str, str],
    ) -> ChatEvent | None:
        try:
            return self._repository.append_event(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                event_type=event_type,
                payload=payload,
                lease_seconds=self._lease_seconds,
            )
        except StaleChatLeaseError:
            return None

    def _publish_text_response(
        self,
        *,
        owner_id: UserId,
        project_id: ProjectId,
        user_turn_id: str,
        lease_token: str,
        text: str,
        final_payload: Mapping[str, JsonValue],
        is_cancelled: Callable[[], bool],
    ) -> None:
        """Publish replayable response deltas before the authoritative final turn."""

        chunks = _response_chunks(
            text,
            target_words=self._stream_chunk_words,
            max_chunks=self._stream_max_chunks,
        )
        for index, chunk in enumerate(chunks, start=1):
            if is_cancelled():
                raise AgentCancelledError("Agent execution cancelled")
            self._repository.append_event(
                owner_id=owner_id,
                project_id=project_id,
                user_turn_id=user_turn_id,
                lease_token=lease_token,
                event_type=ChatEventKind.TEXT_DELTA,
                payload={"text": chunk, "stream_id": user_turn_id, "index": index},
                lease_seconds=self._lease_seconds,
            )
            if self._stream_interval_seconds > 0:
                self._sleeper(self._stream_interval_seconds)
        if is_cancelled():
            raise AgentCancelledError("Agent execution cancelled")
        self._repository.append_event(
            owner_id=owner_id,
            project_id=project_id,
            user_turn_id=user_turn_id,
            lease_token=lease_token,
            event_type=ChatEventKind.TEXT,
            payload={**final_payload, "stream_id": user_turn_id},
            lease_seconds=self._lease_seconds,
            assistant_content=text,
        )


def _response_chunks(text: str, *, target_words: int, max_chunks: int) -> tuple[str, ...]:
    word_units = tuple(re.findall(r"\S+\s*|\s+", text))
    words_per_chunk = max(target_words, math.ceil(len(word_units) / max_chunks))
    return tuple(
        "".join(word_units[index : index + words_per_chunk])
        for index in range(0, len(word_units), words_per_chunk)
    )


def _sanitize_assistant_text(text: str) -> str:
    """Keep server identifiers out of normal user-facing assistant prose."""

    without_parentheticals = _INTERNAL_REFERENCE_PARENTHETICAL.sub("", text)
    without_labeled_identifiers = _LABELED_INTERNAL_REFERENCE.sub(
        lambda match: match.group("label"),
        without_parentheticals,
    )

    def replace_reference(match: re.Match[str]) -> str:
        identifier = match.group(0)
        separator = "_" if "_" in identifier else "-"
        kind = identifier.split(separator, maxsplit=1)[0].casefold()
        return _REFERENCE_LABELS[kind]

    without_identifiers = _INTERNAL_REFERENCE.sub(
        replace_reference,
        without_labeled_identifiers,
    )
    return _CHECKSUM_REFERENCE.sub("the request checksum", without_identifiers)


def _planner_failure_response(user_text: str) -> str:
    vietnamese = any(character.casefold() in _VIETNAMESE_CHARACTERS for character in user_text)
    if vietnamese:
        return (
            "Kết nối với trình lập kế hoạch vừa bị gián đoạn. Project không bị thay đổi; "
            "hãy gửi lại yêu cầu này để tiếp tục."
        )
    return (
        "The planning connection was interrupted. Your project was not changed; "
        "send this request again to continue."
    )
