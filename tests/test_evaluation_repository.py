"""SQLite evaluation authority immutability, replay, and tenant-isolation tests."""

from __future__ import annotations

import sqlite3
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
from agent_music.evaluation_repository import (
    ImmutableEvaluationConflictError,
    SqliteEvaluationRepository,
    create_metric_record,
    create_report_record,
)
from agent_music.project_repository import SqliteProjectRepository


class SqliteEvaluationRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary.name) / "evaluation.db"
        projects = SqliteProjectRepository(self.database_path)
        projects.create_project(
            owner_id=UserId("alice"),
            title="Evaluation",
            project_id=ProjectId("prj_eval_alice"),
            created_at=1.0,
        )
        projects.create_project(
            owner_id=UserId("bob"),
            title="Private evaluation",
            project_id=ProjectId("prj_eval_bob"),
            created_at=1.0,
        )
        projects.close()
        self.repository = SqliteEvaluationRepository(self.database_path)
        self.alice = UserId("alice")
        self.bob = UserId("bob")
        dataset = load_vietnamese_benchmark()
        self.spec = preregister_experiment(
            experiment_id="exp_eval",
            dataset_id=dataset.dataset_id,
            dataset_checksum=dataset.checksum,
            subset="evaluation",
            arms=(ExperimentArm.FOCUSED_REPAIR, ExperimentArm.REGENERATE_ALL),
            hypothesis="Focused repair is preferred while preserving surrounding audio.",
            primary_outcome="overall_preference",
            population="consenting adult native Vietnamese speakers",
            confidence_level=0.95,
            minimum_native_ratings_per_pair=3,
            random_seed=10,
            created_at=2.0,
        )

    def tearDown(self) -> None:
        self.repository.close()
        self.temporary.cleanup()

    def test_full_evidence_path_replays_exactly_and_survives_restart(self) -> None:
        self.assertEqual(
            self.repository.create_experiment(owner_id=self.alice, spec=self.spec),
            self.spec,
        )
        self.assertEqual(
            self.repository.create_experiment(owner_id=self.alice, spec=self.spec),
            self.spec,
        )
        candidates = self._register_pair()
        assignment = self._assignment(candidates)
        self.repository.create_assignment(owner_id=self.alice, assignment=assignment)
        rating = self._rating(assignment)
        self.repository.submit_rating(owner_id=self.alice, rating=rating)
        self.assertEqual(
            self.repository.submit_rating(owner_id=self.alice, rating=rating),
            rating,
        )

        metric = create_metric_record(
            metric_id="metric_one",
            experiment_id=self.spec.experiment_id,
            candidate_id=candidates[0].candidate_id,
            metric_type="technical_audio",
            payload={"technical_quality_score": 97.5, "alignment_eligible": True},
            created_at=5.0,
        )
        self.repository.record_metric(owner_id=self.alice, record=metric)
        report = create_report_record(
            report_id="report_one",
            experiment_id=self.spec.experiment_id,
            population="synthetic acceptance only",
            payload={"claim_eligible": False, "eligible_native_ratings": 0},
            markdown="# Evaluation report\n\nNo native-speaker quality claim.\n",
            created_at=6.0,
        )
        self.repository.publish_report(owner_id=self.alice, report=report)
        self.repository.close()

        self.repository = SqliteEvaluationRepository(self.database_path)
        self.assertEqual(
            self.repository.get_experiment(
                owner_id=self.alice,
                experiment_id=self.spec.experiment_id,
            ),
            self.spec,
        )
        self.assertEqual(
            self.repository.get_rating_for_assignment(
                owner_id=self.alice,
                assignment_id=assignment.assignment_id,
            ),
            rating,
        )
        self.assertEqual(
            self.repository.list_metrics(owner_id=self.alice, experiment_id="exp_eval"), (metric,)
        )
        self.assertEqual(
            self.repository.list_reports(owner_id=self.alice, experiment_id="exp_eval"), (report,)
        )

    def test_conflicts_duplicates_and_cross_tenant_reads_are_non_disclosing(self) -> None:
        self.repository.create_experiment(owner_id=self.alice, spec=self.spec)
        candidates = self._register_pair()
        changed = EvaluationCandidate(
            candidate_id=candidates[0].candidate_id,
            experiment_id=candidates[0].experiment_id,
            experiment_checksum=candidates[0].experiment_checksum,
            case_id=candidates[0].case_id,
            arm=candidates[0].arm,
            project_id=candidates[0].project_id,
            take_id="take_changed",
            audio_artifact_id=candidates[0].audio_artifact_id,
            audio_sha256=candidates[0].audio_sha256,
            manifest_sha256=candidates[0].manifest_sha256,
            created_at=candidates[0].created_at,
        )
        with self.assertRaises(ImmutableEvaluationConflictError):
            self.repository.register_candidate(owner_id=self.alice, candidate=changed)
        with self.assertRaises(KeyError):
            self.repository.get_experiment(owner_id=self.bob, experiment_id="exp_eval")
        with self.assertRaises(KeyError):
            self.repository.get_candidate(owner_id=self.bob, candidate_id="candidate_focus")

        assignment = self._assignment(candidates)
        self.repository.create_assignment(owner_id=self.alice, assignment=assignment)
        rating = self._rating(assignment)
        self.repository.submit_rating(owner_id=self.alice, rating=rating)
        second = PairwiseRating(
            rating_id="rating_other",
            assignment_id=assignment.assignment_id,
            reviewer_id=assignment.reviewer_id,
            source=RatingSource.NATIVE_HUMAN,
            reviewer_region="central",
            consented=True,
            preference=PairwisePreference.TIE,
            sample_a_scores=RubricScores(3, 3, 3, 3, 3),
            sample_b_scores=RubricScores(3, 3, 3, 3, 3),
            note=None,
            submitted_at=7.0,
        )
        with self.assertRaises(ImmutableEvaluationConflictError):
            self.repository.submit_rating(owner_id=self.alice, rating=second)

    def test_database_triggers_reject_mutation_and_deletion(self) -> None:
        self.repository.create_experiment(owner_id=self.alice, spec=self.spec)
        connection = sqlite3.connect(self.database_path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    UPDATE evaluation_experiments
                    SET subset = 'development'
                    WHERE experiment_id = ?
                    """,
                    (self.spec.experiment_id,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "DELETE FROM evaluation_experiments WHERE experiment_id = ?",
                    (self.spec.experiment_id,),
                )
        finally:
            connection.close()

    def _register_pair(self) -> tuple[EvaluationCandidate, EvaluationCandidate]:
        candidates = (
            EvaluationCandidate(
                candidate_id="candidate_focus",
                experiment_id=self.spec.experiment_id,
                experiment_checksum=self.spec.checksum,
                case_id="s10_vi_097",
                arm=ExperimentArm.FOCUSED_REPAIR,
                project_id="prj_eval_alice",
                take_id="take_focus",
                audio_artifact_id="artifact_focus",
                audio_sha256="a" * 64,
                manifest_sha256="b" * 64,
                created_at=3.0,
            ),
            EvaluationCandidate(
                candidate_id="candidate_regenerate",
                experiment_id=self.spec.experiment_id,
                experiment_checksum=self.spec.checksum,
                case_id="s10_vi_097",
                arm=ExperimentArm.REGENERATE_ALL,
                project_id="prj_eval_alice",
                take_id="take_regenerate",
                audio_artifact_id="artifact_regenerate",
                audio_sha256="c" * 64,
                manifest_sha256="d" * 64,
                created_at=3.0,
            ),
        )
        for candidate in candidates:
            self.repository.register_candidate(owner_id=self.alice, candidate=candidate)
        return candidates

    def _assignment(
        self,
        candidates: tuple[EvaluationCandidate, EvaluationCandidate],
    ) -> PairwiseAssignment:
        order = balance_assignment_order(
            candidates[0].candidate_id,
            candidates[1].candidate_id,
            experiment_checksum_value=self.spec.checksum,
            reviewer_id="reviewer_opaque",
            pair_id="pair_s10_vi_097",
        )
        return PairwiseAssignment(
            assignment_id="assignment_one",
            experiment_id=self.spec.experiment_id,
            pair_id="pair_s10_vi_097",
            case_id="s10_vi_097",
            reviewer_id="reviewer_opaque",
            sample_a_candidate_id=order[0],
            sample_b_candidate_id=order[1],
            created_at=4.0,
        )

    @staticmethod
    def _rating(assignment: PairwiseAssignment) -> PairwiseRating:
        return PairwiseRating(
            rating_id="rating_one",
            assignment_id=assignment.assignment_id,
            reviewer_id=assignment.reviewer_id,
            source=RatingSource.NATIVE_HUMAN,
            reviewer_region="central",
            consented=True,
            preference=PairwisePreference.SAMPLE_A,
            sample_a_scores=RubricScores(4, 4, 4, 4, 4),
            sample_b_scores=RubricScores(3, 3, 3, 3, 3),
            note="Phát âm rõ hơn.",
            submitted_at=5.0,
        )


if __name__ == "__main__":
    unittest.main()
