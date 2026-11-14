"""Immutable experiment, candidate, blind-review, and rating contracts."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import cast

from agent_music.domain import JsonObject, JsonValue, validate_identifier
from agent_music.evaluation_benchmark import canonical_json

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class EvaluationPolicyError(RuntimeError):
    """An evaluation operation would weaken blinding, consent, or claim scope."""


class ExperimentArm(StrEnum):
    """Preregistered comparison arms used by the S10 report."""

    DIRECT_PROMPT = "direct_prompt"
    AGENT_PLAN = "agent_plan"
    NO_REPAIR = "no_repair"
    FOCUSED_REPAIR = "focused_repair"
    REGENERATE_ALL = "regenerate_all"


class RatingSource(StrEnum):
    """Evidence population for one completed pairwise rating."""

    NATIVE_HUMAN = "native_human"
    NON_NATIVE_HUMAN = "non_native_human"
    SYNTHETIC = "synthetic"


class PairwisePreference(StrEnum):
    """Blind preference expressed in presentation order."""

    SAMPLE_A = "sample_a"
    SAMPLE_B = "sample_b"
    TIE = "tie"


RUBRIC_DIMENSIONS = (
    "intelligibility",
    "tone",
    "phrasing",
    "singability",
    "structure",
)


@dataclass(frozen=True, slots=True)
class ExperimentSpec:
    """A preregistered comparison that cannot change after candidates exist."""

    experiment_id: str
    dataset_id: str
    dataset_checksum: str
    subset: str
    arms: tuple[ExperimentArm, ...]
    hypothesis: str
    primary_outcome: str
    population: str
    confidence_level: float
    minimum_native_ratings_per_pair: int
    random_seed: int
    created_at: float
    checksum: str

    def validate(self) -> None:
        """Verify complete preregistration and its canonical checksum."""

        validate_identifier(self.experiment_id)
        validate_identifier(self.dataset_id)
        if not _SHA256.fullmatch(self.dataset_checksum):
            raise EvaluationPolicyError("Experiment dataset checksum is invalid")
        if self.subset not in {"calibration", "development", "evaluation"}:
            raise EvaluationPolicyError("Experiment subset is invalid")
        if len(self.arms) < 2 or len(set(self.arms)) != len(self.arms):
            raise EvaluationPolicyError("Experiment must preregister distinct comparison arms")
        if not self.hypothesis.strip() or len(self.hypothesis) > 2_000:
            raise EvaluationPolicyError("Experiment hypothesis is empty or too long")
        if self.primary_outcome not in (*RUBRIC_DIMENSIONS, "overall_preference"):
            raise EvaluationPolicyError("Experiment primary outcome is invalid")
        if not self.population.strip() or len(self.population) > 256:
            raise EvaluationPolicyError("Experiment population is invalid")
        if not 0.8 <= self.confidence_level <= 0.999:
            raise EvaluationPolicyError("Experiment confidence level is invalid")
        if not 2 <= self.minimum_native_ratings_per_pair <= 100:
            raise EvaluationPolicyError("Minimum native ratings must be between 2 and 100")
        if self.random_seed < 0:
            raise EvaluationPolicyError("Experiment random seed must be non-negative")
        if not math.isfinite(self.created_at) or self.created_at < 0:
            raise EvaluationPolicyError("Experiment creation time is invalid")
        if not _SHA256.fullmatch(self.checksum):
            raise EvaluationPolicyError("Experiment checksum is invalid")
        if self.checksum != experiment_checksum(self.payload(include_checksum=False)):
            raise EvaluationPolicyError("Experiment checksum does not match preregistration")

    def payload(self, *, include_checksum: bool = True) -> JsonObject:
        """Return the canonical public preregistration payload."""

        payload: JsonObject = {
            "experiment_id": self.experiment_id,
            "dataset_id": self.dataset_id,
            "dataset_checksum": self.dataset_checksum,
            "subset": self.subset,
            "arms": [arm.value for arm in self.arms],
            "hypothesis": self.hypothesis,
            "primary_outcome": self.primary_outcome,
            "population": self.population,
            "confidence_level": self.confidence_level,
            "minimum_native_ratings_per_pair": self.minimum_native_ratings_per_pair,
            "random_seed": self.random_seed,
            "created_at": self.created_at,
        }
        if include_checksum:
            payload["checksum"] = self.checksum
        return payload


def preregister_experiment(
    *,
    experiment_id: str,
    dataset_id: str,
    dataset_checksum: str,
    subset: str,
    arms: tuple[ExperimentArm, ...],
    hypothesis: str,
    primary_outcome: str,
    population: str,
    confidence_level: float,
    minimum_native_ratings_per_pair: int,
    random_seed: int,
    created_at: float,
) -> ExperimentSpec:
    """Create a validated preregistration before any candidate is attached."""

    provisional = ExperimentSpec(
        experiment_id=experiment_id,
        dataset_id=dataset_id,
        dataset_checksum=dataset_checksum,
        subset=subset,
        arms=arms,
        hypothesis=hypothesis.strip(),
        primary_outcome=primary_outcome,
        population=population.strip(),
        confidence_level=confidence_level,
        minimum_native_ratings_per_pair=minimum_native_ratings_per_pair,
        random_seed=random_seed,
        created_at=created_at,
        checksum="0" * 64,
    )
    result = replace(
        provisional,
        checksum=experiment_checksum(provisional.payload(include_checksum=False)),
    )
    result.validate()
    return result


def experiment_checksum(payload: JsonObject) -> str:
    """Return the canonical checksum of a preregistration payload."""

    if "checksum" in payload:
        raise EvaluationPolicyError("Experiment checksum input must omit checksum")
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class EvaluationCandidate:
    """One immutable take attached to one preregistered arm and case."""

    candidate_id: str
    experiment_id: str
    experiment_checksum: str
    case_id: str
    arm: ExperimentArm
    project_id: str
    take_id: str
    audio_artifact_id: str
    audio_sha256: str
    manifest_sha256: str
    created_at: float

    def validate(self) -> None:
        """Validate identifiers and immutable artifact bindings."""

        for value in (
            self.candidate_id,
            self.experiment_id,
            self.case_id,
            self.project_id,
            self.take_id,
            self.audio_artifact_id,
        ):
            validate_identifier(value)
        for checksum in (self.experiment_checksum, self.audio_sha256, self.manifest_sha256):
            if not _SHA256.fullmatch(checksum):
                raise EvaluationPolicyError("Candidate checksum is invalid")
        if not math.isfinite(self.created_at) or self.created_at < 0:
            raise EvaluationPolicyError("Candidate creation time is invalid")

    def to_json(self) -> JsonObject:
        """Return the immutable candidate binding without storage paths."""

        return {
            "candidate_id": self.candidate_id,
            "experiment_id": self.experiment_id,
            "experiment_checksum": self.experiment_checksum,
            "case_id": self.case_id,
            "arm": self.arm.value,
            "project_id": self.project_id,
            "take_id": self.take_id,
            "audio_artifact_id": self.audio_artifact_id,
            "audio_sha256": self.audio_sha256,
            "manifest_sha256": self.manifest_sha256,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class RubricScores:
    """Five bounded native-speaker review dimensions for one candidate."""

    intelligibility: int
    tone: int
    phrasing: int
    singability: int
    structure: int

    def validate(self) -> None:
        """Require every score to use the published 1-to-5 rubric."""

        if any(
            isinstance(score, bool) or not isinstance(score, int) or not 1 <= score <= 5
            for score in self.values()
        ):
            raise EvaluationPolicyError("Rubric scores must be integers from 1 to 5")

    def values(self) -> tuple[int, ...]:
        """Return scores in the stable public rubric order."""

        return (
            self.intelligibility,
            self.tone,
            self.phrasing,
            self.singability,
            self.structure,
        )

    def mean(self) -> float:
        """Return the unweighted published rubric mean."""

        return sum(self.values()) / len(self.values())

    def to_json(self) -> JsonObject:
        """Return rubric fields without reviewer or candidate identifiers."""

        return dict(zip(RUBRIC_DIMENSIONS, self.values(), strict=True))


@dataclass(frozen=True, slots=True)
class PairwiseAssignment:
    """One order-balanced blind pair assigned to an opaque reviewer."""

    assignment_id: str
    experiment_id: str
    pair_id: str
    case_id: str
    reviewer_id: str
    sample_a_candidate_id: str
    sample_b_candidate_id: str
    created_at: float

    def validate(self) -> None:
        """Require a real pair and identifiers safe for storage and URLs."""

        for value in (
            self.assignment_id,
            self.experiment_id,
            self.pair_id,
            self.case_id,
            self.reviewer_id,
            self.sample_a_candidate_id,
            self.sample_b_candidate_id,
        ):
            validate_identifier(value)
        if self.sample_a_candidate_id == self.sample_b_candidate_id:
            raise EvaluationPolicyError("Pairwise assignment requires two candidates")
        if not math.isfinite(self.created_at) or self.created_at < 0:
            raise EvaluationPolicyError("Assignment creation time is invalid")

    def public_payload(self) -> JsonObject:
        """Return the blind assignment without candidate or reviewer identity."""

        return {
            "assignment_id": self.assignment_id,
            "experiment_id": self.experiment_id,
            "case_id": self.case_id,
            "samples": ["sample_a", "sample_b"],
        }

    def to_json(self) -> JsonObject:
        """Return the private registry form containing candidate bindings."""

        return {
            "assignment_id": self.assignment_id,
            "experiment_id": self.experiment_id,
            "pair_id": self.pair_id,
            "case_id": self.case_id,
            "reviewer_id": self.reviewer_id,
            "sample_a_candidate_id": self.sample_a_candidate_id,
            "sample_b_candidate_id": self.sample_b_candidate_id,
            "created_at": self.created_at,
        }


def balance_assignment_order(
    first_candidate_id: str,
    second_candidate_id: str,
    *,
    experiment_checksum_value: str,
    reviewer_id: str,
    pair_id: str,
) -> tuple[str, str]:
    """Choose blind order deterministically and approximately evenly."""

    for value in (first_candidate_id, second_candidate_id, reviewer_id, pair_id):
        validate_identifier(value)
    if first_candidate_id == second_candidate_id:
        raise EvaluationPolicyError("Cannot balance a candidate against itself")
    if not _SHA256.fullmatch(experiment_checksum_value):
        raise EvaluationPolicyError("Experiment checksum is invalid")
    digest = hashlib.sha256(
        f"{experiment_checksum_value}:{reviewer_id}:{pair_id}".encode()
    ).digest()
    return (
        (first_candidate_id, second_candidate_id)
        if digest[0] % 2 == 0
        else (second_candidate_id, first_candidate_id)
    )


@dataclass(frozen=True, slots=True)
class PairwiseRating:
    """One final consented blind rating; synthetic evidence stays labelled."""

    rating_id: str
    assignment_id: str
    reviewer_id: str
    source: RatingSource
    reviewer_region: str | None
    consented: bool
    preference: PairwisePreference
    sample_a_scores: RubricScores
    sample_b_scores: RubricScores
    note: str | None
    submitted_at: float

    def validate(self) -> None:
        """Validate consent, population labelling, rubric, and bounded notes."""

        for value in (self.rating_id, self.assignment_id, self.reviewer_id):
            validate_identifier(value)
        if not self.consented:
            raise EvaluationPolicyError("Rating submission requires reviewer consent")
        if self.source is RatingSource.NATIVE_HUMAN and self.reviewer_region not in {
            "north",
            "central",
            "south",
            "mixed",
            "diaspora",
            "undisclosed",
        }:
            raise EvaluationPolicyError("Native reviewer region is invalid")
        if self.source is RatingSource.SYNTHETIC and self.reviewer_region is not None:
            raise EvaluationPolicyError("Synthetic ratings cannot claim a reviewer region")
        self.sample_a_scores.validate()
        self.sample_b_scores.validate()
        if self.note is not None:
            normalized = self.note.strip()
            if not normalized or len(normalized) > 500:
                raise EvaluationPolicyError("Rating note must contain 1 to 500 characters")
        if not math.isfinite(self.submitted_at) or self.submitted_at < 0:
            raise EvaluationPolicyError("Rating submission time is invalid")

    @property
    def claim_eligible(self) -> bool:
        """Return whether this rating belongs to the preregistered native population."""

        return self.source is RatingSource.NATIVE_HUMAN and self.consented

    def to_json(self) -> JsonObject:
        """Return the immutable minimal rating record."""

        return {
            "rating_id": self.rating_id,
            "assignment_id": self.assignment_id,
            "reviewer_id": self.reviewer_id,
            "source": self.source.value,
            "reviewer_region": self.reviewer_region,
            "consented": self.consented,
            "preference": self.preference.value,
            "sample_a_scores": self.sample_a_scores.to_json(),
            "sample_b_scores": self.sample_b_scores.to_json(),
            "note": self.note.strip() if self.note is not None else None,
            "submitted_at": self.submitted_at,
        }


def json_checksum(payload: JsonObject) -> str:
    """Hash any finite evaluation record payload for append-only persistence."""

    return hashlib.sha256(canonical_json(cast(JsonValue, payload)).encode("utf-8")).hexdigest()
