"""Capability-aware immutable contracts for non-destructive audio iteration."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum

from agent_music.domain import (
    ArtifactId,
    JsonObject,
    ProjectId,
    RevisionId,
    TakeId,
    validate_identifier,
)
from agent_music.project_repository import canonical_json

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class AudioIterationError(ValueError):
    """An audio-iteration request violates an immutable product invariant."""


class AudioEditOperation(StrEnum):
    """User-visible focused audio operations."""

    REPAINT = "repaint"
    EXTEND = "extend"
    REGENERATE_SECTION = "regenerate_section"
    REFERENCE = "reference"


class EditExecutionMode(StrEnum):
    """Whether the exact backend can edit locally or needs a new full generation."""

    LOCAL_EDIT = "local_edit"
    FULL_GENERATION_REQUIRED = "full_generation_required"


@dataclass(frozen=True, slots=True)
class AudioSelection:
    """Exact half-open time selection in seconds."""

    start_seconds: float
    end_seconds: float
    section_id: str | None = None

    def validate(self, *, source_duration_seconds: float, operation: AudioEditOperation) -> None:
        if source_duration_seconds <= 0:
            raise AudioIterationError("Source duration must be positive")
        if self.start_seconds < 0 or self.end_seconds <= self.start_seconds:
            raise AudioIterationError("Audio selection must have a positive ordered range")
        if self.section_id is not None:
            validate_identifier(self.section_id)
        if operation is AudioEditOperation.EXTEND:
            if abs(self.start_seconds - source_duration_seconds) > 0.001:
                raise AudioIterationError("Extend must begin at the exact source boundary")
            if self.end_seconds > source_duration_seconds + 30:
                raise AudioIterationError("One extension may add at most 30 seconds")
        elif self.end_seconds > source_duration_seconds + 0.001:
            raise AudioIterationError("Local edit selection exceeds the source duration")


@dataclass(frozen=True, slots=True)
class SourceTakeSnapshot:
    """Checksummed immutable take identity captured before edit planning."""

    take_id: TakeId
    root_take_id: TakeId
    project_id: ProjectId
    plan_revision_id: RevisionId
    audio_artifact_id: ArtifactId
    audio_sha256: str
    duration_seconds: float
    source_revision_ids: tuple[RevisionId, ...]
    lineage_depth: int

    def validate(self) -> None:
        validate_identifier(str(self.take_id))
        validate_identifier(str(self.root_take_id))
        validate_identifier(str(self.project_id))
        validate_identifier(str(self.plan_revision_id))
        validate_identifier(str(self.audio_artifact_id))
        if not _SHA256.fullmatch(self.audio_sha256):
            raise AudioIterationError("Source audio checksum must be SHA-256")
        if self.duration_seconds <= 0:
            raise AudioIterationError("Source take duration must be positive")
        if not self.source_revision_ids:
            raise AudioIterationError("Source take revisions are required")
        for revision_id in self.source_revision_ids:
            validate_identifier(str(revision_id))
        if self.lineage_depth < 0 or self.lineage_depth > 1_000:
            raise AudioIterationError("Source lineage depth is invalid")
        if self.lineage_depth == 0 and self.root_take_id != self.take_id:
            raise AudioIterationError("A root take must identify itself as the root")


@dataclass(frozen=True, slots=True)
class AudioEditPlan:
    """Smallest supported execution route without silent whole-song fallback."""

    requested_operation: AudioEditOperation
    executed_operation: AudioEditOperation | None
    execution_mode: EditExecutionMode
    supported_operations: tuple[AudioEditOperation, ...]
    explanation: str

    @property
    def can_execute_locally(self) -> bool:
        return self.execution_mode is EditExecutionMode.LOCAL_EDIT


@dataclass(frozen=True, slots=True)
class AudioEditRequest:
    """Exact approved request sent through the durable iteration job boundary."""

    schema_version: int
    request_id: str
    project_id: ProjectId
    source: SourceTakeSnapshot
    requested_operation: AudioEditOperation
    executed_operation: AudioEditOperation
    selection: AudioSelection
    instruction: str
    backend_id: str
    backend_revision: str
    seed: int
    reference: SourceTakeSnapshot | None = None

    def validate(self) -> None:
        if self.schema_version != 1:
            raise AudioIterationError("Unsupported audio iteration schema")
        validate_identifier(self.request_id)
        validate_identifier(str(self.project_id))
        validate_identifier(self.backend_id)
        if not self.backend_revision.strip():
            raise AudioIterationError("Backend revision is required")
        if self.source.project_id != self.project_id:
            raise AudioIterationError("Source take belongs to another project")
        self.source.validate()
        self.selection.validate(
            source_duration_seconds=self.source.duration_seconds,
            operation=self.executed_operation,
        )
        if not self.instruction.strip() or len(self.instruction) > 2_000:
            raise AudioIterationError("Edit instruction must contain 1 to 2000 characters")
        if self.seed < 0:
            raise AudioIterationError("Edit seed must be non-negative")
        if self.requested_operation is AudioEditOperation.REGENERATE_SECTION:
            if self.executed_operation not in {
                AudioEditOperation.REPAINT,
                AudioEditOperation.REGENERATE_SECTION,
            }:
                raise AudioIterationError("Section regeneration selected an invalid repair")
        elif self.executed_operation is not self.requested_operation:
            raise AudioIterationError("Edit execution changed the requested operation")
        if self.executed_operation is AudioEditOperation.REFERENCE:
            if self.reference is None:
                raise AudioIterationError("Reference editing requires a reference take")
            self.reference.validate()
            if self.reference.project_id != self.project_id:
                raise AudioIterationError("Reference take belongs to another project")
            if self.reference.take_id == self.source.take_id:
                raise AudioIterationError("Reference take must differ from the source")
        elif self.reference is not None:
            raise AudioIterationError("Only reference editing may bind a reference take")


@dataclass(frozen=True, slots=True)
class EditedAudioResult:
    """Checksummed runner output for one focused edit before durable import."""

    backend_id: str
    backend_revision: str
    request_checksum: str
    take_id: str
    relative_path: str
    media_type: str
    size_bytes: int
    sha256: str
    duration_seconds: float
    sample_rate_hz: int
    channels: int
    source_sha256_after: str
    validation: JsonObject

    def validate(self) -> None:
        validate_identifier(self.backend_id)
        validate_identifier(self.take_id)
        if not self.backend_revision.strip():
            raise AudioIterationError("Edited result backend revision is required")
        if not _SHA256.fullmatch(self.request_checksum):
            raise AudioIterationError("Edited result request checksum is invalid")
        path = self.relative_path.replace("\\", "/")
        if not path or path.startswith("/") or ".." in path.split("/"):
            raise AudioIterationError("Edited result path must remain relative")
        if not self.media_type.startswith("audio/"):
            raise AudioIterationError("Edited result must be audio")
        if self.size_bytes <= 0 or not _SHA256.fullmatch(self.sha256):
            raise AudioIterationError("Edited result integrity metadata is invalid")
        if self.duration_seconds <= 0 or self.sample_rate_hz <= 0 or self.channels <= 0:
            raise AudioIterationError("Edited result audio metadata is invalid")
        if not _SHA256.fullmatch(self.source_sha256_after):
            raise AudioIterationError("Post-edit source checksum is invalid")
        if self.validation.get("passed") is not True:
            raise AudioIterationError("Edited result failed audio validation")


def plan_audio_edit(
    requested_operation: AudioEditOperation,
    *,
    supported_operations: frozenset[str],
) -> AudioEditPlan:
    """Choose the smallest supported repair and disclose full-generation fallback."""

    supported = tuple(
        operation for operation in AudioEditOperation if operation.value in supported_operations
    )
    executed: AudioEditOperation | None
    explanation: str
    if requested_operation is AudioEditOperation.REGENERATE_SECTION:
        if AudioEditOperation.REPAINT in supported:
            executed = AudioEditOperation.REPAINT
            explanation = "Repaint is the smallest supported repair for the selected section."
        elif AudioEditOperation.REGENERATE_SECTION in supported:
            executed = AudioEditOperation.REGENERATE_SECTION
            explanation = "The backend supports direct section regeneration."
        else:
            executed = None
            explanation = (
                "This backend cannot edit the selected section locally. A separately reviewed "
                "whole-song generation is required."
            )
    elif requested_operation in supported:
        executed = requested_operation
        explanation = f"The backend supports local {requested_operation.value.replace('_', ' ')}."
    else:
        executed = None
        explanation = (
            f"This backend cannot {requested_operation.value.replace('_', ' ')} locally. A "
            "separately reviewed whole-song generation is required."
        )
    return AudioEditPlan(
        requested_operation=requested_operation,
        executed_operation=executed,
        execution_mode=(
            EditExecutionMode.LOCAL_EDIT
            if executed is not None
            else EditExecutionMode.FULL_GENERATION_REQUIRED
        ),
        supported_operations=supported,
        explanation=explanation,
    )


def edit_request_to_json(request: AudioEditRequest) -> JsonObject:
    """Serialize a validated iteration request without machine-local paths."""

    request.validate()
    return {
        "schema_version": request.schema_version,
        "request_id": request.request_id,
        "project_id": str(request.project_id),
        "source": _snapshot_to_json(request.source),
        "requested_operation": request.requested_operation.value,
        "executed_operation": request.executed_operation.value,
        "selection": {
            "start_seconds": request.selection.start_seconds,
            "end_seconds": request.selection.end_seconds,
            "section_id": request.selection.section_id,
        },
        "instruction": request.instruction,
        "backend_id": request.backend_id,
        "backend_revision": request.backend_revision,
        "seed": request.seed,
        "reference": _snapshot_to_json(request.reference) if request.reference else None,
    }


def edit_request_from_json(payload: JsonObject) -> AudioEditRequest:
    """Decode and validate one untrusted durable iteration payload."""

    selection = _object(payload, "selection")
    reference_payload = payload.get("reference")
    request = AudioEditRequest(
        schema_version=_integer(payload, "schema_version"),
        request_id=_string(payload, "request_id"),
        project_id=ProjectId(_string(payload, "project_id")),
        source=_snapshot_from_json(_object(payload, "source")),
        requested_operation=AudioEditOperation(_string(payload, "requested_operation")),
        executed_operation=AudioEditOperation(_string(payload, "executed_operation")),
        selection=AudioSelection(
            start_seconds=_number(selection, "start_seconds"),
            end_seconds=_number(selection, "end_seconds"),
            section_id=_optional_string(selection, "section_id"),
        ),
        instruction=_string(payload, "instruction"),
        backend_id=_string(payload, "backend_id"),
        backend_revision=_string(payload, "backend_revision"),
        seed=_integer(payload, "seed"),
        reference=(
            _snapshot_from_json(reference_payload) if isinstance(reference_payload, dict) else None
        ),
    )
    request.validate()
    return request


def audio_edit_request_checksum(request: AudioEditRequest) -> str:
    """Hash every immutable edit, source, capability, selection, and seed field."""

    return hashlib.sha256(canonical_json(edit_request_to_json(request)).encode("utf-8")).hexdigest()


def audio_edit_approval_action(request_checksum: str) -> str:
    """Bind approval to one exact non-destructive iteration request."""

    if not _SHA256.fullmatch(request_checksum):
        raise AudioIterationError("Iteration request checksum must be SHA-256")
    return f"music.iterate:{request_checksum}"


def edit_result_to_json(result: EditedAudioResult) -> JsonObject:
    """Serialize one validated focused-edit result."""

    result.validate()
    return {
        "backend_id": result.backend_id,
        "backend_revision": result.backend_revision,
        "request_checksum": result.request_checksum,
        "take_id": result.take_id,
        "relative_path": result.relative_path,
        "media_type": result.media_type,
        "size_bytes": result.size_bytes,
        "sha256": result.sha256,
        "duration_seconds": result.duration_seconds,
        "sample_rate_hz": result.sample_rate_hz,
        "channels": result.channels,
        "source_sha256_after": result.source_sha256_after,
        "validation": result.validation,
    }


def edit_result_from_json(payload: JsonObject) -> EditedAudioResult:
    """Decode and validate one untrusted focused-edit runner result."""

    result = EditedAudioResult(
        backend_id=_string(payload, "backend_id"),
        backend_revision=_string(payload, "backend_revision"),
        request_checksum=_string(payload, "request_checksum"),
        take_id=_string(payload, "take_id"),
        relative_path=_string(payload, "relative_path"),
        media_type=_string(payload, "media_type"),
        size_bytes=_integer(payload, "size_bytes"),
        sha256=_string(payload, "sha256"),
        duration_seconds=_number(payload, "duration_seconds"),
        sample_rate_hz=_integer(payload, "sample_rate_hz"),
        channels=_integer(payload, "channels"),
        source_sha256_after=_string(payload, "source_sha256_after"),
        validation=_object(payload, "validation"),
    )
    result.validate()
    return result


def _snapshot_to_json(snapshot: SourceTakeSnapshot) -> JsonObject:
    return {
        "take_id": str(snapshot.take_id),
        "root_take_id": str(snapshot.root_take_id),
        "project_id": str(snapshot.project_id),
        "plan_revision_id": str(snapshot.plan_revision_id),
        "audio_artifact_id": str(snapshot.audio_artifact_id),
        "audio_sha256": snapshot.audio_sha256,
        "duration_seconds": snapshot.duration_seconds,
        "source_revision_ids": [str(item) for item in snapshot.source_revision_ids],
        "lineage_depth": snapshot.lineage_depth,
    }


def _snapshot_from_json(payload: JsonObject) -> SourceTakeSnapshot:
    raw_revisions = payload.get("source_revision_ids")
    if not isinstance(raw_revisions, list) or not all(
        isinstance(item, str) for item in raw_revisions
    ):
        raise AudioIterationError("Source revision IDs must be strings")
    revisions = tuple(RevisionId(item) for item in raw_revisions if isinstance(item, str))
    return SourceTakeSnapshot(
        take_id=TakeId(_string(payload, "take_id")),
        root_take_id=TakeId(_string(payload, "root_take_id")),
        project_id=ProjectId(_string(payload, "project_id")),
        plan_revision_id=RevisionId(_string(payload, "plan_revision_id")),
        audio_artifact_id=ArtifactId(_string(payload, "audio_artifact_id")),
        audio_sha256=_string(payload, "audio_sha256"),
        duration_seconds=_number(payload, "duration_seconds"),
        source_revision_ids=revisions,
        lineage_depth=_integer(payload, "lineage_depth"),
    )


def _object(payload: JsonObject, name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise AudioIterationError(f"{name} must be an object")
    return value


def _string(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise AudioIterationError(f"{name} must be a non-empty string")
    return value


def _optional_string(payload: JsonObject, name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AudioIterationError(f"{name} must be a non-empty string or null")
    return value


def _number(payload: JsonObject, name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise AudioIterationError(f"{name} must be numeric")
    return float(value)


def _integer(payload: JsonObject, name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise AudioIterationError(f"{name} must be an integer")
    return value
