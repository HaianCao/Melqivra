"""Deterministic, claim-bounded JSON and Markdown reporting for S10 studies."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
from typing import cast

from agent_music.domain import JsonObject, UserId
from agent_music.evaluation import ExperimentArm, RatingSource, RubricScores
from agent_music.evaluation_repository import (
    EvaluationReportRecord,
    EvaluationRepository,
    create_report_record,
)
from agent_music.evaluation_statistics import (
    ArmObservation,
    CandidateScore,
    ConfidenceInterval,
    PreferenceSummary,
    RepairComparison,
    compare_repair_arms,
    fleiss_kappa,
    rank_candidates,
    summarize_preferences,
)


def build_evaluation_report(
    repository: EvaluationRepository,
    *,
    owner_id: UserId,
    experiment_id: str,
    report_id: str,
    created_at: float,
) -> EvaluationReportRecord:
    """Rebuild one report solely from immutable registered evidence."""

    spec = repository.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
    candidates = repository.list_candidates(owner_id=owner_id, experiment_id=experiment_id)
    assignments = repository.list_assignments(owner_id=owner_id, experiment_id=experiment_id)
    ratings = repository.list_ratings(owner_id=owner_id, experiment_id=experiment_id)
    metrics = repository.list_metrics(owner_id=owner_id, experiment_id=experiment_id)

    ratings_by_assignment = {rating.assignment_id: rating for rating in ratings}
    rubric_by_candidate: dict[str, list[tuple[RubricScores, RatingSource]]] = defaultdict(list)
    for assignment in assignments:
        rating = ratings_by_assignment.get(assignment.assignment_id)
        if rating is None:
            continue
        rubric_by_candidate[assignment.sample_a_candidate_id].append(
            (rating.sample_a_scores, rating.source)
        )
        rubric_by_candidate[assignment.sample_b_candidate_id].append(
            (rating.sample_b_scores, rating.source)
        )

    metric_values: dict[str, dict[str, float]] = defaultdict(dict)
    repair_observations: list[ArmObservation] = []
    failure_modes: Counter[str] = Counter()
    for metric in metrics:
        if metric.metric_type == "technical_audio":
            value = _optional_number(metric.payload, "technical_quality_score")
            if value is not None:
                metric_values[metric.candidate_id]["technical"] = value
            if metric.payload.get("alignment_eligible") is False:
                failure_modes["alignment_below_threshold"] += 1
            clipping = _optional_number(metric.payload, "clipping_ratio")
            if clipping is not None and clipping > 0.001:
                failure_modes["clipping_ratio_above_0_001"] += 1
        elif metric.metric_type == "prosody_critic":
            value = _optional_number(metric.payload, "score")
            if value is not None:
                metric_values[metric.candidate_id]["prosody"] = value
            raw_codes = metric.payload.get("issue_codes")
            if isinstance(raw_codes, list):
                for raw_code in raw_codes:
                    if isinstance(raw_code, str) and raw_code:
                        failure_modes[f"prosody:{raw_code}"] += 1
        elif metric.metric_type == "repair_observation":
            candidate = next(
                (item for item in candidates if item.candidate_id == metric.candidate_id),
                None,
            )
            if candidate is None:
                continue
            repair_observations.append(
                ArmObservation(
                    case_id=candidate.case_id,
                    arm=candidate.arm,
                    quality_score=_required_number(metric.payload, "quality_score"),
                    processing_seconds=_required_number(metric.payload, "processing_seconds"),
                    source_preservation=_required_number(metric.payload, "source_preservation"),
                )
            )

    rankings = rank_candidates(
        tuple(
            (
                candidate.candidate_id,
                metric_values[candidate.candidate_id].get("technical", 0.0),
                metric_values[candidate.candidate_id].get("prosody", 0.0),
                tuple(rubric_by_candidate[candidate.candidate_id]),
            )
            for candidate in candidates
        ),
        minimum_native_ratings=spec.minimum_native_ratings_per_pair,
    )

    pairs: dict[tuple[str, str], list[str]] = defaultdict(list)
    for assignment in assignments:
        pair_key = tuple(
            sorted((assignment.sample_a_candidate_id, assignment.sample_b_candidate_id))
        )
        pairs[cast(tuple[str, str], pair_key)].append(assignment.assignment_id)
    pair_summaries = tuple(
        summarize_preferences(
            assignments,
            ratings,
            first_candidate_id=pair[0],
            second_candidate_id=pair[1],
            minimum_native_ratings=spec.minimum_native_ratings_per_pair,
            confidence_level=spec.confidence_level,
        )
        for pair in sorted(pairs)
    )
    eligible_native_ratings = sum(rating.claim_eligible for rating in ratings)
    excluded_ratings = len(ratings) - eligible_native_ratings
    all_pairs_eligible = bool(pair_summaries) and all(
        item.claim_eligible for item in pair_summaries
    )
    claim_eligible = all_pairs_eligible and eligible_native_ratings > 0

    group_counts = tuple(
        (summary.first_wins, summary.second_wins, summary.ties)
        for summary in pair_summaries
        if summary.eligible_ratings >= 2
    )
    overall_kappa = None
    if group_counts and len({sum(group) for group in group_counts}) == 1:
        overall_kappa = fleiss_kappa(group_counts)

    repair_comparison = None
    observed_arms = {item.arm for item in repair_observations}
    required_arms = {
        ExperimentArm.NO_REPAIR,
        ExperimentArm.FOCUSED_REPAIR,
        ExperimentArm.REGENERATE_ALL,
    }
    if required_arms.issubset(observed_arms):
        repair_comparison = compare_repair_arms(
            repair_observations,
            confidence_level=spec.confidence_level,
        )

    payload: JsonObject = {
        "schema_version": 1,
        "experiment": spec.payload(),
        "population": spec.population,
        "confidence_level": spec.confidence_level,
        "interval_methods": ["wilson_score", "normal_mean_interval"],
        "minimum_native_ratings_per_pair": spec.minimum_native_ratings_per_pair,
        "candidate_count": len(candidates),
        "assignment_count": len(assignments),
        "submitted_rating_count": len(ratings),
        "eligible_native_rating_count": eligible_native_ratings,
        "excluded_rating_count": excluded_ratings,
        "claim_eligible": claim_eligible,
        "claim_boundary": (
            "Eligible for the preregistered native-speaker population only."
            if claim_eligible
            else "Insufficient authorized native-speaker evidence; no Vietnamese quality claim."
        ),
        "overall_fleiss_kappa": overall_kappa,
        "pairwise": [_preference_json(item) for item in pair_summaries],
        "candidate_ranking": [_candidate_json(item) for item in rankings],
        "repair_comparison": (
            _repair_json(repair_comparison) if repair_comparison is not None else None
        ),
        "failure_modes": dict(sorted(failure_modes.items())),
    }
    markdown = render_evaluation_markdown(payload)
    return create_report_record(
        report_id=report_id,
        experiment_id=experiment_id,
        population=spec.population,
        payload=payload,
        markdown=markdown,
        created_at=created_at,
    )


def render_evaluation_markdown(payload: JsonObject) -> str:
    """Render stable Markdown from a validated report payload."""

    experiment = _object(payload, "experiment")
    lines = [
        f"# Evaluation report: {_text(experiment, 'experiment_id')}",
        "",
        f"- Population: {_text(payload, 'population')}",
        f"- Confidence level: {_required_number(payload, 'confidence_level'):.3f}",
        f"- Native ratings included: {_required_integer(payload, 'eligible_native_rating_count')}",
        "- Ratings excluded from native claims: "
        f"{_required_integer(payload, 'excluded_rating_count')}",
        f"- Claim eligible: {'yes' if payload.get('claim_eligible') is True else 'no'}",
        f"- Claim boundary: {_text(payload, 'claim_boundary')}",
        "",
        "## Candidate ranking",
        "",
        "| Rank | Candidate | Score | Native ratings | Claim eligible |",
        "| ---: | --- | ---: | ---: | :---: |",
    ]
    raw_rankings = payload.get("candidate_ranking")
    if isinstance(raw_rankings, list):
        for index, raw in enumerate(raw_rankings, start=1):
            if not isinstance(raw, dict):
                continue
            item = raw
            lines.append(
                "| "
                f"{index} | {_text(item, 'candidate_id')} | "
                f"{_required_number(item, 'score'):.2f} | "
                f"{_required_integer(item, 'native_rating_count')} | "
                f"{'yes' if item.get('claim_eligible') is True else 'no'} |"
            )
    lines.extend(["", "## Pairwise confidence", ""])
    raw_pairs = payload.get("pairwise")
    if not isinstance(raw_pairs, list) or not raw_pairs:
        lines.append("No completed pairwise comparison is registered.")
    else:
        for raw in raw_pairs:
            if not isinstance(raw, dict):
                continue
            item = raw
            interval = item.get("first_preference_interval")
            interval_text = "unavailable"
            if isinstance(interval, dict):
                interval_payload = interval
                interval_text = (
                    f"{_required_number(interval_payload, 'estimate'):.3f} "
                    f"[{_required_number(interval_payload, 'lower'):.3f}, "
                    f"{_required_number(interval_payload, 'upper'):.3f}] "
                    f"({_text(interval_payload, 'method')})"
                )
            lines.append(
                f"- {_text(item, 'first_candidate_id')} vs "
                f"{_text(item, 'second_candidate_id')}: {interval_text}; "
                f"eligible ratings {_required_integer(item, 'eligible_ratings')}."
            )
    lines.extend(["", "## Failure modes", ""])
    failures = payload.get("failure_modes")
    if not isinstance(failures, dict) or not failures:
        lines.append("No registered technical or prosody failure mode was counted.")
    else:
        for code, count in sorted(failures.items()):
            if isinstance(count, int) and not isinstance(count, bool):
                lines.append(f"- {code}: {count}")
    return "\n".join(lines) + "\n"


def _candidate_json(item: CandidateScore) -> JsonObject:
    return {
        "candidate_id": item.candidate_id,
        "score": item.score,
        "native_rubric_mean": item.native_rubric_mean,
        "preview_rubric_mean": item.preview_rubric_mean,
        "technical_quality": item.technical_quality,
        "prosody_quality": item.prosody_quality,
        "native_rating_count": item.native_rating_count,
        "claim_eligible": item.claim_eligible,
    }


def _preference_json(item: PreferenceSummary) -> JsonObject:
    return {
        "first_candidate_id": item.first_candidate_id,
        "second_candidate_id": item.second_candidate_id,
        "first_wins": item.first_wins,
        "second_wins": item.second_wins,
        "ties": item.ties,
        "eligible_ratings": item.eligible_ratings,
        "excluded_ratings": item.excluded_ratings,
        "first_preference_interval": (
            _interval_json(item.first_preference_interval)
            if item.first_preference_interval is not None
            else None
        ),
        "agreement_percent": item.agreement_percent,
        "fleiss_kappa": item.fleiss_kappa,
        "claim_eligible": item.claim_eligible,
    }


def _repair_json(item: RepairComparison) -> JsonObject:
    return {
        "arms": [
            {
                "arm": summary.arm.value,
                "quality": _interval_json(summary.quality),
                "mean_processing_seconds": summary.mean_processing_seconds,
                "mean_source_preservation": summary.mean_source_preservation,
            }
            for summary in item.arms
        ],
        "focused_minus_no_repair": (
            _interval_json(item.focused_minus_no_repair)
            if item.focused_minus_no_repair is not None
            else None
        ),
        "focused_minus_regenerate_all": (
            _interval_json(item.focused_minus_regenerate_all)
            if item.focused_minus_regenerate_all is not None
            else None
        ),
    }


def _interval_json(item: ConfidenceInterval) -> JsonObject:
    return cast(JsonObject, asdict(item))


def _optional_number(payload: JsonObject, name: str) -> float | None:
    value = payload.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Report metric {name} must be numeric")
    return float(value)


def _required_number(payload: JsonObject, name: str) -> float:
    value = _optional_number(payload, name)
    if value is None:
        raise ValueError(f"Report field {name} is required")
    return value


def _required_integer(payload: JsonObject, name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Report field {name} must be an integer")
    return value


def _text(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str):
        raise ValueError(f"Report field {name} must be text")
    return value


def _object(payload: JsonObject, name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"Report field {name} must be an object")
    return value
