"""Run and publish the approved two-backend 180-second Vietnamese pilot."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from s10_vi_dual_backend import (
    BackendExecution,
    ExperimentalModalBatchRunner,
)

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
from agent_music.models import GpuJob, JobState
from agent_music.project_repository import SqliteProjectRepository, content_checksum
from agent_music.result_processing import PassthroughResultProcessor
from agent_music.s05_ace_probe import ACE_FLOAT32_REVISION, MODAL_PRICING_SOURCE
from agent_music.s10_vi_experiment import (
    ACE_EXPERIMENT_BACKEND_ID,
    ACE_MODAL_APP,
    ACE_VOLUME,
    HEARTMULA_EXPERIMENT_BACKEND_ID,
    HEARTMULA_MODAL_APP,
    HEARTMULA_VOLUME,
)
from agent_music.s10_vi_full_song_pilot import (
    APPROVED_PHASE1_CEILING_USD,
    EXPERIMENT_ID,
    FullSongPilotContract,
    estimated_aggregate_max_usd,
    pilot_request_checksum,
    validate_pilot_authorization,
    validate_pilot_contracts,
)
from agent_music.scheduler import GpuHarness

OWNER_ID = UserId("usr_local")
PILOT_PROJECT_ID = ProjectId("prj_3ada9faee19f4cb58218fc5b148a5fe6")
EXPERIMENT_JOB_KIND = "music.experiment.full_song_pilot"
PUBLICATION_JOB_KIND = "music.experiment.full_song_publish"
ACE_MODEL_ID = "ACE-Step/Ace-Step1.5@19671f406d603126926c1b7e2adc169acbcade22"
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def freeze_pilot_contract(database_path: Path) -> tuple[FullSongPilotContract, ...]:
    """Freeze the promoted full-song project without exposing its creative text."""

    repository = SqliteProjectRepository(database_path)
    try:
        repository.get_project(owner_id=OWNER_ID, project_id=PILOT_PROJECT_ID)
        selections = repository.get_index(owner_id=OWNER_ID, project_id=PILOT_PROJECT_ID)
        selected = {item.document_type: item for item in selections.selections}
        expected = {
            DocumentType.BRIEF,
            DocumentType.BLUEPRINT,
            DocumentType.LYRICS,
            DocumentType.GENERATION_PLAN,
        }
        if set(selected) != expected:
            raise ValueError("Full-song pilot requires four selected document families")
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
                raise ValueError("Full-song pilot requires promoted working revisions")
            revision = repository.get_revision(
                owner_id=OWNER_ID,
                project_id=PILOT_PROJECT_ID,
                revision_id=selection.working_revision_id,
            )
            revisions.append(revision)
            payloads[document_type] = repository.revision_payload(revision)
        brief = payloads[DocumentType.BRIEF]
        blueprint = payloads[DocumentType.BLUEPRINT]
        lyrics = payloads[DocumentType.LYRICS]
        plan = payloads[DocumentType.GENERATION_PLAN]
        revision_ids = tuple(item.id for item in revisions)
        if _number(brief, "duration_seconds") != 180.0:
            raise ValueError("Pilot Brief is not 180 seconds")
        settings = _object(plan, "settings")
        if _number(settings, "duration_seconds") != 180.0:
            raise ValueError("Pilot Generation Plan is not 180 seconds")
        if _string(plan, "lyrics_revision_id") != str(revisions[2].id):
            raise ValueError("Pilot Generation Plan is not bound to current Lyrics")
        song_checksum = content_checksum(
            json.dumps(
                {
                    "project_id": str(PILOT_PROJECT_ID),
                    "revisions": [
                        {"id": str(item.id), "checksum": item.checksum} for item in revisions
                    ],
                },
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        )
        songs = (
            FullSongPilotContract(
                project_id=PILOT_PROJECT_ID,
                contract_checksum=song_checksum,
                source_revision_ids=revision_ids,
                plan_revision_id=revisions[-1].id,
                duration_seconds=180.0,
                tempo_bpm=_integer(brief, "tempo_bpm"),
                prompt=_song_prompt(brief, blueprint),
                lyrics=_song_lyrics(blueprint, lyrics),
                heartmula_seed=51_001,
                ace_seed=52_001,
            ),
        )
    finally:
        repository.close()
    validate_pilot_contracts(songs)
    return songs


def build_authorization(request_checksum: str, approved_max_usd: float) -> JsonObject:
    """Build the exact client-approved, non-retrying phase-one authorization."""

    authorization: JsonObject = {
        "experiment_id": EXPERIMENT_ID,
        "request_checksum": request_checksum,
        "gpu_execution_approved": True,
        "experimental_vietnamese_approved": True,
        "provider_price_prechecked": True,
        "direct_ace_vocal_approved": True,
        "full_song_pilot_approved": True,
        "automatic_retry": False,
        "provider_fallback": False,
        "gpu_fallback": False,
        "model_fallback": False,
        "precision_fallback": False,
        "language_fallback": False,
        "reference_media_used": False,
        "lm_used": False,
        "provider": "modal",
        "provider_cli_version": "1.6.3",
        "provider_price_source": MODAL_PRICING_SOURCE,
        "estimated_aggregate_max_usd": estimated_aggregate_max_usd(),
        "approved_max_metered_usd": approved_max_usd,
        "backend_revisions": {
            HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
            ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
        },
        "project_count": 1,
        "duration_seconds": 180.0,
    }
    validate_pilot_authorization(authorization, request_checksum=request_checksum)
    return authorization


async def execute_pilots(
    *,
    database_path: Path,
    artifact_root: Path,
    transfer_root: Path,
    modal_executable: str,
    songs: tuple[FullSongPilotContract, ...],
    authorization: JsonObject,
) -> tuple[GpuJob, ...]:
    """Queue both pilots first and execute them through one scheduler slot."""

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
        expected_artifact_count=1,
    )
    harness = GpuHarness(
        settings,
        runner=runner,
        result_processor=PassthroughResultProcessor(),
        worker_id="s10-vi-full-song-pilot",
    )
    serialized_songs = [song.to_json() for song in songs]
    request_checksum = pilot_request_checksum(songs)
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
                raise TimeoutError("Full-song pilot jobs did not reach terminal state")
            await asyncio.sleep(1.0)
    finally:
        await harness.close()


def publish_successful_pilots(
    *,
    database_path: Path,
    artifact_root: Path,
    transfer_root: Path,
    jobs: Sequence[GpuJob],
) -> tuple[JsonObject, ...]:
    """Validate, atomically publish, and expose each successful full-song take."""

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
            if len(artifacts) != 1:
                raise ValueError("Full-song pilot must return one artifact per backend")
            artifact_record = artifacts[0]
            project_id = ProjectId(_string(artifact_record, "project_id"))
            if project_id != PILOT_PROJECT_ID:
                raise ValueError("Full-song pilot returned a different project")
            relative = PurePosixPath(_string(artifact_record, "relative_path"))
            source = (transfer_root / transfer_id).joinpath(*relative.parts).resolve()
            expected_root = (transfer_root / transfer_id).resolve()
            if not source.is_relative_to(expected_root) or source == expected_root:
                raise ValueError("Downloaded pilot artifact escaped its transfer root")
            if source.stat().st_size != _integer(artifact_record, "size_bytes"):
                raise ValueError("Downloaded pilot artifact size changed")
            audio_sha256 = _sha256(source)
            if audio_sha256 != _string(artifact_record, "sha256"):
                raise ValueError("Downloaded pilot artifact checksum changed")
            validation = validate_pcm16_wav(source, expected_duration_seconds=180.0)
            if validation.get("passed") is not True:
                raise ValueError("Downloaded pilot artifact failed local validation")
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
            "duration_seconds": 180.0,
            "backend_take_id": f"full_song_pilot_{backend_id}",
            "variation_label": label,
            "variation": {
                "experimental": True,
                "full_song_pilot": True,
                "automatic_retry": False,
                "fallback": False,
                "reference_media_used": False,
                "lm_used": False,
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
            ArtifactWrite(manifest_id, "application/json", manifest_content, source_revision_ids),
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
        claimed = job_store.claim_next(lease_owner="s10-full-song-publisher", lease_seconds=60.0)
        if claimed is None or claimed.id != publication.id or claimed.lease_token is None:
            raise RuntimeError("Full-song publication job was not claimed exactly")
        job_store.complete(claimed.id, claimed.lease_token, result)
        publication = job_store.get(claimed.id)
    if publication.state is not JobState.SUCCEEDED:
        raise RuntimeError("Full-song publication job did not succeed")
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
            "HeartMuLa Vietnamese 180-second pilot",
        )
    if backend_id == ACE_EXPERIMENT_BACKEND_ID:
        return (
            ACE_FLOAT32_REVISION,
            (ACE_MODEL_ID,),
            ("MIT",),
            "ACE float32 Vietnamese 180-second pilot",
        )
    raise ValueError("Unknown full-song pilot backend")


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
        raise ValueError("Pilot lyrics must not be empty")
    return result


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


def _object(payload: Mapping[str, object], name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return value


def _object_list(payload: Mapping[str, object], name: str) -> tuple[JsonObject, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{name} must be an object array")
    return tuple(value)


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
        default=Path("data/s10_vi_full_song_pilot/results.json"),
    )
    parser.add_argument("--approved-max-usd", type=float, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if os.getenv("MELQIVRA_S10_FULL_SONG_PILOT_APPROVED") != "true":
        raise PermissionError("Explicit full-song pilot approval flag is required")
    if not args.execute:
        raise PermissionError("--execute is required for the approved GPU pilots")
    if args.approved_max_usd != APPROVED_PHASE1_CEILING_USD:
        raise ValueError("Execution requires the exact client-approved US$1.00 ceiling")
    songs = freeze_pilot_contract(args.database)
    request_checksum = pilot_request_checksum(songs)
    authorization = build_authorization(request_checksum, args.approved_max_usd)
    jobs = asyncio.run(
        execute_pilots(
            database_path=args.database,
            artifact_root=args.artifact_root,
            transfer_root=args.transfer_root,
            modal_executable=args.modal_executable,
            songs=songs,
            authorization=authorization,
        )
    )
    published = publish_successful_pilots(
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
        "lm_used": False,
        "reference_media_used": False,
        "jobs": [
            {
                "job_id": job.id,
                "backend_id": _string(job.payload, "backend_id"),
                "state": job.state.value,
                "attempt_count": job.attempt_count,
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
                "status": "succeeded" if len(published) == 2 else "partial",
                "jobs": [job.state.value for job in jobs],
                "published_take_count": len(published),
                "evidence": str(args.evidence_output),
            },
            sort_keys=True,
        )
    )
    return 0 if len(published) == 2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
