"""Authorization and integrity contract for two 180-second Vietnamese pilots."""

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
from agent_music.s10_vi_experiment import (
    ACE_CPU_CORES,
    ACE_EXPERIMENT_BACKEND_ID,
    ACE_MAX_FUNCTION_SECONDS,
    ACE_MEMORY_GIB,
    HEARTMULA_CPU_CORES,
    HEARTMULA_EXPERIMENT_BACKEND_ID,
    HEARTMULA_MAX_FUNCTION_SECONDS,
    HEARTMULA_MEMORY_GIB,
)

EXPERIMENT_ID = "s10_vi_full_song_pilot_20261116"
APPROVED_PHASE1_CEILING_USD = 1.0
PILOT_DURATION_SECONDS = 180.0
EXPECTED_PROJECT_COUNT = 1
MAX_ARTIFACT_BYTES_PER_TAKE = 40_000_000


@dataclass(frozen=True, slots=True)
class FullSongPilotContract:
    """One immutable 180-second project contract supplied to both workers."""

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
            raise ValueError("Pilot song contract checksum must be SHA-256")
        if (
            len(self.source_revision_ids) != 4
            or self.plan_revision_id not in self.source_revision_ids
        ):
            raise ValueError("Pilot song contract must pin four revisions including the plan")
        for revision_id in self.source_revision_ids:
            validate_identifier(str(revision_id))
        if self.duration_seconds != PILOT_DURATION_SECONDS:
            raise ValueError("Full-song pilot is fixed to 180 seconds")
        if not 40 <= self.tempo_bpm <= 240:
            raise ValueError("Pilot tempo must be between 40 and 240 BPM")
        if not self.prompt.strip() or not self.lyrics.strip():
            raise ValueError("Pilot requires private prompt and Vietnamese lyrics")
        if self.heartmula_seed < 0 or self.ace_seed < 0:
            raise ValueError("Pilot seeds must be non-negative")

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
    """Return the public-list maximum for one exact 180-second pilot call."""

    if backend_id == HEARTMULA_EXPERIMENT_BACKEND_ID:
        seconds = HEARTMULA_MAX_FUNCTION_SECONDS
        cpu_cores = HEARTMULA_CPU_CORES
        memory_gib = HEARTMULA_MEMORY_GIB
    elif backend_id == ACE_EXPERIMENT_BACKEND_ID:
        seconds = ACE_MAX_FUNCTION_SECONDS
        cpu_cores = ACE_CPU_CORES
        memory_gib = ACE_MEMORY_GIB
    else:
        raise ValueError("Unknown full-song pilot backend")
    compute_per_second = (
        MODAL_T4_USD_PER_SECOND
        + (cpu_cores * MODAL_CPU_USD_PER_CORE_SECOND)
        + (memory_gib * MODAL_MEMORY_USD_PER_GIB_SECOND)
    )
    egress = (MAX_ARTIFACT_BYTES_PER_TAKE / (1024**3)) * MODAL_EGRESS_USD_PER_GIB
    return round((compute_per_second * seconds) + egress, 6)


def estimated_aggregate_max_usd() -> float:
    """Return the exact public-list maximum for the two pilot calls."""

    return round(
        estimated_backend_max_usd(HEARTMULA_EXPERIMENT_BACKEND_ID)
        + estimated_backend_max_usd(ACE_EXPERIMENT_BACKEND_ID),
        6,
    )


def pilot_request_checksum(songs: Sequence[FullSongPilotContract]) -> str:
    """Bind authorization to the current immutable full-song contract."""

    validate_pilot_contracts(songs)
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


def validate_pilot_contracts(songs: Sequence[FullSongPilotContract]) -> None:
    """Reject shape changes, duplicate revisions, and any second project."""

    if len(songs) != EXPECTED_PROJECT_COUNT:
        raise ValueError("Full-song pilot requires exactly one project")
    song = songs[0]
    song.validate()
    if len(set(song.source_revision_ids)) != len(song.source_revision_ids):
        raise ValueError("Pilot source revision IDs must be unique")


def song_contract_from_json(payload: Mapping[str, object]) -> FullSongPilotContract:
    """Decode one private pilot song contract and revalidate it."""

    raw_revisions = payload.get("source_revision_ids")
    if not isinstance(raw_revisions, list) or not all(
        isinstance(item, str) for item in raw_revisions
    ):
        raise ValueError("Pilot source revision IDs must be a string array")
    contract = FullSongPilotContract(
        project_id=ProjectId(_required_string(payload, "project_id")),
        contract_checksum=_required_string(payload, "contract_checksum"),
        source_revision_ids=tuple(RevisionId(item) for item in raw_revisions),
        plan_revision_id=RevisionId(_required_string(payload, "plan_revision_id")),
        duration_seconds=_required_number(payload, "duration_seconds"),
        tempo_bpm=_required_integer(payload, "tempo_bpm"),
        prompt=_required_string(payload, "prompt"),
        lyrics=_required_string(payload, "lyrics"),
        heartmula_seed=_required_integer(payload, "heartmula_seed"),
        ace_seed=_required_integer(payload, "ace_seed"),
    )
    contract.validate()
    return contract


def validate_pilot_authorization(
    authorization: Mapping[str, object], *, request_checksum: str
) -> None:
    """Validate the exact client-approved phase-one execution contract."""

    required_true = (
        "gpu_execution_approved",
        "experimental_vietnamese_approved",
        "provider_price_prechecked",
        "direct_ace_vocal_approved",
        "full_song_pilot_approved",
    )
    if not all(authorization.get(name) is True for name in required_true):
        raise ValueError("Full-song pilot authorization is incomplete")
    required_false = (
        "automatic_retry",
        "provider_fallback",
        "gpu_fallback",
        "model_fallback",
        "precision_fallback",
        "language_fallback",
        "reference_media_used",
        "lm_used",
    )
    if any(authorization.get(name) is not False for name in required_false):
        raise ValueError("Full-song pilot forbids retry, fallback, LM, and reference media")
    if authorization.get("experiment_id") != EXPERIMENT_ID:
        raise ValueError("Full-song pilot identity changed")
    if authorization.get("request_checksum") != request_checksum:
        raise ValueError("Authorization selected a different full-song contract")
    if authorization.get("provider") != "modal":
        raise ValueError("Full-song pilot provider changed")
    if authorization.get("provider_cli_version") != "1.6.3":
        raise ValueError("Full-song pilot requires Modal CLI 1.6.3")
    if authorization.get("provider_price_source") != MODAL_PRICING_SOURCE:
        raise ValueError("Full-song pilot price source changed")
    estimated = authorization.get("estimated_aggregate_max_usd")
    if not isinstance(estimated, int | float) or isinstance(estimated, bool):
        raise ValueError("Full-song pilot estimate is invalid")
    if not math.isclose(float(estimated), estimated_aggregate_max_usd(), abs_tol=0.000001):
        raise ValueError("Full-song pilot estimate changed")
    ceiling = authorization.get("approved_max_metered_usd")
    if not isinstance(ceiling, int | float) or isinstance(ceiling, bool):
        raise ValueError("Full-song pilot ceiling is invalid")
    if not math.isclose(float(ceiling), APPROVED_PHASE1_CEILING_USD, abs_tol=0.000001):
        raise ValueError("Full-song pilot requires the exact US$1.00 ceiling")
    if float(ceiling) < estimated_aggregate_max_usd():
        raise ValueError("Full-song pilot estimate exceeds the approved ceiling")
    expected_revisions = {
        HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
        ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
    }
    if authorization.get("backend_revisions") != expected_revisions:
        raise ValueError("Full-song pilot backend revisions changed")
    if authorization.get("project_count") != EXPECTED_PROJECT_COUNT:
        raise ValueError("Full-song pilot project count changed")
    if authorization.get("duration_seconds") != PILOT_DURATION_SECONDS:
        raise ValueError("Full-song pilot duration changed")


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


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
