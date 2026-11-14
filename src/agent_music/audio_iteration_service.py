"""Application service for exact approval-bound non-destructive audio iteration."""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_music.agent_harness import ToolPolicyError
from agent_music.approval_repository import (
    ApprovalPolicyError,
    ApprovalRepository,
    ApprovalRequest,
    RiskClass,
)
from agent_music.artifact_service import ArtifactReader
from agent_music.audio_iteration import (
    AudioEditOperation,
    AudioEditPlan,
    AudioEditRequest,
    AudioSelection,
    SourceTakeSnapshot,
    audio_edit_approval_action,
    audio_edit_request_checksum,
    edit_request_to_json,
    plan_audio_edit,
)
from agent_music.domain import JsonObject, UserId
from agent_music.generation import MusicBackendDescriptor
from agent_music.models import GpuJob
from agent_music.project_repository import canonical_json


class IterationJobSubmitter(Protocol):
    """Narrow durable-job boundary used by the iteration service."""

    def enqueue(
        self,
        *,
        user_id: str,
        kind: str,
        payload: dict[str, object],
        idempotency_key: str | None = None,
        max_active_jobs: int | None = None,
    ) -> GpuJob: ...


@dataclass(frozen=True, slots=True)
class AudioIterationCandidate:
    """One capability decision and optional exact locally executable request."""

    plan: AudioEditPlan
    request: AudioEditRequest | None
    request_checksum: str | None
    backend: MusicBackendDescriptor


def build_audio_iteration_candidate(
    *,
    source: SourceTakeSnapshot,
    requested_operation: AudioEditOperation,
    selection: AudioSelection,
    instruction: str,
    descriptor: MusicBackendDescriptor,
    seed: int,
    reference: SourceTakeSnapshot | None = None,
) -> AudioIterationCandidate:
    """Negotiate capability and compile a deterministic exact local edit request."""

    descriptor.validate()
    source.validate()
    plan = plan_audio_edit(
        requested_operation,
        supported_operations=descriptor.operations,
    )
    if plan.executed_operation is None:
        return AudioIterationCandidate(plan, None, None, descriptor)
    identity: JsonObject = {
        "source_take_id": str(source.take_id),
        "source_sha256": source.audio_sha256,
        "requested_operation": requested_operation.value,
        "executed_operation": plan.executed_operation.value,
        "selection": {
            "start_seconds": selection.start_seconds,
            "end_seconds": selection.end_seconds,
            "section_id": selection.section_id,
        },
        "instruction": instruction,
        "backend_id": descriptor.backend_id,
        "backend_revision": descriptor.source_revision,
        "seed": seed,
        "reference_take_id": str(reference.take_id) if reference is not None else None,
        "reference_sha256": reference.audio_sha256 if reference is not None else None,
    }
    request_id = "edit_" + hashlib.sha256(canonical_json(identity).encode("utf-8")).hexdigest()[:32]
    request = AudioEditRequest(
        schema_version=1,
        request_id=request_id,
        project_id=source.project_id,
        source=source,
        requested_operation=requested_operation,
        executed_operation=plan.executed_operation,
        selection=selection,
        instruction=instruction,
        backend_id=descriptor.backend_id,
        backend_revision=descriptor.source_revision,
        seed=seed,
        reference=reference,
    )
    request.validate()
    return AudioIterationCandidate(
        plan=plan,
        request=request,
        request_checksum=audio_edit_request_checksum(request),
        backend=descriptor,
    )


class AudioIterationSubmissionService:
    """Stage immutable inputs and require exact approval before durable execution."""

    def __init__(
        self,
        approvals: ApprovalRepository,
        jobs: IterationJobSubmitter,
        artifacts: ArtifactReader,
        transfer_root: Path,
    ) -> None:
        self._approvals = approvals
        self._jobs = jobs
        self._artifacts = artifacts
        self._transfer_root = transfer_root.resolve()

    def propose_approval(
        self,
        *,
        user_id: UserId,
        candidate: AudioIterationCandidate,
        approval_id: str | None = None,
    ) -> ApprovalRequest:
        """Create one GPU-risk approval bound to the entire exact edit request."""

        request, checksum = self._validate_candidate(candidate)
        return self._approvals.propose(
            ApprovalRequest(
                approval_id or f"approval_{uuid.uuid4().hex}",
                audio_edit_approval_action(checksum),
                RiskClass.GPU,
                request.project_id,
                user_id,
            )
        )

    def submit(
        self,
        *,
        user_id: UserId,
        candidate: AudioIterationCandidate,
        approval_id: str,
        idempotency_key: str,
        max_active_jobs: int | None = None,
    ) -> GpuJob:
        """Stage exact source bytes and enqueue one approved focused edit."""

        request, checksum = self._validate_candidate(candidate)
        try:
            self._approvals.require_approved(
                approval_id=approval_id,
                user_id=user_id,
                project_id=request.project_id,
                action=audio_edit_approval_action(checksum),
                risk=RiskClass.GPU,
            )
        except ApprovalPolicyError as error:
            raise ToolPolicyError(str(error)) from error
        source_input = self._stage_snapshot(
            user_id=user_id, snapshot=request.source, checksum=checksum
        )
        reference_input = (
            self._stage_snapshot(user_id=user_id, snapshot=request.reference, checksum=checksum)
            if request.reference is not None
            else None
        )
        payload: dict[str, object] = {
            "approval_id": approval_id,
            "iteration_request_checksum": checksum,
            "iteration_request": edit_request_to_json(request),
            "source_input": source_input,
        }
        if reference_input is not None:
            payload["reference_input"] = reference_input
        return self._jobs.enqueue(
            user_id=str(user_id),
            kind="music.iterate",
            payload=payload,
            idempotency_key=idempotency_key,
            max_active_jobs=max_active_jobs,
        )

    @staticmethod
    def _validate_candidate(
        candidate: AudioIterationCandidate,
    ) -> tuple[AudioEditRequest, str]:
        request = candidate.request
        checksum = candidate.request_checksum
        if request is None or checksum is None or not candidate.plan.can_execute_locally:
            raise ToolPolicyError(
                "This backend requires a separately approved whole-song generation"
            )
        request.validate()
        exact = audio_edit_request_checksum(request)
        if checksum != exact:
            raise ToolPolicyError("Audio iteration candidate checksum is invalid")
        if (
            request.backend_id != candidate.backend.backend_id
            or request.backend_revision != candidate.backend.source_revision
            or request.executed_operation.value not in candidate.backend.operations
        ):
            raise ToolPolicyError("Audio iteration candidate backend binding is invalid")
        return request, exact

    def _stage_snapshot(
        self,
        *,
        user_id: UserId,
        snapshot: SourceTakeSnapshot,
        checksum: str,
    ) -> dict[str, object]:
        download = self._artifacts.read_for_owner(
            owner_id=user_id,
            artifact_id=snapshot.audio_artifact_id,
        )
        if (
            download.project_id != snapshot.project_id
            or download.sha256 != snapshot.audio_sha256
            or hashlib.sha256(download.content).hexdigest() != snapshot.audio_sha256
            or download.media_type != "audio/wav"
        ):
            raise ToolPolicyError("Source take artifact no longer matches its immutable manifest")
        relative = Path("iteration_inputs") / checksum / f"{snapshot.audio_artifact_id}.wav"
        destination = (self._transfer_root / relative).resolve()
        if not destination.is_relative_to(self._transfer_root):
            raise ToolPolicyError("Iteration input path escaped its configured root")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if hashlib.sha256(destination.read_bytes()).hexdigest() != snapshot.audio_sha256:
                raise ToolPolicyError("Existing staged iteration input is corrupt")
        else:
            temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_bytes(download.content)
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return {
            "relative_path": relative.as_posix(),
            "sha256": snapshot.audio_sha256,
            "size_bytes": len(download.content),
        }
