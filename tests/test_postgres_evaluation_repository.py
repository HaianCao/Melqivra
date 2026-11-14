"""Real PostgreSQL parity tests for immutable S10 evaluation evidence."""

from __future__ import annotations

import os
import unittest

import psycopg

from agent_music.domain import ProjectId, UserId
from agent_music.evaluation import (
    EvaluationCandidate,
    EvaluationPolicyError,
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
    create_metric_record,
    create_report_record,
)
from agent_music.evaluation_telemetry import (
    PostgresEvaluationTelemetrySink,
    PrivacyControlledEvaluationTelemetry,
)
from agent_music.postgres_evaluation_repository import PostgresEvaluationRepository
from agent_music.postgres_project_repository import PostgresProjectRepository

POSTGRES_DSN = os.getenv("MELQIVRA_TEST_POSTGRES_DSN", "")


@unittest.skipUnless(POSTGRES_DSN, "MELQIVRA_TEST_POSTGRES_DSN is not configured")
class PostgresEvaluationRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.projects = PostgresProjectRepository(POSTGRES_DSN)
        self.repository = PostgresEvaluationRepository(POSTGRES_DSN)
        self.addCleanup(self.repository.close)
        self.addCleanup(self.projects.close)
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(
                """
                TRUNCATE TABLE
                    evaluation_telemetry_events,
                    evaluation_ratings,
                    evaluation_assignments,
                    evaluation_metrics,
                    evaluation_reports,
                    evaluation_candidates,
                    evaluation_experiments,
                    chat_events,
                    chat_turns,
                    chat_conversations,
                    artifacts,
                    artifact_batches,
                    tool_audit_events,
                    tool_executions,
                    approval_requests,
                    project_revision_index,
                    project_revisions,
                    projects
                RESTART IDENTITY
                """
            )
        self.owner = UserId("usr_eval_pg")
        self.projects.create_project(
            owner_id=self.owner,
            title="Evaluation",
            project_id=ProjectId("prj_eval_pg"),
            created_at=1.0,
        )
        dataset = load_vietnamese_benchmark()
        self.spec = preregister_experiment(
            experiment_id="exp_eval_pg",
            dataset_id=dataset.dataset_id,
            dataset_checksum=dataset.checksum,
            subset="evaluation",
            arms=(ExperimentArm.FOCUSED_REPAIR, ExperimentArm.REGENERATE_ALL),
            hypothesis="Focused repair preserves context.",
            primary_outcome="overall_preference",
            population="consenting adult native Vietnamese speakers",
            confidence_level=0.95,
            minimum_native_ratings_per_pair=3,
            random_seed=10,
            created_at=2.0,
        )

    def test_preregistration_candidate_assignment_and_rating_are_immutable(self) -> None:
        self.repository.create_experiment(owner_id=self.owner, spec=self.spec)
        self.assertEqual(
            self.repository.create_experiment(owner_id=self.owner, spec=self.spec),
            self.spec,
        )
        candidates = self._candidates()
        for candidate in candidates:
            self.repository.register_candidate(owner_id=self.owner, candidate=candidate)
        order = balance_assignment_order(
            candidates[0].candidate_id,
            candidates[1].candidate_id,
            experiment_checksum_value=self.spec.checksum,
            reviewer_id="reviewer_pg",
            pair_id="pair_pg",
        )
        assignment = PairwiseAssignment(
            assignment_id="assignment_pg",
            experiment_id=self.spec.experiment_id,
            pair_id="pair_pg",
            case_id="s10_vi_097",
            reviewer_id="reviewer_pg",
            sample_a_candidate_id=order[0],
            sample_b_candidate_id=order[1],
            created_at=4.0,
        )
        self.repository.create_assignment(owner_id=self.owner, assignment=assignment)
        rating = PairwiseRating(
            rating_id="rating_pg",
            assignment_id=assignment.assignment_id,
            reviewer_id=assignment.reviewer_id,
            source=RatingSource.NATIVE_HUMAN,
            reviewer_region="south",
            consented=True,
            preference=PairwisePreference.SAMPLE_A,
            sample_a_scores=RubricScores(4, 4, 4, 4, 4),
            sample_b_scores=RubricScores(3, 3, 3, 3, 3),
            note=None,
            submitted_at=5.0,
        )
        self.repository.submit_rating(owner_id=self.owner, rating=rating)
        self.assertEqual(
            self.repository.get_rating_for_assignment(
                owner_id=self.owner,
                assignment_id=assignment.assignment_id,
            ),
            rating,
        )
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            with self.assertRaises(psycopg.Error):
                connection.execute(
                    "UPDATE evaluation_ratings SET note = 'changed' WHERE rating_id = %s",
                    (rating.rating_id,),
                )

    def test_conflict_and_cross_tenant_lookup_match_sqlite(self) -> None:
        self.repository.create_experiment(owner_id=self.owner, spec=self.spec)
        candidate = self._candidates()[0]
        self.repository.register_candidate(owner_id=self.owner, candidate=candidate)
        changed = EvaluationCandidate(
            candidate_id=candidate.candidate_id,
            experiment_id=candidate.experiment_id,
            experiment_checksum=candidate.experiment_checksum,
            case_id=candidate.case_id,
            arm=candidate.arm,
            project_id=candidate.project_id,
            take_id="take_changed",
            audio_artifact_id=candidate.audio_artifact_id,
            audio_sha256=candidate.audio_sha256,
            manifest_sha256=candidate.manifest_sha256,
            created_at=candidate.created_at,
        )
        with self.assertRaises(ImmutableEvaluationConflictError):
            self.repository.register_candidate(owner_id=self.owner, candidate=changed)
        with self.assertRaises(KeyError):
            self.repository.get_experiment(
                owner_id=UserId("usr_eval_other"),
                experiment_id=self.spec.experiment_id,
            )

    def test_metrics_reports_listing_and_restart_match_sqlite(self) -> None:
        self.repository.create_experiment(owner_id=self.owner, spec=self.spec)
        candidates = self._candidates()
        for candidate in candidates:
            self.repository.register_candidate(owner_id=self.owner, candidate=candidate)
        assignment = PairwiseAssignment(
            assignment_id="assignment_pg_restart",
            experiment_id=self.spec.experiment_id,
            pair_id="pair_pg_restart",
            case_id="s10_vi_097",
            reviewer_id="reviewer_pg_restart",
            sample_a_candidate_id=candidates[0].candidate_id,
            sample_b_candidate_id=candidates[1].candidate_id,
            created_at=4.0,
        )
        self.repository.create_assignment(owner_id=self.owner, assignment=assignment)
        self.assertIsNone(
            self.repository.get_rating_for_assignment(
                owner_id=self.owner,
                assignment_id=assignment.assignment_id,
            )
        )
        rating = PairwiseRating(
            rating_id="rating_pg_restart",
            assignment_id=assignment.assignment_id,
            reviewer_id=assignment.reviewer_id,
            source=RatingSource.SYNTHETIC,
            reviewer_region=None,
            consented=True,
            preference=PairwisePreference.TIE,
            sample_a_scores=RubricScores(3, 3, 3, 3, 3),
            sample_b_scores=RubricScores(3, 3, 3, 3, 3),
            note=None,
            submitted_at=5.0,
        )
        self.repository.submit_rating(owner_id=self.owner, rating=rating)
        metric = create_metric_record(
            metric_id="metric_pg_restart",
            experiment_id=self.spec.experiment_id,
            candidate_id=candidates[0].candidate_id,
            metric_type="technical_audio",
            payload={"technical_quality_score": 91.0, "alignment_eligible": True},
            created_at=6.0,
        )
        self.assertEqual(
            metric,
            self.repository.record_metric(owner_id=self.owner, record=metric),
        )
        self.assertEqual(
            metric,
            self.repository.record_metric(owner_id=self.owner, record=metric),
        )
        report = create_report_record(
            report_id="report_pg_restart",
            experiment_id=self.spec.experiment_id,
            population="synthetic PostgreSQL acceptance only",
            payload={"claim_eligible": False, "eligible_native_rating_count": 0},
            markdown="# PostgreSQL evaluation\n\nNo native-speaker quality claim.\n",
            created_at=7.0,
        )
        self.assertEqual(
            report,
            self.repository.publish_report(owner_id=self.owner, report=report),
        )
        self.assertEqual(
            report,
            self.repository.publish_report(owner_id=self.owner, report=report),
        )

        reopened = PostgresEvaluationRepository(POSTGRES_DSN, migrate=False)
        try:
            self.assertEqual((self.spec,), reopened.list_experiments(owner_id=self.owner))
            self.assertEqual(
                candidates,
                reopened.list_candidates(
                    owner_id=self.owner,
                    experiment_id=self.spec.experiment_id,
                ),
            )
            self.assertEqual(
                assignment,
                reopened.get_assignment(
                    owner_id=self.owner,
                    assignment_id=assignment.assignment_id,
                ),
            )
            self.assertEqual(
                (assignment,),
                reopened.list_assignments(
                    owner_id=self.owner,
                    experiment_id=self.spec.experiment_id,
                ),
            )
            self.assertEqual(
                (rating,),
                reopened.list_ratings(
                    owner_id=self.owner,
                    experiment_id=self.spec.experiment_id,
                ),
            )
            self.assertEqual(
                (metric,),
                reopened.list_metrics(
                    owner_id=self.owner,
                    experiment_id=self.spec.experiment_id,
                ),
            )
            self.assertEqual(
                (report,),
                reopened.list_reports(
                    owner_id=self.owner,
                    experiment_id=self.spec.experiment_id,
                ),
            )
            self.assertEqual(
                candidates[0],
                reopened.get_candidate(
                    owner_id=self.owner,
                    candidate_id=candidates[0].candidate_id,
                ),
            )
            invalid_metric = create_metric_record(
                metric_id="metric_pg_wrong_experiment",
                experiment_id="exp_other",
                candidate_id=candidates[0].candidate_id,
                metric_type="technical_audio",
                payload={"technical_quality_score": 1.0},
                created_at=8.0,
            )
            with self.assertRaises(EvaluationPolicyError):
                reopened.record_metric(owner_id=self.owner, record=invalid_metric)
        finally:
            reopened.close()

    def test_opt_in_telemetry_is_content_free_and_restart_safe(self) -> None:
        sink = PostgresEvaluationTelemetrySink(POSTGRES_DSN)
        telemetry = PrivacyControlledEvaluationTelemetry(
            sink,
            enabled=True,
            wall_clock=lambda: 25.0,
        )
        try:
            self.assertTrue(
                telemetry.record(
                    "repair_completed",
                    {
                        "processing_seconds": 2.5,
                        "source_preservation": 0.99,
                    },
                )
            )
            self.assertEqual(
                ("repair_completed",),
                tuple(event.event_name for event in sink.list_events()),
            )
        finally:
            telemetry.close()

        reopened = PostgresEvaluationTelemetrySink(POSTGRES_DSN)
        try:
            events = reopened.list_events()
            self.assertEqual(1, len(events))
            self.assertEqual(
                {"processing_seconds": 2.5, "source_preservation": 0.99},
                events[0].measurements,
            )
            self.assertNotIn(str(self.owner), repr(events))
            self.assertNotIn(self.spec.experiment_id, repr(events))
        finally:
            reopened.close()

    def _candidates(self) -> tuple[EvaluationCandidate, EvaluationCandidate]:
        return (
            EvaluationCandidate(
                "candidate_pg_focus",
                self.spec.experiment_id,
                self.spec.checksum,
                "s10_vi_097",
                ExperimentArm.FOCUSED_REPAIR,
                "prj_eval_pg",
                "take_pg_focus",
                "artifact_pg_focus",
                "a" * 64,
                "b" * 64,
                3.0,
            ),
            EvaluationCandidate(
                "candidate_pg_regenerate",
                self.spec.experiment_id,
                self.spec.checksum,
                "s10_vi_097",
                ExperimentArm.REGENERATE_ALL,
                "prj_eval_pg",
                "take_pg_regenerate",
                "artifact_pg_regenerate",
                "c" * 64,
                "d" * 64,
                3.0,
            ),
        )


if __name__ == "__main__":
    unittest.main()
