"""Post-run validation and durable publication before job success."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from agent_music.artifact_service import ArtifactPublisher, ArtifactReader
from agent_music.artifact_store import AtomicArtifactStore
from agent_music.audio_iteration import edit_request_from_json, edit_result_from_json
from agent_music.audio_iteration_artifacts import import_audio_iteration
from agent_music.backends.fake_studio import FAKE_STUDIO_DESCRIPTOR
from agent_music.backends.heartmula import HEARTMULA_DESCRIPTOR
from agent_music.config import HarnessSettings
from agent_music.domain import JsonObject, RevisionId, UserId, to_json_object
from agent_music.generation import (
    MusicBackendDescriptor,
    request_from_json,
    result_from_json,
)
from agent_music.generation_artifacts import import_generation_batch
from agent_music.models import GpuJob


class JobResultProcessor(Protocol):
    """Transform a runner result before its fenced durable completion."""

    def process(self, job: GpuJob, result: dict[str, Any]) -> dict[str, Any]: ...

    def artifact_reader(self) -> ArtifactReader | None: ...

    def close(self) -> None: ...


class PassthroughResultProcessor:
    """Preserve existing behavior for jobs without post-run publication."""

    def process(self, job: GpuJob, result: dict[str, Any]) -> dict[str, Any]:
        _ = job
        return result

    def artifact_reader(self) -> ArtifactReader | None:
        return None

    def close(self) -> None:
        """Release no resources."""


class GenerationResultProcessor:
    """Import successful music output before reporting durable job success."""

    def __init__(
        self,
        *,
        artifact_publisher: ArtifactPublisher,
        transfer_root: Path,
        descriptors: tuple[MusicBackendDescriptor, ...],
    ) -> None:
        self._artifact_publisher = artifact_publisher
        self._transfer_root = transfer_root.resolve()
        self._descriptors = {descriptor.backend_id: descriptor for descriptor in descriptors}
        if len(self._descriptors) != len(descriptors):
            raise ValueError("Generation backend descriptors must be unique")
        for descriptor in descriptors:
            descriptor.validate()

    def process(self, job: GpuJob, result: dict[str, Any]) -> dict[str, Any]:
        if job.kind == "music.iterate":
            return self._process_iteration(job, result)
        if job.kind != "music.generate":
            return result
        request_payload = _object(job.payload, "generation_request")
        request = request_from_json(request_payload)
        plan_revision_id = RevisionId(_string(job.payload, "plan_revision_id"))
        descriptor = self._descriptors.get(request.backend_id)
        if descriptor is None or descriptor.source_revision != request.backend_revision:
            raise ValueError("Approved generation backend descriptor is unavailable")
        batch = result_from_json(_object(result, "result"))
        transfer_id = _string(result, "_transfer_id")
        transfer_root = (self._transfer_root / transfer_id).resolve()
        if transfer_root.parent != self._transfer_root:
            raise ValueError("Runner transfer path escaped its configured root")
        environment = _json_object(result.get("_environment"), "_environment")
        imported = import_generation_batch(
            request=request,
            result=batch,
            descriptor=descriptor,
            owner_id=UserId(job.user_id),
            plan_revision_id=plan_revision_id,
            remote_artifact_root=transfer_root,
            artifact_publisher=self._artifact_publisher,
            environment=environment,
        )
        return {
            "status": "succeeded",
            "job_id": job.id,
            "kind": job.kind,
            "generation": to_json_object(imported),
            "metrics": batch.metrics,
            "runner_lifecycle": _json_object(
                result.get("_lifecycle_metrics", {}),
                "_lifecycle_metrics",
            ),
        }

    def _process_iteration(self, job: GpuJob, result: dict[str, Any]) -> dict[str, Any]:
        request = edit_request_from_json(_object(job.payload, "iteration_request"))
        descriptor = self._descriptors.get(request.backend_id)
        if descriptor is None or descriptor.source_revision != request.backend_revision:
            raise ValueError("Approved iteration backend descriptor is unavailable")
        edited = edit_result_from_json(_object(result, "result"))
        transfer_id = _string(result, "_transfer_id")
        transfer_root = (self._transfer_root / transfer_id).resolve()
        if transfer_root.parent != self._transfer_root:
            raise ValueError("Runner transfer path escaped its configured root")
        source_input = _object(job.payload, "source_input")
        source_relative = _string(source_input, "relative_path")
        source_path = (self._transfer_root / source_relative).resolve()
        if (
            not source_path.is_relative_to(self._transfer_root)
            or source_path == self._transfer_root
        ):
            raise ValueError("Iteration source path escaped its configured root")
        imported = import_audio_iteration(
            request=request,
            result=edited,
            descriptor=descriptor,
            owner_id=UserId(job.user_id),
            remote_artifact_root=transfer_root,
            source_input_path=source_path,
            artifact_publisher=self._artifact_publisher,
            environment=_json_object(result.get("_environment"), "_environment"),
        )
        return {
            "status": "succeeded",
            "job_id": job.id,
            "kind": job.kind,
            "iteration": to_json_object(imported),
            "runner_lifecycle": _json_object(
                result.get("_lifecycle_metrics", {}),
                "_lifecycle_metrics",
            ),
        }

    def artifact_reader(self) -> ArtifactReader | None:
        reader = getattr(self._artifact_publisher, "read_for_owner", None)
        if callable(reader):
            return cast(ArtifactReader, self._artifact_publisher)
        return None

    def close(self) -> None:
        """Release resources owned by a production artifact publisher."""

        close = getattr(self._artifact_publisher, "close", None)
        if callable(close):
            close()


def build_default_result_processor(settings: HarnessSettings) -> JobResultProcessor:
    """Build the installed generation completion policy without loading model assets."""

    if settings.artifact_storage == "s3":
        from agent_music.artifact_factory import build_artifact_service

        publisher: ArtifactPublisher = build_artifact_service(settings)
    else:
        publisher = AtomicArtifactStore(settings.artifact_root)
    descriptors: tuple[MusicBackendDescriptor, ...] = (HEARTMULA_DESCRIPTOR,)
    if settings.runner == "fake":
        descriptors += (FAKE_STUDIO_DESCRIPTOR,)
    return GenerationResultProcessor(
        artifact_publisher=publisher,
        transfer_root=settings.transfer_root,
        descriptors=descriptors,
    )


def _object(payload: Mapping[str, object], name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return cast(JsonObject, value)


def _string(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _json_object(value: object, name: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return cast(JsonObject, value)
