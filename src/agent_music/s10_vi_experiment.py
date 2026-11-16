"""Authorization and integrity contracts for the bounded S10 Vietnamese experiment."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_music.backends.heartmula import HEARTMULA_SOURCE_REVISION
from agent_music.domain import JsonObject, ProjectId, RevisionId, validate_identifier
from agent_music.s05_ace_probe import (
    ACE_FLOAT32_REVISION,
    MODAL_CPU_USD_PER_CORE_SECOND,
    MODAL_EGRESS_USD_PER_GIB,
    MODAL_MEMORY_USD_PER_GIB_SECOND,
    MODAL_PRICING_SOURCE,
    MODAL_T4_USD_PER_SECOND,
)

EXPERIMENT_ID = "s10_vi_dual_backend_20261116"
APPROVED_AGGREGATE_CEILING_USD = 1.0
EXPECTED_PROJECT_COUNT = 5
MAX_ARTIFACT_BYTES_PER_TAKE = 10_000_000

HEARTMULA_EXPERIMENT_BACKEND_ID = "heartmula_3b_vi_experimental"
ACE_EXPERIMENT_BACKEND_ID = "ace_step_float32_vi_experimental"

HEARTMULA_MODAL_APP = "melqivra-s10-heartmula-vi-batch"
ACE_MODAL_APP = "melqivra-s10-ace-vi-batch"
HEARTMULA_VOLUME = "melqivra-s05-heartmula-3b-5858ca8f1ffe"
ACE_VOLUME = "melqivra-s01-model-cache-dce621408bee"

HEARTMULA_MAX_FUNCTION_SECONDS = 1_800
ACE_MAX_FUNCTION_SECONDS = 700
HEARTMULA_CPU_CORES = 4
ACE_CPU_CORES = 4
HEARTMULA_MEMORY_GIB = 16
ACE_MEMORY_GIB = 24


@dataclass(frozen=True, slots=True)
class ExperimentalSongContract:
    """One immutable project contract supplied privately to both batch workers."""

    project_id: ProjectId
    contract_checksum: str
    source_revision_ids: tuple[RevisionId, ...]
    plan_revision_id: RevisionId
    duration_seconds: float
    tempo_bpm: int
    prompt: str
    lyrics: str
    heartmula_seed: int
    ace_seed: int

    def validate(self) -> None:
        validate_identifier(str(self.project_id))
        if not _is_sha256(self.contract_checksum):
            raise ValueError("Song contract checksum must be SHA-256")
        if (
            len(self.source_revision_ids) != 4
            or self.plan_revision_id not in self.source_revision_ids
        ):
            raise ValueError("Song contract must pin four revisions including the plan")
        for revision_id in self.source_revision_ids:
            validate_identifier(str(revision_id))
        if self.duration_seconds != 30.0:
            raise ValueError("S10 comparison is fixed to 30 seconds")
        if not 40 <= self.tempo_bpm <= 240:
            raise ValueError("S10 comparison tempo must be between 40 and 240 BPM")
        if not self.prompt.strip() or not self.lyrics.strip():
            raise ValueError("S10 comparison requires private prompt and Vietnamese lyrics")
        if self.heartmula_seed < 0 or self.ace_seed < 0:
            raise ValueError("Experiment seeds must be non-negative")

    def to_json(self) -> JsonObject:
        self.validate()
        return {
            "project_id": str(self.project_id),
            "contract_checksum": self.contract_checksum,
            "source_revision_ids": [str(item) for item in self.source_revision_ids],
            "plan_revision_id": str(self.plan_revision_id),
            "duration_seconds": self.duration_seconds,
            "tempo_bpm": self.tempo_bpm,
            "prompt": self.prompt,
            "lyrics": self.lyrics,
            "heartmula_seed": self.heartmula_seed,
            "ace_seed": self.ace_seed,
        }


def estimated_backend_max_usd(backend_id: str) -> float:
    """Return the public-list-price upper bound for one exact batch call."""

    if backend_id == HEARTMULA_EXPERIMENT_BACKEND_ID:
        seconds = HEARTMULA_MAX_FUNCTION_SECONDS
        cpu_cores = HEARTMULA_CPU_CORES
        memory_gib = HEARTMULA_MEMORY_GIB
    elif backend_id == ACE_EXPERIMENT_BACKEND_ID:
        seconds = ACE_MAX_FUNCTION_SECONDS
        cpu_cores = ACE_CPU_CORES
        memory_gib = ACE_MEMORY_GIB
    else:
        raise ValueError("Unknown S10 experimental backend")
    compute_per_second = (
        MODAL_T4_USD_PER_SECOND
        + (cpu_cores * MODAL_CPU_USD_PER_CORE_SECOND)
        + (memory_gib * MODAL_MEMORY_USD_PER_GIB_SECOND)
    )
    egress = (
        (EXPECTED_PROJECT_COUNT * MAX_ARTIFACT_BYTES_PER_TAKE) / (1024**3)
    ) * MODAL_EGRESS_USD_PER_GIB
    return round((compute_per_second * seconds) + egress, 6)


def estimated_aggregate_max_usd() -> float:
    """Return the sum of both bounded backend calls."""

    return round(
        estimated_backend_max_usd(HEARTMULA_EXPERIMENT_BACKEND_ID)
        + estimated_backend_max_usd(ACE_EXPERIMENT_BACKEND_ID),
        6,
    )


def experiment_request_checksum(songs: Sequence[ExperimentalSongContract]) -> str:
    """Bind authorization to all exact project contracts without logging content."""

    validate_song_contracts(songs)
    payload = {
        "experiment_id": EXPERIMENT_ID,
        "heartmula_revision": HEARTMULA_SOURCE_REVISION,
        "ace_revision": ACE_FLOAT32_REVISION,
        "songs": [song.to_json() for song in songs],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_song_contracts(songs: Sequence[ExperimentalSongContract]) -> None:
    """Reject incomplete, duplicated, or shape-changing experiment batches."""

    if len(songs) != EXPECTED_PROJECT_COUNT:
        raise ValueError(f"S10 comparison requires exactly {EXPECTED_PROJECT_COUNT} projects")
    observed_projects: set[ProjectId] = set()
    heart_seeds: set[int] = set()
    ace_seeds: set[int] = set()
    for song in songs:
        song.validate()
        if song.project_id in observed_projects:
            raise ValueError("S10 comparison project IDs must be unique")
        if song.heartmula_seed in heart_seeds or song.ace_seed in ace_seeds:
            raise ValueError("S10 comparison seeds must be unique per backend")
        observed_projects.add(song.project_id)
        heart_seeds.add(song.heartmula_seed)
        ace_seeds.add(song.ace_seed)


def song_contract_from_json(payload: Mapping[str, object]) -> ExperimentalSongContract:
    """Decode one private runtime song contract and revalidate every field."""

    source_revision_ids = payload.get("source_revision_ids")
    if not isinstance(source_revision_ids, list) or not all(
        isinstance(item, str) for item in source_revision_ids
    ):
        raise ValueError("Song source revisions must be a string array")
    song = ExperimentalSongContract(
        project_id=ProjectId(_required_string(payload, "project_id")),
        contract_checksum=_required_string(payload, "contract_checksum"),
        source_revision_ids=tuple(RevisionId(item) for item in source_revision_ids),
        plan_revision_id=RevisionId(_required_string(payload, "plan_revision_id")),
        duration_seconds=_required_number(payload, "duration_seconds"),
        tempo_bpm=_required_integer(payload, "tempo_bpm"),
        prompt=_required_string(payload, "prompt"),
        lyrics=_required_string(payload, "lyrics"),
        heartmula_seed=_required_integer(payload, "heartmula_seed"),
        ace_seed=_required_integer(payload, "ace_seed"),
    )
    song.validate()
    return song


def validate_experiment_authorization(
    authorization: Mapping[str, object],
    *,
    request_checksum: str,
) -> None:
    """Reject GPU work unless the exact user-approved experiment is preserved."""

    required_true = (
        "gpu_execution_approved",
        "experimental_vietnamese_approved",
        "provider_price_prechecked",
        "direct_ace_vocal_approved",
    )
    if not all(authorization.get(name) is True for name in required_true):
        raise ValueError("GPU, experimental-route, price, and direct-vocal approvals are required")
    required_false = (
        "automatic_retry",
        "provider_fallback",
        "gpu_fallback",
        "model_fallback",
        "precision_fallback",
        "language_fallback",
        "reference_media_used",
    )
    if any(authorization.get(name) is not False for name in required_false):
        raise ValueError("Retry, fallback, and reference media must remain disabled")
    if authorization.get("experiment_id") != EXPERIMENT_ID:
        raise ValueError("Authorization selected a different experiment")
    if authorization.get("request_checksum") != request_checksum:
        raise ValueError("Authorization selected different project contracts")
    if authorization.get("provider") != "modal":
        raise ValueError("Authorization selected a different provider")
    if authorization.get("provider_cli_version") != "1.6.3":
        raise ValueError("Authorization selected a different Modal CLI")
    if authorization.get("provider_price_source") != MODAL_PRICING_SOURCE:
        raise ValueError("Authorization selected a different price source")
    aggregate = authorization.get("estimated_aggregate_max_usd")
    if not isinstance(aggregate, int | float) or isinstance(aggregate, bool):
        raise ValueError("Authorization aggregate estimate is invalid")
    if not math.isclose(float(aggregate), estimated_aggregate_max_usd(), abs_tol=0.000001):
        raise ValueError("Authorization aggregate estimate changed")
    ceiling = authorization.get("approved_max_metered_usd")
    if not isinstance(ceiling, int | float) or isinstance(ceiling, bool):
        raise ValueError("Authorization cost ceiling is invalid")
    if not math.isclose(float(ceiling), APPROVED_AGGREGATE_CEILING_USD, abs_tol=0.000001):
        raise ValueError("Authorization cost ceiling differs from the client-approved ceiling")
    if float(ceiling) < estimated_aggregate_max_usd():
        raise ValueError("Authorization cost ceiling is below the bounded estimate")
    expected_revisions = {
        HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
        ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
    }
    if authorization.get("backend_revisions") != expected_revisions:
        raise ValueError("Authorization selected different backend revisions")
    if authorization.get("project_count") != EXPECTED_PROJECT_COUNT:
        raise ValueError("Authorization selected a different project count")


def _is_sha256(value: str) -> bool:
    if len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return value == value.lower()


def _required_string(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _required_integer(payload: Mapping[str, object], name: str) -> int:
    value = payload.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    return value


def _required_number(payload: Mapping[str, object], name: str) -> float:
    value = payload.get(name)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    return float(value)
