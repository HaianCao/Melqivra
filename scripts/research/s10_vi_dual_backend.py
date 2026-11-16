"""Run and publish the approved five-song Vietnamese dual-backend experiment."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from agent_music.artifact_store import ArtifactWrite, AtomicArtifactStore
from agent_music.audio_validation import validate_pcm16_wav
from agent_music.backends.heartmula import (
    HEARTCODEC_MODEL_ID,
    HEARTMULA_BASE_MODEL_ID,
    HEARTMULA_MODEL_ID,
    HEARTMULA_SOURCE_REVISION,
)
from agent_music.config import HarnessSettings
from agent_music.domain import (
    ArtifactId,
    DocumentType,
    GenerationManifest,
    JsonObject,
    ProjectId,
    RevisionId,
    Take,
    TakeId,
    UserId,
    to_json_object,
)
from agent_music.job_store import SqliteJobStore
from agent_music.models import GpuJob, JobState, RunnerState
from agent_music.project_repository import SqliteProjectRepository, content_checksum
from agent_music.result_processing import PassthroughResultProcessor
from agent_music.runners.base import EventCallback, GpuRunner
from agent_music.runners.modal_cli import ModalCliClient, validate_modal_cli_version
from agent_music.s05_ace_probe import (
    ACE_FLOAT32_REVISION,
    MODAL_PRICING_SOURCE,
)
from agent_music.s10_vi_experiment import (
    ACE_EXPERIMENT_BACKEND_ID,
    ACE_MODAL_APP,
    ACE_VOLUME,
    APPROVED_AGGREGATE_CEILING_USD,
    EXPERIMENT_ID,
    HEARTMULA_EXPERIMENT_BACKEND_ID,
    HEARTMULA_MODAL_APP,
    HEARTMULA_VOLUME,
    ExperimentalSongContract,
    estimated_aggregate_max_usd,
    experiment_request_checksum,
    validate_experiment_authorization,
    validate_song_contracts,
)
from agent_music.scheduler import GpuHarness

OWNER_ID = UserId("usr_local")
PROJECT_IDS = (
    ProjectId("prj_3ada9faee19f4cb58218fc5b148a5fe6"),
    ProjectId("prj_6abcfde8af8b44c7b06e31263cecfce3"),
    ProjectId("prj_0822ee6af725463d933b72f995a90d16"),
    ProjectId("prj_054a12ab4a1d46e1a8a5ccbaf64a13c1"),
    ProjectId("prj_90e49b9e812a4b97a9eea794ef717c42"),
)
EXPERIMENT_JOB_KIND = "music.experiment.batch"
PUBLICATION_JOB_KIND = "music.experiment.publish"
ACE_MODEL_ID = "ACE-Step/Ace-Step1.5@19671f406d603126926c1b7e2adc169acbcade22"
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class BackendExecution:
    backend_id: str
    revision: str
    app_name: str
    runner_file: Path
    volume_name: str
    command_timeout_seconds: float


class ExperimentalModalBatchRunner(GpuRunner):
    """Route two exact durable jobs to two pinned Modal applications."""

    def __init__(
        self,
        *,
        executable: str,
        transfer_root: Path,
        executions: Sequence[BackendExecution],
        expected_artifact_count: int = 5,
    ) -> None:
        self._executable = executable
        self._transfer_root = transfer_root.resolve()
        self._executions = {item.backend_id: item for item in executions}
        self._expected_artifact_count = expected_artifact_count
        self._state = RunnerState.ABSENT
        self._version_checked = False
        self._active_client: ModalCliClient | None = None
        self._active_job_id: str | None = None
        self._used_clients: dict[str, ModalCliClient] = {}

    @property
    def state(self) -> RunnerState:
        return self._state

    @property
    def session_name(self) -> str | None:
        if self._active_job_id is None:
            return None
        return self._active_job_id

    async def ensure_ready(self) -> None:
        if self._state is RunnerState.BUSY:
            return
        self._state = RunnerState.PROVISIONING
        first = next(iter(self._executions.values()))
        client = self._client(first)
        if not self._version_checked:
            result = await client.run(client.version_argv())
            validate_modal_cli_version(result.stdout, "1.6.3")
            self._version_checked = True
        self._state = RunnerState.READY

    async def run(self, job: GpuJob, on_event: EventCallback) -> dict[str, Any]:
        if self._state is not RunnerState.READY:
            raise RuntimeError("Experimental Modal runner is not ready")
        backend_id = _string(job.payload, "backend_id")
        execution = self._executions.get(backend_id)
        if execution is None:
            raise ValueError("Durable experiment selected an unknown backend")
        client = self._client(execution)
        self._active_client = client
        self._active_job_id = job.id
        self._state = RunnerState.BUSY
        started = time.monotonic()
        try:
            await on_event({"type": "stage", "stage": "submitting", "progress": 0.05})
            with tempfile.TemporaryDirectory(prefix="melqivra-s10-modal-") as temporary:
                root = Path(temporary)
                request_path = root / "request.json"
                result_path = root / "result.json"
                request_path.write_text(
                    json.dumps(job.payload, ensure_ascii=False, sort_keys=True),
                    encoding="utf-8",
                )
                await client.run(
                    client.run_job_argv(execution.runner_file, request_path, result_path)
                )
                result = _load_modal_result(result_path)
            if result.get("status") != "succeeded":
                raise RuntimeError("Experimental backend returned a failed result")
            if result.get("backend_id") != backend_id:
                raise RuntimeError("Experimental backend identity changed")
            transfer_started = time.monotonic()
            transfer_id = await self._download_artifacts(
                client=client,
                execution=execution,
                job=job,
                result=result,
            )
            await on_event({"type": "stage", "stage": "transfer_complete", "progress": 0.95})
            result["_transfer_id"] = transfer_id
            result["_lifecycle_metrics"] = {
                "provider": "modal",
                "execution_and_queue_seconds": time.monotonic() - started,
                "artifact_transfer_seconds": time.monotonic() - transfer_started,
                "automatic_retry": False,
            }
            return result
        finally:
            self._active_client = None
            self._active_job_id = None
            if self._state is RunnerState.BUSY:
                self._state = RunnerState.READY

    async def cancel(self, job_id: str) -> None:
        if self._active_job_id != job_id or self._active_client is None:
            return
        await self._active_client.cancel_current()

    async def stop(self) -> None:
        self._state = RunnerState.STOPPING
        if self._active_client is not None:
            await self._active_client.cancel_current()
        for client in self._used_clients.values():
            await client.run(client.stop_argv(), check=False)
        self._state = RunnerState.RECLAIMED

    def _client(self, execution: BackendExecution) -> ModalCliClient:
        client = self._used_clients.get(execution.backend_id)
        if client is None:
            client = ModalCliClient(
                executable=self._executable,
                app_name=execution.app_name,
                timeout_seconds=execution.command_timeout_seconds,
            )
            self._used_clients[execution.backend_id] = client
        return client

    async def _download_artifacts(
        self,
        *,
        client: ModalCliClient,
        execution: BackendExecution,
        job: GpuJob,
        result: Mapping[str, object],
    ) -> str:
        raw_artifacts = result.get("artifacts")
        if (
            not isinstance(raw_artifacts, list)
            or len(raw_artifacts) != self._expected_artifact_count
        ):
            raise ValueError("Experimental backend returned an unexpected artifact count")
        paths: list[PurePosixPath] = []
        for raw in raw_artifacts:
            if not isinstance(raw, dict):
                raise ValueError("Experimental artifact metadata is invalid")
            path_text = raw.get("relative_path")
            if not isinstance(path_text, str):
                raise ValueError("Experimental artifact path is invalid")
            path = PurePosixPath(path_text)
            if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
                raise ValueError("Experimental artifact escaped the volume root")
            paths.append(path)

        transfer_id = "transfer_" + hashlib.sha256(job.id.encode("utf-8")).hexdigest()[:24]
        destination = (self._transfer_root / transfer_id).resolve()
        if destination.parent != self._transfer_root:
            raise ValueError("Experimental transfer escaped its configured root")
        if destination.exists():
            return transfer_id
        self._transfer_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".pending-s10-", dir=self._transfer_root))
        try:
            for relative in paths:
                local_parent = staging.joinpath(*relative.parts[:-1])
                local_parent.mkdir(parents=True, exist_ok=True)
                await client.run(
                    client.volume_get_argv(
                        execution.volume_name,
                        relative.as_posix(),
                        local_parent,
                    )
                )
                if not staging.joinpath(*relative.parts).is_file():
                    raise FileNotFoundError(relative.as_posix())
            os.replace(staging, destination)
        finally:
            await asyncio.to_thread(_remove_tree, staging)
        return transfer_id


def freeze_song_contracts(database_path: Path) -> tuple[ExperimentalSongContract, ...]:
    """Freeze five promoted project contracts without exposing creative text."""

    repository = SqliteProjectRepository(database_path)
    songs: list[ExperimentalSongContract] = []
    try:
        for index, project_id in enumerate(PROJECT_IDS, start=1):
            repository.get_project(owner_id=OWNER_ID, project_id=project_id)
            selections = repository.get_index(owner_id=OWNER_ID, project_id=project_id)
            selected = {item.document_type: item for item in selections.selections}
            expected = {
                DocumentType.BRIEF,
                DocumentType.BLUEPRINT,
                DocumentType.LYRICS,
                DocumentType.GENERATION_PLAN,
            }
            if set(selected) != expected:
                raise ValueError("Experiment project must have four selected document families")
            revisions = []
            payloads: dict[DocumentType, JsonObject] = {}
            for document_type in (
                DocumentType.BRIEF,
                DocumentType.BLUEPRINT,
                DocumentType.LYRICS,
                DocumentType.GENERATION_PLAN,
            ):
                selection = selected[document_type]
                if (
                    selection.working_revision_id is None
                    or selection.working_revision_id != selection.accepted_revision_id
                ):
                    raise ValueError("Experiment requires promoted working revisions")
                revision = repository.get_revision(
                    owner_id=OWNER_ID,
                    project_id=project_id,
                    revision_id=selection.working_revision_id,
                )
                revisions.append(revision)
                payloads[document_type] = repository.revision_payload(revision)
            brief = payloads[DocumentType.BRIEF]
            blueprint = payloads[DocumentType.BLUEPRINT]
            lyrics = payloads[DocumentType.LYRICS]
            prompt = _song_prompt(brief, blueprint)
            lyric_text = _song_lyrics(blueprint, lyrics)
            revision_ids = tuple(item.id for item in revisions)
            song_checksum = content_checksum(
                json.dumps(
                    {
                        "project_id": str(project_id),
                        "revisions": [
                            {"id": str(item.id), "checksum": item.checksum} for item in revisions
                        ],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
            songs.append(
                ExperimentalSongContract(
                    project_id=project_id,
                    contract_checksum=song_checksum,
                    source_revision_ids=revision_ids,
                    plan_revision_id=revisions[-1].id,
                    duration_seconds=_number(brief, "duration_seconds"),
                    tempo_bpm=_integer(brief, "tempo_bpm"),
                    prompt=prompt,
                    lyrics=lyric_text,
                    heartmula_seed=41_000 + index,
                    ace_seed=42_000 + index,
                )
            )
    finally:
        repository.close()
    frozen = tuple(songs)
    validate_song_contracts(frozen)
    return frozen


def build_authorization(request_checksum: str, approved_max_usd: float) -> JsonObject:
    """Build the exact non-retrying authorization acknowledged by the client."""

    authorization: JsonObject = {
        "experiment_id": EXPERIMENT_ID,
        "request_checksum": request_checksum,
        "gpu_execution_approved": True,
        "experimental_vietnamese_approved": True,
        "provider_price_prechecked": True,
        "direct_ace_vocal_approved": True,
        "automatic_retry": False,
        "provider_fallback": False,
        "gpu_fallback": False,
        "model_fallback": False,
        "precision_fallback": False,
        "language_fallback": False,
        "reference_media_used": False,
        "provider": "modal",
        "provider_cli_version": "1.6.3",
        "provider_price_source": MODAL_PRICING_SOURCE,
        "estimated_aggregate_max_usd": estimated_aggregate_max_usd(),
        "approved_max_metered_usd": approved_max_usd,
        "backend_revisions": {
            HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
            ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
        },
        "project_count": 5,
    }
    validate_experiment_authorization(authorization, request_checksum=request_checksum)
    return authorization


async def execute_batches(
    *,
    database_path: Path,
    artifact_root: Path,
    transfer_root: Path,
    modal_executable: str,
    songs: tuple[ExperimentalSongContract, ...],
    authorization: JsonObject,
) -> tuple[GpuJob, ...]:
    """Queue both provider calls first, then execute them with one scheduler slot."""

    executions = (
        BackendExecution(
            HEARTMULA_EXPERIMENT_BACKEND_ID,
            HEARTMULA_SOURCE_REVISION,
            HEARTMULA_MODAL_APP,
            REPOSITORY_ROOT / "scripts" / "modal" / "s10_heartmula_vi_batch.py",
            HEARTMULA_VOLUME,
            2_100.0,
        ),
        BackendExecution(
            ACE_EXPERIMENT_BACKEND_ID,
            ACE_FLOAT32_REVISION,
            ACE_MODAL_APP,
            REPOSITORY_ROOT / "scripts" / "modal" / "s10_ace_vi_batch.py",
            ACE_VOLUME,
            900.0,
        ),
    )
    settings = HarnessSettings(
        database_path=database_path,
        artifact_root=artifact_root,
        transfer_root=transfer_root,
        runner="fake",
        scheduler_poll_seconds=0.1,
        idle_timeout_seconds=5.0,
        job_timeout_seconds=2_200.0,
        job_lease_seconds=120.0,
        job_heartbeat_seconds=20.0,
        job_max_attempts=1,
    )
    runner = ExperimentalModalBatchRunner(
        executable=modal_executable,
        transfer_root=transfer_root,
        executions=executions,
    )
    harness = GpuHarness(
        settings,
        runner=runner,
        result_processor=PassthroughResultProcessor(),
        worker_id="s10-vi-dual-backend",
    )
    serialized_songs = [song.to_json() for song in songs]
    request_checksum = experiment_request_checksum(songs)
    queued = tuple(
        harness.enqueue(
            user_id=str(OWNER_ID),
            kind=EXPERIMENT_JOB_KIND,
            payload={
                "experiment_id": EXPERIMENT_ID,
                "backend_id": execution.backend_id,
                "backend_revision": execution.revision,
                "request_checksum": request_checksum,
                "songs": serialized_songs,
                "authorization": authorization,
            },
            idempotency_key=f"{EXPERIMENT_ID}:{execution.backend_id}:{request_checksum}",
        )
        for execution in executions
    )
    await harness.start()
    try:
        deadline = time.monotonic() + 3_200.0
        while True:
            jobs = tuple(harness.store.get(job.id) for job in queued)
            if all(job.state in _TERMINAL_STATES for job in jobs):
                return jobs
            if time.monotonic() >= deadline:
                raise TimeoutError("S10 dual-backend jobs did not reach terminal state")
            await asyncio.sleep(1.0)
    finally:
        await harness.close()


def publish_successful_batches(
    *,
    database_path: Path,
    artifact_root: Path,
    transfer_root: Path,
    jobs: Sequence[GpuJob],
) -> tuple[JsonObject, ...]:
    """Validate, atomically publish, and expose every successful experimental take."""

    artifact_store = AtomicArtifactStore(artifact_root)
    job_store = SqliteJobStore(database_path, max_attempts=1)
    published: list[JsonObject] = []
    try:
        for job in jobs:
            if job.state is not JobState.SUCCEEDED or job.result is None:
                continue
            backend_id = _string(job.result, "backend_id")
            transfer_id = _string(job.result, "_transfer_id")
            environment = _object(job.result, "environment")
            artifacts = _object_list(job.result, "artifacts")
            for artifact_record in artifacts:
                ProjectId(_string(artifact_record, "project_id"))
                relative = PurePosixPath(_string(artifact_record, "relative_path"))
                source = (transfer_root / transfer_id).joinpath(*relative.parts).resolve()
                expected_root = (transfer_root / transfer_id).resolve()
                if not source.is_relative_to(expected_root) or source == expected_root:
                    raise ValueError("Downloaded experiment artifact escaped its transfer root")
                if source.stat().st_size != _integer(artifact_record, "size_bytes"):
                    raise ValueError("Downloaded experiment artifact size changed")
                audio_sha256 = _sha256(source)
                if audio_sha256 != _string(artifact_record, "sha256"):
                    raise ValueError("Downloaded experiment artifact checksum changed")
                validation = validate_pcm16_wav(source, expected_duration_seconds=30.0)
                if validation.get("passed") is not True:
                    raise ValueError("Downloaded experiment artifact failed local validation")
                published.append(
                    _publish_one_take(
                        artifact_store=artifact_store,
                        job_store=job_store,
                        gpu_job=job,
                        backend_id=backend_id,
                        artifact_record=artifact_record,
                        environment=environment,
                        audio_content=source.read_bytes(),
                        audio_sha256=audio_sha256,
                        validation=validation,
                    )
                )
    finally:
        job_store.close()
    return tuple(published)


def _publish_one_take(
    *,
    artifact_store: AtomicArtifactStore,
    job_store: SqliteJobStore,
    gpu_job: GpuJob,
    backend_id: str,
    artifact_record: JsonObject,
    environment: JsonObject,
    audio_content: bytes,
    audio_sha256: str,
    validation: JsonObject,
) -> JsonObject:
    project_id = ProjectId(_string(artifact_record, "project_id"))
    plan_revision_id = RevisionId(_string(artifact_record, "plan_revision_id"))
    source_revision_ids = tuple(
        RevisionId(item) for item in _string_list(artifact_record, "source_revision_ids")
    )
    seed = _integer(artifact_record, "seed")
    song_checksum = _string(artifact_record, "contract_checksum")
    suffix = hashlib.sha256(f"{EXPERIMENT_ID}\0{backend_id}\0{project_id}".encode()).hexdigest()[
        :24
    ]
    take_id = TakeId(f"take_{suffix}")
    audio_id = ArtifactId(f"art_{suffix}_wav")
    manifest_id = ArtifactId(f"art_{suffix}_manifest")
    request_id = f"req_{suffix}"
    batch_id = f"batch_{suffix}"
    backend_revision, model_ids, license_ids, label = _backend_manifest_fields(backend_id)
    manifest = GenerationManifest(
        project_id=project_id,
        request_id=request_id,
        contract_checksum=song_checksum,
        take_id=take_id,
        artifact_id=audio_id,
        artifact_sha256=audio_sha256,
        source_revision_ids=source_revision_ids,
        backend=backend_id,
        backend_revision=backend_revision,
        model_ids=model_ids,
        settings={
            "operation": "text2music",
            "language": "vi",
            "vocal_mode": "vocal",
            "duration_seconds": 30.0,
            "backend_take_id": f"experimental_{backend_id}",
            "variation_label": label,
            "variation": {
                "experimental": True,
                "automatic_retry": False,
                "fallback": False,
                "reference_media_used": False,
            },
        },
        seed=seed,
        audio=validation,
        environment={
            **environment,
            "experiment_id": EXPERIMENT_ID,
            "durable_gpu_job_id": gpu_job.id,
        },
        license_provenance=license_ids,
    )
    manifest_content = (
        json.dumps(
            to_json_object(manifest), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        + "\n"
    ).encode("utf-8")
    artifacts = artifact_store.publish_batch(
        owner_id=OWNER_ID,
        project_id=project_id,
        batch_id=batch_id,
        writes=(
            ArtifactWrite(audio_id, "audio/wav", audio_content, source_revision_ids),
            ArtifactWrite(
                manifest_id,
                "application/json",
                manifest_content,
                source_revision_ids,
            ),
        ),
    )
    by_id = {item.id: item for item in artifacts}
    take = Take(
        id=take_id,
        project_id=project_id,
        plan_revision_id=plan_revision_id,
        artifact_ids=(audio_id, manifest_id),
        seed=seed,
    )
    result = {
        "status": "succeeded",
        "kind": PUBLICATION_JOB_KIND,
        "generation": {
            "batch_id": batch_id,
            "contract_checksum": song_checksum,
            "takes": [
                {
                    "take": to_json_object(take),
                    "audio_artifact": to_json_object(by_id[audio_id]),
                    "manifest_artifact": to_json_object(by_id[manifest_id]),
                    "manifest": to_json_object(manifest),
                }
            ],
        },
    }
    publication = job_store.enqueue(
        user_id=str(OWNER_ID),
        kind=PUBLICATION_JOB_KIND,
        payload={
            "generation_request": {
                "project_id": str(project_id),
                "request_id": request_id,
                "experiment_id": EXPERIMENT_ID,
                "backend_id": backend_id,
                "contract_checksum": song_checksum,
            },
            "source_gpu_job_id": gpu_job.id,
        },
        idempotency_key=f"{EXPERIMENT_ID}:publish:{backend_id}:{project_id}",
    )
    if publication.state is JobState.QUEUED:
        claimed = job_store.claim_next(lease_owner="s10-experiment-publisher", lease_seconds=60.0)
        if claimed is None or claimed.id != publication.id or claimed.lease_token is None:
            raise RuntimeError("Experimental publication job was not claimed exactly")
        job_store.complete(claimed.id, claimed.lease_token, result)
        publication = job_store.get(claimed.id)
    if publication.state is not JobState.SUCCEEDED:
        raise RuntimeError("Experimental publication job did not succeed")
    return {
        "project_id": str(project_id),
        "backend_id": backend_id,
        "gpu_job_id": gpu_job.id,
        "publication_job_id": publication.id,
        "take_id": str(take_id),
        "audio_artifact_id": str(audio_id),
        "manifest_artifact_id": str(manifest_id),
        "audio_sha256": audio_sha256,
        "audio_size_bytes": len(audio_content),
        "validation": validation,
    }


def _backend_manifest_fields(
    backend_id: str,
) -> tuple[str, tuple[str, ...], tuple[str, ...], str]:
    if backend_id == HEARTMULA_EXPERIMENT_BACKEND_ID:
        return (
            HEARTMULA_SOURCE_REVISION,
            (HEARTMULA_BASE_MODEL_ID, HEARTMULA_MODEL_ID, HEARTCODEC_MODEL_ID),
            ("Apache-2.0",),
            "HeartMuLa Vietnamese experiment",
        )
    if backend_id == ACE_EXPERIMENT_BACKEND_ID:
        return (
            ACE_FLOAT32_REVISION,
            (ACE_MODEL_ID,),
            ("MIT",),
            "ACE float32 direct-vocal experiment",
        )
    raise ValueError("Unknown experimental backend")


def _song_prompt(brief: JsonObject, blueprint: JsonObject) -> str:
    genres = ", ".join(_string_list(brief, "genres"))
    moods = ", ".join(_string_list(brief, "moods"))
    sections = blueprint.get("sections")
    if not isinstance(sections, list):
        raise ValueError("Blueprint sections must be an array")
    section_names = ", ".join(
        _string(section, "name") for section in sections if isinstance(section, dict)
    )
    return (
        f"{_string(brief, 'concept')} Style: {_string(brief, 'style_description')}. "
        f"Genres: {genres}. Moods: {moods}. Vocal: {_string(brief, 'vocal')}. "
        f"Tempo: {_integer(brief, 'tempo_bpm')} BPM. Structure: {section_names}."
    )


def _song_lyrics(blueprint: JsonObject, lyrics: JsonObject) -> str:
    raw_sections = blueprint.get("sections")
    raw_lines = lyrics.get("lines")
    if not isinstance(raw_sections, list) or not isinstance(raw_lines, list):
        raise ValueError("Blueprint sections and lyric lines must be arrays")
    section_names = {
        _string(section, "id"): _string(section, "name")
        for section in raw_sections
        if isinstance(section, dict)
    }
    grouped: list[str] = []
    current_section: str | None = None
    for raw_line in raw_lines:
        if not isinstance(raw_line, dict):
            raise ValueError("Lyric line must be an object")
        section_id = _string(raw_line, "section_id")
        if section_id != current_section:
            grouped.append(f"[{section_names.get(section_id, section_id)}]")
            current_section = section_id
        grouped.append(_string(raw_line, "text"))
    result = "\n".join(grouped).strip()
    if not result:
        raise ValueError("Experiment lyrics must not be empty")
    return result


def _load_modal_result(path: Path) -> dict[str, Any]:
    value: object = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError("Modal result must be an object")
    return cast(dict[str, Any], value)


def _write_json_atomic(path: Path, payload: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def _object(payload: Mapping[str, object], name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return cast(JsonObject, value)


def _object_list(payload: Mapping[str, object], name: str) -> tuple[JsonObject, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{name} must be an object array")
    return tuple(cast(JsonObject, item) for item in value)


def _string(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _string_list(payload: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be a string array")
    return tuple(value)


def _integer(payload: Mapping[str, object], name: str) -> int:
    value = payload.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    return value


def _number(payload: Mapping[str, object], name: str) -> float:
    value = payload.get(name)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    return float(value)


_TERMINAL_STATES = {
    JobState.SUCCEEDED,
    JobState.FAILED,
    JobState.CANCELLED,
    JobState.DEAD_LETTERED,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/harness.db"))
    parser.add_argument("--artifact-root", type=Path, default=Path("data/artifacts"))
    parser.add_argument("--transfer-root", type=Path, default=Path("data/transfers"))
    parser.add_argument("--modal-executable", default="/home/caoha/.local/bin/modal")
    parser.add_argument(
        "--evidence-output",
        type=Path,
        default=Path("data/s10_vi_experiment/results.json"),
    )
    parser.add_argument("--approved-max-usd", type=float, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if os.getenv("MELQIVRA_S10_DUAL_BACKEND_APPROVED") != "true":
        raise PermissionError("Explicit S10 dual-backend approval environment flag is required")
    if not args.execute:
        raise PermissionError("--execute is required for the approved GPU comparison")
    if args.approved_max_usd != APPROVED_AGGREGATE_CEILING_USD:
        raise ValueError("Execution requires the exact client-approved US$1.00 ceiling")
    songs = freeze_song_contracts(args.database)
    request_checksum = experiment_request_checksum(songs)
    authorization = build_authorization(request_checksum, args.approved_max_usd)
    jobs = asyncio.run(
        execute_batches(
            database_path=args.database,
            artifact_root=args.artifact_root,
            transfer_root=args.transfer_root,
            modal_executable=args.modal_executable,
            songs=songs,
            authorization=authorization,
        )
    )
    published = publish_successful_batches(
        database_path=args.database,
        artifact_root=args.artifact_root,
        transfer_root=args.transfer_root,
        jobs=jobs,
    )
    evidence: JsonObject = {
        "schema_version": 1,
        "experiment_id": EXPERIMENT_ID,
        "request_checksum": request_checksum,
        "estimated_aggregate_max_usd": estimated_aggregate_max_usd(),
        "approved_max_metered_usd": args.approved_max_usd,
        "automatic_retry": False,
        "fallback": False,
        "reference_media_used": False,
        "jobs": [
            {
                "job_id": job.id,
                "backend_id": _string(job.payload, "backend_id"),
                "state": job.state.value,
                "error": job.error,
            }
            for job in jobs
        ],
        "published": list(published),
    }
    _write_json_atomic(args.evidence_output, evidence)
    print(
        json.dumps(
            {
                "status": "succeeded" if len(published) == 10 else "partial",
                "jobs": [job.state.value for job in jobs],
                "published_take_count": len(published),
                "evidence": str(args.evidence_output),
            },
            sort_keys=True,
        )
    )
    return 0 if len(published) == 10 else 1


if __name__ == "__main__":
    raise SystemExit(main())
