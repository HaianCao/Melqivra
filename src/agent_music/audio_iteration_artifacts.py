"""Atomic import of non-destructive focused audio edits."""

from __future__ import annotations

import hashlib
import json
import wave
from dataclasses import dataclass
from pathlib import Path

from agent_music.artifact_service import ArtifactPublisher
from agent_music.artifact_store import ArtifactWrite
from agent_music.audio_iteration import (
    AudioEditOperation,
    AudioEditRequest,
    AudioIterationError,
    EditedAudioResult,
    audio_edit_request_checksum,
)
from agent_music.audio_validation import validate_pcm16_wav
from agent_music.domain import (
    Artifact,
    ArtifactId,
    JsonObject,
    Take,
    TakeId,
    UserId,
)
from agent_music.generation import MusicBackendDescriptor


@dataclass(frozen=True, slots=True)
class ImportedIterationTake:
    """One published derived take and its complete lineage manifest."""

    take: Take
    audio_artifact: Artifact
    manifest_artifact: Artifact
    manifest: JsonObject


@dataclass(frozen=True, slots=True)
class ImportedIterationBatch:
    """Atomic publication result for one exact focused repair."""

    batch_id: str
    request_checksum: str
    takes: tuple[ImportedIterationTake, ...]


def import_audio_iteration(
    *,
    request: AudioEditRequest,
    result: EditedAudioResult,
    descriptor: MusicBackendDescriptor,
    owner_id: UserId,
    remote_artifact_root: Path,
    source_input_path: Path,
    artifact_publisher: ArtifactPublisher,
    environment: JsonObject,
) -> ImportedIterationBatch:
    """Verify source immutability, repair boundaries, and publish one derived take."""

    request.validate()
    result.validate()
    request_checksum = audio_edit_request_checksum(request)
    if result.request_checksum != request_checksum:
        raise AudioIterationError("Iteration result changed the exact approved request")
    if (
        result.backend_id != descriptor.backend_id
        or result.backend_revision != descriptor.source_revision
        or request.backend_id != descriptor.backend_id
        or request.backend_revision != descriptor.source_revision
    ):
        raise AudioIterationError("Iteration result changed the exact backend pin")
    if request.executed_operation.value not in descriptor.operations:
        raise AudioIterationError("Backend does not support the executed local edit")

    source = source_input_path.resolve()
    source_content = source.read_bytes()
    source_digest = hashlib.sha256(source_content).hexdigest()
    if source_digest != request.source.audio_sha256 or result.source_sha256_after != source_digest:
        raise AudioIterationError("Immutable source audio changed during iteration")

    root = remote_artifact_root.resolve()
    output = (root / result.relative_path).resolve()
    if not output.is_relative_to(root) or output == root:
        raise AudioIterationError("Edited artifact escaped the transfer root")
    output_content = output.read_bytes()
    output_digest = hashlib.sha256(output_content).hexdigest()
    if len(output_content) != result.size_bytes or output_digest != result.sha256:
        raise AudioIterationError("Edited artifact failed integrity verification")

    expected_duration = (
        request.selection.end_seconds
        if request.executed_operation is AudioEditOperation.EXTEND
        else request.source.duration_seconds
    )
    validation = validate_pcm16_wav(output, expected_duration_seconds=expected_duration)
    if validation["passed"] is not True:
        raise AudioIterationError("Edited artifact failed audio validation")
    if (
        validation["sample_rate_hz"] != result.sample_rate_hz
        or validation["channels"] != result.channels
    ):
        raise AudioIterationError("Edited artifact audio metadata changed")
    _verify_unchanged_audio_regions(source, output, request=request)

    stable = hashlib.sha256(f"{request.request_id}\0{request_checksum}".encode()).hexdigest()[:24]
    take_id = TakeId(f"take_{stable}")
    audio_id = ArtifactId(f"art_{stable}_wav")
    manifest_id = ArtifactId(f"art_{stable}_manifest")
    manifest: JsonObject = {
        "project_id": str(request.project_id),
        "request_id": request.request_id,
        "contract_checksum": request_checksum,
        "take_id": str(take_id),
        "artifact_id": str(audio_id),
        "artifact_sha256": output_digest,
        "source_revision_ids": [str(item) for item in request.source.source_revision_ids],
        "backend": descriptor.backend_id,
        "backend_revision": descriptor.source_revision,
        "model_ids": list(descriptor.model_ids),
        "settings": {
            "operation": request.executed_operation.value,
            "requested_operation": request.requested_operation.value,
            "duration_seconds": expected_duration,
            "selection": {
                "start_seconds": request.selection.start_seconds,
                "end_seconds": request.selection.end_seconds,
                "section_id": request.selection.section_id,
            },
        },
        "seed": request.seed,
        "audio": validation,
        "environment": environment,
        "license_provenance": list(descriptor.license_ids),
        "lineage": {
            "parent_take_id": str(request.source.take_id),
            "root_take_id": str(request.source.root_take_id),
            "lineage_depth": request.source.lineage_depth + 1,
            "source_artifact_id": str(request.source.audio_artifact_id),
            "source_artifact_sha256": request.source.audio_sha256,
            "requested_operation": request.requested_operation.value,
            "executed_operation": request.executed_operation.value,
            "selection": {
                "start_seconds": request.selection.start_seconds,
                "end_seconds": request.selection.end_seconds,
                "section_id": request.selection.section_id,
            },
            "reference_take_id": (
                str(request.reference.take_id) if request.reference is not None else None
            ),
        },
    }
    manifest_content = (
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
    ).encode("utf-8")
    batch_id = f"batch_{stable}"
    artifacts = artifact_publisher.publish_batch(
        owner_id=owner_id,
        project_id=request.project_id,
        batch_id=batch_id,
        writes=(
            ArtifactWrite(
                audio_id,
                descriptor.output_media_type,
                output_content,
                request.source.source_revision_ids,
            ),
            ArtifactWrite(
                manifest_id,
                "application/json",
                manifest_content,
                request.source.source_revision_ids,
            ),
        ),
    )
    by_id = {artifact.id: artifact for artifact in artifacts}
    return ImportedIterationBatch(
        batch_id=batch_id,
        request_checksum=request_checksum,
        takes=(
            ImportedIterationTake(
                take=Take(
                    id=take_id,
                    project_id=request.project_id,
                    plan_revision_id=request.source.plan_revision_id,
                    artifact_ids=(audio_id, manifest_id),
                    seed=request.seed,
                    parent_take_id=request.source.take_id,
                ),
                audio_artifact=by_id[audio_id],
                manifest_artifact=by_id[manifest_id],
                manifest=manifest,
            ),
        ),
    )


def _verify_unchanged_audio_regions(
    source_path: Path,
    output_path: Path,
    *,
    request: AudioEditRequest,
) -> None:
    with wave.open(str(source_path), "rb") as source_wav:
        source_params = source_wav.getparams()
        source_frames = source_wav.readframes(source_wav.getnframes())
    with wave.open(str(output_path), "rb") as output_wav:
        output_params = output_wav.getparams()
        output_frames = output_wav.readframes(output_wav.getnframes())
    if (
        source_params.nchannels != output_params.nchannels
        or source_params.sampwidth != output_params.sampwidth
        or source_params.framerate != output_params.framerate
        or source_params.comptype != output_params.comptype
    ):
        raise AudioIterationError("Focused edit changed the source audio format")
    bytes_per_frame = source_params.nchannels * source_params.sampwidth
    start = round(request.selection.start_seconds * source_params.framerate) * bytes_per_frame
    end = round(request.selection.end_seconds * source_params.framerate) * bytes_per_frame
    if request.executed_operation is AudioEditOperation.EXTEND:
        if output_frames[: len(source_frames)] != source_frames:
            raise AudioIterationError("Extension changed existing source samples")
        if len(output_frames) <= len(source_frames):
            raise AudioIterationError("Extension did not append audio")
        return
    if len(output_frames) != len(source_frames):
        raise AudioIterationError("Focused edit changed the source duration")
    if output_frames[:start] != source_frames[:start] or output_frames[end:] != source_frames[end:]:
        raise AudioIterationError("Focused edit changed samples outside the selection")
    if output_frames[start:end] == source_frames[start:end]:
        raise AudioIterationError("Focused edit did not change the selected samples")
