"""Application service binding durable chat history to the bounded agent harness."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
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
from agent_music.domain import ProjectId, UserId


class ChatExecutor(Protocol):
    """Bounded agent execution contract used by the durable chat service."""

    def run_stream(
        self,
        context: ToolContext,
        messages: Sequence[Message],
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[AgentEvent]: ...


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
        lease_seconds: float = 300.0,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("Chat lease duration must be positive")
        self._repository = repository
        self._executor = executor or UnavailableChatExecutor()
        self._lease_seconds = lease_seconds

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
            for event in self._executor.run_stream(
                context,
                messages,
                is_cancelled=is_cancelled,
            ):
                event_type = ChatEventKind(event.kind.value)
                assistant_content: str | None = None
                if event.kind is EventKind.TEXT:
                    text = event.data.get("text")
                    if not isinstance(text, str) or not text.strip():
                        raise PlannerError("Planner returned an empty final response")
                    assistant_content = text
                    emitted_text = True
                self._repository.append_event(
                    owner_id=owner_id,
                    project_id=project_id,
                    user_turn_id=user_turn_id,
                    lease_token=lease_token,
                    event_type=event_type,
                    payload=event.data,
                    lease_seconds=self._lease_seconds,
                    assistant_content=assistant_content,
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
