"""Proposal-only focused audio repair tools for the bounded planner."""

from __future__ import annotations

from agent_music.agent_harness import ToolContext, ToolDefinition, ToolRegistry
from agent_music.audio_iteration import AudioEditOperation, AudioSelection, plan_audio_edit
from agent_music.domain import JsonObject
from agent_music.project_repository import ProjectRepository


class AudioIterationToolService:
    """Expose capability negotiation without granting approval or job authority."""

    def __init__(self, repository: ProjectRepository) -> None:
        self._repository = repository

    def register(self, registry: ToolRegistry) -> None:
        registry.register(
            ToolDefinition(
                "audio.iteration.plan",
                (
                    "Plan the smallest non-destructive audio repair. This proposes only; the "
                    "browser must review the exact source, range, backend, and approval."
                ),
                {
                    "type": "object",
                    "properties": {
                        "requested_operation": {
                            "type": "string",
                            "enum": [item.value for item in AudioEditOperation],
                        },
                        "supported_operations": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "source_duration_seconds": {"type": "number"},
                        "start_seconds": {"type": "number"},
                        "end_seconds": {"type": "number"},
                        "section_id": {"type": ["string", "null"]},
                    },
                    "required": [
                        "requested_operation",
                        "supported_operations",
                        "source_duration_seconds",
                        "start_seconds",
                        "end_seconds",
                    ],
                    "additionalProperties": False,
                },
                self._plan,
                self._owns_project,
            )
        )

    def _owns_project(self, context: ToolContext, arguments: JsonObject) -> bool:
        try:
            self._repository.get_project(
                owner_id=context.user_id,
                project_id=context.project_id,
            )
        except KeyError:
            return False
        return True

    @staticmethod
    def _plan(context: ToolContext, arguments: JsonObject) -> JsonObject:
        del context
        operation = AudioEditOperation(_string(arguments, "requested_operation"))
        source_duration = _number(arguments, "source_duration_seconds")
        selection = AudioSelection(
            _number(arguments, "start_seconds"),
            _number(arguments, "end_seconds"),
            _optional_string(arguments, "section_id"),
        )
        selection.validate(source_duration_seconds=source_duration, operation=operation)
        raw_supported = arguments.get("supported_operations")
        if not isinstance(raw_supported, list) or not all(
            isinstance(item, str) for item in raw_supported
        ):
            raise TypeError("supported_operations must be a string list")
        plan = plan_audio_edit(
            operation,
            supported_operations=frozenset(item for item in raw_supported if isinstance(item, str)),
        )
        return {
            "requested_operation": plan.requested_operation.value,
            "executed_operation": (
                plan.executed_operation.value if plan.executed_operation is not None else None
            ),
            "execution_mode": plan.execution_mode.value,
            "supported_operations": [item.value for item in plan.supported_operations],
            "explanation": plan.explanation,
            "selection": {
                "start_seconds": selection.start_seconds,
                "end_seconds": selection.end_seconds,
                "section_id": selection.section_id,
            },
        }


def _string(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} must be a non-empty string")
    return value


def _optional_string(payload: JsonObject, name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string or null")
    return value


def _number(payload: JsonObject, name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{name} must be numeric")
    return float(value)
