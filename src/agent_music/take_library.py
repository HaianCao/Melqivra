"""Shared decoding of immutable root and derived take results."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from agent_music.audio_iteration import SourceTakeSnapshot
from agent_music.domain import ArtifactId, JsonObject, ProjectId, RevisionId, TakeId
from agent_music.models import GpuJob, JobState


@dataclass(frozen=True, slots=True)
class TakeArtifactView:
    """Public artifact metadata with no storage locator."""

    id: ArtifactId
    media_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class TakeLibraryEntry:
    """One immutable take with normalized lineage and provenance."""

    id: TakeId
    project_id: ProjectId
    source_job_id: str
    batch_id: str
    plan_revision_id: RevisionId
    seed: int | None
    parent_take_id: TakeId | None
    root_take_id: TakeId
    lineage_depth: int
    requested_operation: str
    executed_operation: str
    audio_artifact: TakeArtifactView
    manifest_artifact: TakeArtifactView
    manifest: JsonObject

    def source_snapshot(self) -> SourceTakeSnapshot:
        """Capture the exact immutable fields needed by a child edit request."""

        audio = _required_mapping(self.manifest, "audio")
        revisions = _required_string_list(self.manifest, "source_revision_ids")
        return SourceTakeSnapshot(
            take_id=self.id,
            root_take_id=self.root_take_id,
            project_id=self.project_id,
            plan_revision_id=self.plan_revision_id,
            audio_artifact_id=self.audio_artifact.id,
            audio_sha256=self.audio_artifact.sha256,
            duration_seconds=_required_number(audio, "duration_seconds"),
            source_revision_ids=tuple(RevisionId(item) for item in revisions),
            lineage_depth=self.lineage_depth,
        )


def takes_from_job(job: GpuJob, *, project_id: ProjectId) -> tuple[TakeLibraryEntry, ...]:
    """Decode one succeeded generation/iteration result or return no takes."""

    if job.state is not JobState.SUCCEEDED:
        return ()
    if job.kind in {
        "music.generate",
        "music.experiment.publish",
        "music.experiment.full_song_publish",
    }:
        request = _required_mapping(job.payload, "generation_request")
        result_name = "generation"
    elif job.kind == "music.iterate":
        request = _required_mapping(job.payload, "iteration_request")
        result_name = "iteration"
    else:
        return ()
    if _required_text(request, "project_id") != str(project_id):
        return ()
    result = _required_mapping(job.result, result_name)
    batch_id = _required_text(result, "batch_id")
    raw_takes = result.get("takes")
    if not isinstance(raw_takes, list):
        raise TypeError("Take result must be a list")
    return tuple(
        _take_from_result(raw, project_id=project_id, job_id=job.id, batch_id=batch_id)
        for raw in raw_takes
    )


def find_take(
    jobs: tuple[GpuJob, ...] | list[GpuJob],
    *,
    project_id: ProjectId,
    take_id: TakeId,
) -> TakeLibraryEntry:
    """Find one take without disclosing any other project or tenant."""

    for job in jobs:
        for take in takes_from_job(job, project_id=project_id):
            if take.id == take_id:
                return take
    raise KeyError(take_id)


def _take_from_result(
    raw_take: object,
    *,
    project_id: ProjectId,
    job_id: str,
    batch_id: str,
) -> TakeLibraryEntry:
    if not isinstance(raw_take, dict):
        raise TypeError("Take result must be an object")
    payload = cast(dict[str, Any], raw_take)
    take = _required_mapping(payload, "take")
    audio = _artifact_view(_required_mapping(payload, "audio_artifact"))
    manifest_artifact = _artifact_view(_required_mapping(payload, "manifest_artifact"))
    manifest = cast(JsonObject, _required_mapping(payload, "manifest"))
    if _required_text(manifest, "project_id") != str(project_id):
        raise ValueError("Take manifest project binding is invalid")
    take_id = TakeId(_required_text(take, "id"))
    parent_raw = take.get("parent_take_id")
    parent = TakeId(parent_raw) if isinstance(parent_raw, str) and parent_raw else None
    lineage = manifest.get("lineage")
    if isinstance(lineage, dict):
        root_take_id = TakeId(_required_text(lineage, "root_take_id"))
        lineage_depth = _required_integer(lineage, "lineage_depth")
        requested_operation = _required_text(lineage, "requested_operation")
        executed_operation = _required_text(lineage, "executed_operation")
    else:
        settings = _required_mapping(manifest, "settings")
        operation = _required_text(settings, "operation")
        root_take_id = take_id
        lineage_depth = 0
        requested_operation = operation
        executed_operation = operation
    if lineage_depth == 0 and (parent is not None or root_take_id != take_id):
        raise ValueError("Root take lineage is inconsistent")
    if lineage_depth > 0 and parent is None:
        raise ValueError("Derived take lineage is missing its parent")
    return TakeLibraryEntry(
        id=take_id,
        project_id=project_id,
        source_job_id=job_id,
        batch_id=batch_id,
        plan_revision_id=RevisionId(_required_text(take, "plan_revision_id")),
        seed=_optional_integer(take, "seed"),
        parent_take_id=parent,
        root_take_id=root_take_id,
        lineage_depth=lineage_depth,
        requested_operation=requested_operation,
        executed_operation=executed_operation,
        audio_artifact=audio,
        manifest_artifact=manifest_artifact,
        manifest=manifest,
    )


def _artifact_view(payload: dict[str, Any]) -> TakeArtifactView:
    size_bytes = _required_integer(payload, "size_bytes")
    if size_bytes < 1:
        raise TypeError("Artifact size is invalid")
    return TakeArtifactView(
        id=ArtifactId(_required_text(payload, "id")),
        media_type=_required_text(payload, "media_type"),
        size_bytes=size_bytes,
        sha256=_required_text(payload, "sha256"),
    )


def _required_mapping(
    payload: dict[str, Any] | JsonObject | None,
    name: str,
) -> dict[str, Any]:
    if payload is None:
        raise KeyError(name)
    value = payload.get(name)
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be an object")
    return cast(dict[str, Any], value)


def _required_text(payload: dict[str, Any] | JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value:
        raise TypeError(f"{name} must be a non-empty string")
    return value


def _required_number(payload: dict[str, Any], name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{name} must be numeric")
    return float(value)


def _required_integer(payload: dict[str, Any], name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    return value


def _optional_integer(payload: dict[str, Any], name: str) -> int | None:
    value = payload.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer or null")
    return cast(int, value)


def _required_string_list(payload: JsonObject, name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"{name} must be a string list")
    return tuple(item for item in value if isinstance(item, str))
