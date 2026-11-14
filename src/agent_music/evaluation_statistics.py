"""Deterministic statistics and evidence-bounded S10 candidate ranking."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from statistics import NormalDist

from agent_music.evaluation import (
    EvaluationPolicyError,
    ExperimentArm,
    PairwiseAssignment,
    PairwisePreference,
    PairwiseRating,
    RatingSource,
    RubricScores,
)


@dataclass(frozen=True, slots=True)
class ConfidenceInterval:
    """One explicit estimate and normal-approximation confidence interval."""

    estimate: float
    lower: float
    upper: float
    confidence_level: float
    sample_size: int
    method: str


@dataclass(frozen=True, slots=True)
class PreferenceSummary:
    """Native-population blind preference and agreement for one candidate pair."""

    first_candidate_id: str
    second_candidate_id: str
    first_wins: int
    second_wins: int
    ties: int
    eligible_ratings: int
    excluded_ratings: int
    first_preference_interval: ConfidenceInterval | None
    agreement_percent: float | None
    fleiss_kappa: float | None
    claim_eligible: bool


@dataclass(frozen=True, slots=True)
class CandidateScore:
    """One ranked candidate with transparent component scores."""

    candidate_id: str
    score: float
    native_rubric_mean: float | None
    preview_rubric_mean: float | None
    technical_quality: float
    prosody_quality: float
    native_rating_count: int
    claim_eligible: bool


@dataclass(frozen=True, slots=True)
class ArmObservation:
    """One case-level result for a preregistered repair-loop arm."""

    case_id: str
    arm: ExperimentArm
    quality_score: float
    processing_seconds: float
    source_preservation: float


@dataclass(frozen=True, slots=True)
class RepairArmSummary:
    """Aggregate quality, cost, and preservation for one experiment arm."""

    arm: ExperimentArm
    quality: ConfidenceInterval
    mean_processing_seconds: float
    mean_source_preservation: float


@dataclass(frozen=True, slots=True)
class RepairComparison:
    """Preregistered focused-repair comparison against no repair and regeneration."""

    arms: tuple[RepairArmSummary, ...]
    focused_minus_no_repair: ConfidenceInterval | None
    focused_minus_regenerate_all: ConfidenceInterval | None


def mean_interval(
    values: tuple[float, ...] | list[float],
    *,
    confidence_level: float = 0.95,
) -> ConfidenceInterval:
    """Return a deterministic two-sided normal interval with its method labelled."""

    _validate_confidence(confidence_level)
    if not values:
        raise EvaluationPolicyError("A confidence interval requires at least one value")
    _finite(values, "interval values")
    estimate = statistics.fmean(values)
    if len(values) == 1:
        return ConfidenceInterval(
            estimate,
            estimate,
            estimate,
            confidence_level,
            1,
            "single_observation_no_variance",
        )
    standard_error = statistics.stdev(values) / math.sqrt(len(values))
    margin = _z(confidence_level) * standard_error
    return ConfidenceInterval(
        estimate,
        estimate - margin,
        estimate + margin,
        confidence_level,
        len(values),
        "normal_mean_interval",
    )


def mean_difference_interval(
    first: tuple[float, ...] | list[float],
    second: tuple[float, ...] | list[float],
    *,
    confidence_level: float = 0.95,
) -> ConfidenceInterval:
    """Return an independent-sample mean-difference interval."""

    _validate_confidence(confidence_level)
    if not first or not second:
        raise EvaluationPolicyError("A difference interval requires both samples")
    _finite(first, "first difference sample")
    _finite(second, "second difference sample")
    estimate = statistics.fmean(first) - statistics.fmean(second)
    first_variance = statistics.variance(first) if len(first) > 1 else 0.0
    second_variance = statistics.variance(second) if len(second) > 1 else 0.0
    standard_error = math.sqrt(first_variance / len(first) + second_variance / len(second))
    margin = _z(confidence_level) * standard_error
    return ConfidenceInterval(
        estimate,
        estimate - margin,
        estimate + margin,
        confidence_level,
        len(first) + len(second),
        "independent_normal_mean_difference",
    )


def wilson_interval(
    successes: int,
    total: int,
    *,
    confidence_level: float = 0.95,
) -> ConfidenceInterval:
    """Return a bounded Wilson score interval for a binary preference rate."""

    _validate_confidence(confidence_level)
    if total < 1 or not 0 <= successes <= total:
        raise EvaluationPolicyError("Wilson interval counts are invalid")
    z = _z(confidence_level)
    proportion = successes / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    half = (
        z
        * math.sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total))
        / denominator
    )
    return ConfidenceInterval(
        proportion,
        max(0.0, center - half),
        min(1.0, center + half),
        confidence_level,
        total,
        "wilson_score",
    )


def summarize_preferences(
    assignments: tuple[PairwiseAssignment, ...] | list[PairwiseAssignment],
    ratings: tuple[PairwiseRating, ...] | list[PairwiseRating],
    *,
    first_candidate_id: str,
    second_candidate_id: str,
    minimum_native_ratings: int,
    confidence_level: float = 0.95,
) -> PreferenceSummary:
    """Aggregate blind ratings while excluding synthetic and non-native evidence."""

    if minimum_native_ratings < 2:
        raise EvaluationPolicyError("Minimum native ratings must be at least two")
    assignment_by_id = {assignment.assignment_id: assignment for assignment in assignments}
    if len(assignment_by_id) != len(assignments):
        raise EvaluationPolicyError("Assignment identifiers must be unique")
    eligible: list[tuple[str, PairwisePreference]] = []
    excluded = 0
    seen_reviewers: set[str] = set()
    for rating in ratings:
        rating.validate()
        assignment = assignment_by_id.get(rating.assignment_id)
        if assignment is None or assignment.reviewer_id != rating.reviewer_id:
            raise EvaluationPolicyError("Rating does not match its blind assignment")
        pair = {assignment.sample_a_candidate_id, assignment.sample_b_candidate_id}
        if pair != {first_candidate_id, second_candidate_id}:
            continue
        if rating.reviewer_id in seen_reviewers:
            raise EvaluationPolicyError("Reviewer submitted more than one rating for the pair")
        seen_reviewers.add(rating.reviewer_id)
        if not rating.claim_eligible:
            excluded += 1
            continue
        if rating.preference is PairwisePreference.TIE:
            eligible.append(("tie", rating.preference))
        else:
            selected = (
                assignment.sample_a_candidate_id
                if rating.preference is PairwisePreference.SAMPLE_A
                else assignment.sample_b_candidate_id
            )
            eligible.append((selected, rating.preference))
    first_wins = sum(selected == first_candidate_id for selected, _ in eligible)
    second_wins = sum(selected == second_candidate_id for selected, _ in eligible)
    ties = sum(selected == "tie" for selected, _ in eligible)
    decisive = first_wins + second_wins
    interval = (
        wilson_interval(first_wins, decisive, confidence_level=confidence_level)
        if decisive
        else None
    )
    agreement = None
    kappa = None
    if len(eligible) >= 2:
        counts = (first_wins, second_wins, ties)
        agreement = max(counts) / len(eligible) * 100
        kappa = fleiss_kappa((counts,))
    return PreferenceSummary(
        first_candidate_id=first_candidate_id,
        second_candidate_id=second_candidate_id,
        first_wins=first_wins,
        second_wins=second_wins,
        ties=ties,
        eligible_ratings=len(eligible),
        excluded_ratings=excluded,
        first_preference_interval=interval,
        agreement_percent=agreement,
        fleiss_kappa=kappa,
        claim_eligible=len(eligible) >= minimum_native_ratings,
    )


def fleiss_kappa(groups: tuple[tuple[int, int, int], ...]) -> float | None:
    """Return Fleiss' kappa for A/B/tie counts with equal raters per group."""

    if not groups:
        return None
    rater_counts = {sum(group) for group in groups}
    if len(rater_counts) != 1:
        raise EvaluationPolicyError("Fleiss kappa groups need equal reviewer counts")
    reviewers = next(iter(rater_counts))
    if reviewers < 2:
        return None
    category_totals = [sum(group[index] for group in groups) for index in range(3)]
    total_ratings = len(groups) * reviewers
    category_proportions = [total / total_ratings for total in category_totals]
    expected = sum(value * value for value in category_proportions)
    observed_by_group = [
        (sum(count * count for count in group) - reviewers) / (reviewers * (reviewers - 1))
        for group in groups
    ]
    observed = statistics.fmean(observed_by_group)
    if math.isclose(expected, 1.0):
        return 1.0 if math.isclose(observed, 1.0) else None
    return (observed - expected) / (1 - expected)


def rank_candidates(
    entries: tuple[tuple[str, float, float, tuple[tuple[RubricScores, RatingSource], ...]], ...],
    *,
    minimum_native_ratings: int,
) -> tuple[CandidateScore, ...]:
    """Rank candidates while making synthetic-only results ineligible for claims."""

    ranked: list[CandidateScore] = []
    for candidate_id, technical_quality, prosody_quality, ratings in entries:
        if not 0 <= technical_quality <= 100 or not 0 <= prosody_quality <= 100:
            raise EvaluationPolicyError("Candidate component scores must be between 0 and 100")
        native_scores = [
            rubric.mean() * 20 for rubric, source in ratings if source is RatingSource.NATIVE_HUMAN
        ]
        preview_scores = [rubric.mean() * 20 for rubric, _ in ratings]
        native_mean = statistics.fmean(native_scores) if native_scores else None
        preview_mean = statistics.fmean(preview_scores) if preview_scores else None
        rubric_mean = native_mean if native_mean is not None else preview_mean
        score = (
            0.6 * rubric_mean + 0.25 * technical_quality + 0.15 * prosody_quality
            if rubric_mean is not None
            else 0.625 * technical_quality + 0.375 * prosody_quality
        )
        ranked.append(
            CandidateScore(
                candidate_id=candidate_id,
                score=score,
                native_rubric_mean=native_mean,
                preview_rubric_mean=preview_mean,
                technical_quality=technical_quality,
                prosody_quality=prosody_quality,
                native_rating_count=len(native_scores),
                claim_eligible=len(native_scores) >= minimum_native_ratings,
            )
        )
    return tuple(sorted(ranked, key=lambda item: (-item.score, item.candidate_id)))


def compare_repair_arms(
    observations: tuple[ArmObservation, ...] | list[ArmObservation],
    *,
    confidence_level: float = 0.95,
) -> RepairComparison:
    """Compare preregistered no-repair, focused-repair, and regeneration arms."""

    required = {
        ExperimentArm.NO_REPAIR,
        ExperimentArm.FOCUSED_REPAIR,
        ExperimentArm.REGENERATE_ALL,
    }
    grouped: dict[ExperimentArm, list[ArmObservation]] = {}
    for observation in observations:
        if not 0 <= observation.quality_score <= 100:
            raise EvaluationPolicyError("Repair quality score must be between 0 and 100")
        if observation.processing_seconds < 0 or not math.isfinite(observation.processing_seconds):
            raise EvaluationPolicyError("Repair processing time is invalid")
        if not 0 <= observation.source_preservation <= 1:
            raise EvaluationPolicyError("Source preservation must be between 0 and 1")
        grouped.setdefault(observation.arm, []).append(observation)
    if not required.issubset(grouped):
        raise EvaluationPolicyError("Repair comparison is missing a required arm")
    summaries = tuple(
        RepairArmSummary(
            arm=arm,
            quality=mean_interval(
                [item.quality_score for item in grouped[arm]],
                confidence_level=confidence_level,
            ),
            mean_processing_seconds=statistics.fmean(
                item.processing_seconds for item in grouped[arm]
            ),
            mean_source_preservation=statistics.fmean(
                item.source_preservation for item in grouped[arm]
            ),
        )
        for arm in sorted(grouped, key=lambda item: item.value)
    )
    focused = [item.quality_score for item in grouped[ExperimentArm.FOCUSED_REPAIR]]
    no_repair = [item.quality_score for item in grouped[ExperimentArm.NO_REPAIR]]
    regenerate = [item.quality_score for item in grouped[ExperimentArm.REGENERATE_ALL]]
    return RepairComparison(
        arms=summaries,
        focused_minus_no_repair=mean_difference_interval(
            focused,
            no_repair,
            confidence_level=confidence_level,
        ),
        focused_minus_regenerate_all=mean_difference_interval(
            focused,
            regenerate,
            confidence_level=confidence_level,
        ),
    )


def _validate_confidence(value: float) -> None:
    if not 0.8 <= value <= 0.999:
        raise EvaluationPolicyError("Confidence level must be between 0.8 and 0.999")


def _z(confidence_level: float) -> float:
    return NormalDist().inv_cdf(0.5 + confidence_level / 2)


def _finite(values: tuple[float, ...] | list[float], label: str) -> None:
    if any(not math.isfinite(value) for value in values):
        raise EvaluationPolicyError(f"{label} must be finite")
