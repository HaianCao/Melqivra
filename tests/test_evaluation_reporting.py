"""Deterministic claim-bounded S10 evaluation report tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_music.domain import ProjectId, UserId
from agent_music.evaluation import (
    EvaluationCandidate,
    ExperimentArm,
    PairwiseAssignment,
    PairwisePreference,
    PairwiseRating,
    RatingSource,
    RubricScores,
    balance_assignment_order,
    preregister_experiment,
)
from agent_music.evaluation_benchmark import load_vietnamese_benchmark
from agent_music.evaluation_reporting import build_evaluation_report
from agent_music.evaluation_repository import (
    SqliteEvaluationRepository,
    create_metric_record,
)
from agent_music.project_repository import SqliteProjectRepository


class EvaluationReportingTests(unittest.TestCase):
    def test_report_is_reproducible_and_separates_native_from_synthetic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path = Path(temporary) / "report.db"
            projects = SqliteProjectRepository(database_path)
            owner = UserId("report_owner")
            projects.create_project(
                owner_id=owner,
                title="Report",
                project_id=ProjectId("prj_report"),
                created_at=1.0,
            )
            projects.close()
            repository = SqliteEvaluationRepository(database_path)
            try:
                dataset = load_vietnamese_benchmark()
                spec = preregister_experiment(
                    experiment_id="exp_report",
                    dataset_id=dataset.dataset_id,
                    dataset_checksum=dataset.checksum,
                    subset="evaluation",
                    arms=(
                        ExperimentArm.NO_REPAIR,
                        ExperimentArm.FOCUSED_REPAIR,
                        ExperimentArm.REGENERATE_ALL,
                    ),
                    hypothesis="Focused repair improves quality while preserving context.",
                    primary_outcome="overall_preference",
                    population="consenting adult native Vietnamese speakers",
                    confidence_level=0.95,
                    minimum_native_ratings_per_pair=3,
                    random_seed=10,
                    created_at=2.0,
                )
                repository.create_experiment(owner_id=owner, spec=spec)
                candidates = _register_candidates(repository, owner, spec.checksum)
                _record_metrics(repository, owner, candidates)
                _record_ratings(repository, owner, spec.checksum, candidates)

                first = build_evaluation_report(
                    repository,
                    owner_id=owner,
                    experiment_id=spec.experiment_id,
                    report_id="report_registered",
                    created_at=20.0,
                )
                second = build_evaluation_report(
                    repository,
                    owner_id=owner,
                    experiment_id=spec.experiment_id,
                    report_id="report_registered",
                    created_at=20.0,
                )
                self.assertEqual(first, second)
                self.assertTrue(first.payload["claim_eligible"])
                self.assertEqual(first.payload["eligible_native_rating_count"], 3)
                self.assertEqual(first.payload["excluded_rating_count"], 1)
                self.assertIsNotNone(first.payload["repair_comparison"])
                self.assertIn("Claim eligible: yes", first.markdown)
                self.assertIn("Candidate ranking", first.markdown)
                repository.publish_report(owner_id=owner, report=first)
                self.assertEqual(
                    repository.publish_report(owner_id=owner, report=second),
                    first,
                )
            finally:
                repository.close()


def _register_candidates(
    repository: SqliteEvaluationRepository,
    owner: UserId,
    experiment_checksum: str,
) -> tuple[EvaluationCandidate, ...]:
    candidates = tuple(
        EvaluationCandidate(
            candidate_id=f"candidate_{arm.value}",
            experiment_id="exp_report",
            experiment_checksum=experiment_checksum,
            case_id="s10_vi_097",
            arm=arm,
            project_id="prj_report",
            take_id=f"take_{arm.value}",
            audio_artifact_id=f"artifact_{arm.value}",
            audio_sha256=character * 64,
            manifest_sha256={"a": "d", "b": "e", "c": "f"}[character] * 64,
            created_at=3.0,
        )
        for arm, character in (
            (ExperimentArm.NO_REPAIR, "a"),
            (ExperimentArm.FOCUSED_REPAIR, "b"),
            (ExperimentArm.REGENERATE_ALL, "c"),
        )
    )
    for candidate in candidates:
        repository.register_candidate(owner_id=owner, candidate=candidate)
    return candidates


def _record_metrics(
    repository: SqliteEvaluationRepository,
    owner: UserId,
    candidates: tuple[EvaluationCandidate, ...],
) -> None:
    quality = {
        ExperimentArm.NO_REPAIR: (62.0, 0.0, 1.0),
        ExperimentArm.FOCUSED_REPAIR: (84.0, 2.0, 0.99),
        ExperimentArm.REGENERATE_ALL: (76.0, 8.0, 0.0),
    }
    for index, candidate in enumerate(candidates):
        score, processing, preservation = quality[candidate.arm]
        repository.record_metric(
            owner_id=owner,
            record=create_metric_record(
                metric_id=f"metric_technical_{index}",
                experiment_id="exp_report",
                candidate_id=candidate.candidate_id,
                metric_type="technical_audio",
                payload={
                    "technical_quality_score": score,
                    "alignment_eligible": candidate.arm is not ExperimentArm.NO_REPAIR,
                    "clipping_ratio": 0.0,
                },
                created_at=4.0,
            ),
        )
        repository.record_metric(
            owner_id=owner,
            record=create_metric_record(
                metric_id=f"metric_repair_{index}",
                experiment_id="exp_report",
                candidate_id=candidate.candidate_id,
                metric_type="repair_observation",
                payload={
                    "quality_score": score,
                    "processing_seconds": processing,
                    "source_preservation": preservation,
                },
                created_at=5.0,
            ),
        )


def _record_ratings(
    repository: SqliteEvaluationRepository,
    owner: UserId,
    experiment_checksum: str,
    candidates: tuple[EvaluationCandidate, ...],
) -> None:
    focus = next(item for item in candidates if item.arm is ExperimentArm.FOCUSED_REPAIR)
    regenerate = next(item for item in candidates if item.arm is ExperimentArm.REGENERATE_ALL)
    sources = (
        RatingSource.NATIVE_HUMAN,
        RatingSource.NATIVE_HUMAN,
        RatingSource.NATIVE_HUMAN,
        RatingSource.SYNTHETIC,
    )
    for index, source in enumerate(sources):
        reviewer_id = f"report_reviewer_{index}"
        order = balance_assignment_order(
            focus.candidate_id,
            regenerate.candidate_id,
            experiment_checksum_value=experiment_checksum,
            reviewer_id=reviewer_id,
            pair_id="pair_report",
        )
        assignment = PairwiseAssignment(
            assignment_id=f"report_assignment_{index}",
            experiment_id="exp_report",
            pair_id="pair_report",
            case_id=focus.case_id,
            reviewer_id=reviewer_id,
            sample_a_candidate_id=order[0],
            sample_b_candidate_id=order[1],
            created_at=10.0 + index,
        )
        repository.create_assignment(owner_id=owner, assignment=assignment)
        prefers_a = assignment.sample_a_candidate_id == focus.candidate_id
        repository.submit_rating(
            owner_id=owner,
            rating=PairwiseRating(
                rating_id=f"report_rating_{index}",
                assignment_id=assignment.assignment_id,
                reviewer_id=reviewer_id,
                source=source,
                reviewer_region="north" if source is RatingSource.NATIVE_HUMAN else None,
                consented=True,
                preference=(
                    PairwisePreference.SAMPLE_A if prefers_a else PairwisePreference.SAMPLE_B
                ),
                sample_a_scores=(
                    RubricScores(5, 4, 4, 5, 4) if prefers_a else RubricScores(3, 3, 3, 3, 3)
                ),
                sample_b_scores=(
                    RubricScores(3, 3, 3, 3, 3) if prefers_a else RubricScores(5, 4, 4, 5, 4)
                ),
                note=None,
                submitted_at=15.0 + index,
            ),
        )


if __name__ == "__main__":
    unittest.main()
