"""S10 benchmark, evaluation policy, statistics, audio, and prosody tests."""

from __future__ import annotations

import io
import json
import math
import unittest
import wave
from array import array

from agent_music.evaluation import (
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
from agent_music.evaluation_audio import analyze_pcm16_wav
from agent_music.evaluation_benchmark import (
    BenchmarkValidationError,
    benchmark_coverage,
    benchmark_from_payload,
    load_vietnamese_benchmark,
)
from agent_music.evaluation_statistics import (
    ArmObservation,
    compare_repair_arms,
    fleiss_kappa,
    mean_interval,
    rank_candidates,
    summarize_preferences,
    wilson_interval,
)
from agent_music.vietnamese_prosody import critique_vietnamese_prosody


class EvaluationBenchmarkTests(unittest.TestCase):
    def test_packaged_benchmark_is_frozen_and_covers_required_dimensions(self) -> None:
        dataset = load_vietnamese_benchmark()

        self.assertEqual(len(dataset.cases), 216)
        self.assertEqual(
            dataset.checksum,
            "473b1294f14ad56b2d97a8c8b0eccacc9a25db5114b18b045cd90801345fdfde",
        )
        coverage = benchmark_coverage(dataset.cases)
        self.assertEqual(coverage["case_count"], 216)
        self.assertEqual(len(coverage["regions"]), 4)  # type: ignore[arg-type]
        self.assertEqual(len(coverage["registers"]), 6)  # type: ignore[arg-type]
        self.assertEqual(len(coverage["genres"]), 9)  # type: ignore[arg-type]
        self.assertEqual(coverage["code_switch_true"], 54)

    def test_benchmark_rejects_changed_content_and_unknown_fields(self) -> None:
        dataset = load_vietnamese_benchmark()
        payload = json.loads(json.dumps(dataset.payload(), ensure_ascii=False))
        payload["cases"][0]["concept"] = "tampered"
        with self.assertRaisesRegex(BenchmarkValidationError, "checksum"):
            benchmark_from_payload(payload).validate()

        payload = json.loads(json.dumps(dataset.payload(), ensure_ascii=False))
        payload["unexpected"] = True
        with self.assertRaisesRegex(BenchmarkValidationError, "fields"):
            benchmark_from_payload(payload)


class EvaluationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        dataset = load_vietnamese_benchmark()
        self.experiment = preregister_experiment(
            experiment_id="exp_s10",
            dataset_id=dataset.dataset_id,
            dataset_checksum=dataset.checksum,
            subset="evaluation",
            arms=(ExperimentArm.FOCUSED_REPAIR, ExperimentArm.REGENERATE_ALL),
            hypothesis="Focused repair preserves context without reducing listener scores.",
            primary_outcome="overall_preference",
            population="consenting adult native Vietnamese speakers",
            confidence_level=0.95,
            minimum_native_ratings_per_pair=3,
            random_seed=10,
            created_at=1.0,
        )

    def test_preregistration_checksum_and_order_balancing_are_deterministic(self) -> None:
        self.experiment.validate()
        repeated = preregister_experiment(
            experiment_id=self.experiment.experiment_id,
            dataset_id=self.experiment.dataset_id,
            dataset_checksum=self.experiment.dataset_checksum,
            subset=self.experiment.subset,
            arms=self.experiment.arms,
            hypothesis=self.experiment.hypothesis,
            primary_outcome=self.experiment.primary_outcome,
            population=self.experiment.population,
            confidence_level=self.experiment.confidence_level,
            minimum_native_ratings_per_pair=self.experiment.minimum_native_ratings_per_pair,
            random_seed=self.experiment.random_seed,
            created_at=self.experiment.created_at,
        )
        self.assertEqual(repeated.checksum, self.experiment.checksum)

        orders = {
            balance_assignment_order(
                "cand_first",
                "cand_second",
                experiment_checksum_value=self.experiment.checksum,
                reviewer_id=f"reviewer_{index:03d}",
                pair_id="pair_one",
            )
            for index in range(64)
        }
        self.assertEqual(
            orders,
            {("cand_first", "cand_second"), ("cand_second", "cand_first")},
        )

    def test_ratings_require_consent_and_keep_synthetic_evidence_ineligible(self) -> None:
        valid = RubricScores(4, 4, 3, 4, 5)
        valid.validate()
        with self.assertRaises(EvaluationPolicyError):
            RubricScores(True, 4, 3, 4, 5).validate()  # type: ignore[arg-type]

        rating = PairwiseRating(
            rating_id="rating_synthetic",
            assignment_id="assignment_one",
            reviewer_id="reviewer_synthetic",
            source=RatingSource.SYNTHETIC,
            reviewer_region=None,
            consented=True,
            preference=PairwisePreference.SAMPLE_A,
            sample_a_scores=valid,
            sample_b_scores=RubricScores(3, 3, 3, 3, 3),
            note=None,
            submitted_at=2.0,
        )
        rating.validate()
        self.assertFalse(rating.claim_eligible)

        unconsented = PairwiseRating(
            rating_id="rating_unconsented",
            assignment_id="assignment_two",
            reviewer_id="reviewer_native",
            source=RatingSource.NATIVE_HUMAN,
            reviewer_region="north",
            consented=False,
            preference=PairwisePreference.TIE,
            sample_a_scores=valid,
            sample_b_scores=valid,
            note=None,
            submitted_at=3.0,
        )
        with self.assertRaisesRegex(EvaluationPolicyError, "consent"):
            unconsented.validate()

    def test_preference_summary_excludes_synthetic_and_resolves_blind_order(self) -> None:
        assignments: list[PairwiseAssignment] = []
        ratings: list[PairwiseRating] = []
        for index, source in enumerate(
            (
                RatingSource.NATIVE_HUMAN,
                RatingSource.NATIVE_HUMAN,
                RatingSource.NATIVE_HUMAN,
                RatingSource.SYNTHETIC,
            )
        ):
            reviewer_id = f"reviewer_{index}"
            order = balance_assignment_order(
                "cand_first",
                "cand_second",
                experiment_checksum_value=self.experiment.checksum,
                reviewer_id=reviewer_id,
                pair_id="pair_one",
            )
            assignment = PairwiseAssignment(
                assignment_id=f"assignment_{index}",
                experiment_id=self.experiment.experiment_id,
                pair_id="pair_one",
                case_id="s10_vi_097",
                reviewer_id=reviewer_id,
                sample_a_candidate_id=order[0],
                sample_b_candidate_id=order[1],
                created_at=2.0 + index,
            )
            assignments.append(assignment)
            preference = (
                PairwisePreference.SAMPLE_A
                if assignment.sample_a_candidate_id == "cand_first"
                else PairwisePreference.SAMPLE_B
            )
            ratings.append(
                PairwiseRating(
                    rating_id=f"rating_{index}",
                    assignment_id=assignment.assignment_id,
                    reviewer_id=reviewer_id,
                    source=source,
                    reviewer_region="south" if source is RatingSource.NATIVE_HUMAN else None,
                    consented=True,
                    preference=preference,
                    sample_a_scores=RubricScores(4, 4, 4, 4, 4),
                    sample_b_scores=RubricScores(3, 3, 3, 3, 3),
                    note=None,
                    submitted_at=10.0 + index,
                )
            )

        summary = summarize_preferences(
            assignments,
            ratings,
            first_candidate_id="cand_first",
            second_candidate_id="cand_second",
            minimum_native_ratings=3,
        )
        self.assertEqual(summary.first_wins, 3)
        self.assertEqual(summary.excluded_ratings, 1)
        self.assertTrue(summary.claim_eligible)
        self.assertIsNotNone(summary.first_preference_interval)


class EvaluationStatisticsTests(unittest.TestCase):
    def test_intervals_agreement_ranking_and_repair_comparison(self) -> None:
        interval = mean_interval([70.0, 80.0, 90.0])
        self.assertEqual(interval.estimate, 80.0)
        self.assertLess(interval.lower, interval.estimate)
        self.assertGreater(interval.upper, interval.estimate)

        wilson = wilson_interval(8, 10)
        self.assertLess(wilson.lower, 0.8)
        self.assertGreater(wilson.upper, 0.8)
        self.assertAlmostEqual(fleiss_kappa(((3, 0, 0), (0, 3, 0))), 1.0)

        ranks = rank_candidates(
            (
                (
                    "cand_native",
                    80.0,
                    70.0,
                    (
                        (RubricScores(5, 5, 4, 4, 5), RatingSource.NATIVE_HUMAN),
                        (RubricScores(4, 4, 4, 4, 4), RatingSource.NATIVE_HUMAN),
                    ),
                ),
                (
                    "cand_synthetic",
                    90.0,
                    90.0,
                    ((RubricScores(5, 5, 5, 5, 5), RatingSource.SYNTHETIC),),
                ),
            ),
            minimum_native_ratings=2,
        )
        native = next(item for item in ranks if item.candidate_id == "cand_native")
        synthetic = next(item for item in ranks if item.candidate_id == "cand_synthetic")
        self.assertTrue(native.claim_eligible)
        self.assertIsNotNone(native.native_rubric_mean)
        self.assertFalse(synthetic.claim_eligible)
        self.assertIsNone(synthetic.native_rubric_mean)
        self.assertIsNotNone(synthetic.preview_rubric_mean)

        observations = [
            ArmObservation("case_one", ExperimentArm.NO_REPAIR, 60, 0, 1),
            ArmObservation("case_two", ExperimentArm.NO_REPAIR, 65, 0, 1),
            ArmObservation("case_one", ExperimentArm.FOCUSED_REPAIR, 80, 2, 0.99),
            ArmObservation("case_two", ExperimentArm.FOCUSED_REPAIR, 82, 2.5, 0.98),
            ArmObservation("case_one", ExperimentArm.REGENERATE_ALL, 75, 8, 0),
            ArmObservation("case_two", ExperimentArm.REGENERATE_ALL, 76, 9, 0),
        ]
        comparison = compare_repair_arms(observations)
        self.assertGreater(comparison.focused_minus_no_repair.estimate, 0)  # type: ignore[union-attr]
        self.assertGreater(comparison.focused_minus_regenerate_all.estimate, 0)  # type: ignore[union-attr]


class EvaluationAudioAndProsodyTests(unittest.TestCase):
    def test_audio_metrics_measure_quality_alignment_and_edit_preservation(self) -> None:
        source = _wav(seconds=1.0)
        derived_samples = array("h")
        with wave.open(io.BytesIO(source), "rb") as wav:
            derived_samples.frombytes(wav.readframes(wav.getnframes()))
        for index in range(2_000, 3_000):
            derived_samples[index] = -derived_samples[index]
        derived = _wav_from_samples(derived_samples)

        metrics = analyze_pcm16_wav(
            derived,
            alignment_confidence=0.95,
            source_content=source,
            selection_seconds=(0.25, 0.375),
        )
        self.assertEqual(metrics.duration_seconds, 1.0)
        self.assertTrue(metrics.alignment_eligible)
        self.assertEqual(metrics.outside_selection_match_ratio, 1.0)
        self.assertGreater(metrics.inside_selection_change_ratio or 0, 0.9)
        self.assertTrue(math.isfinite(metrics.technical_quality_score))

    def test_prosody_critic_is_deterministic_and_never_mutates_lyrics(self) -> None:
        lines = [
            "Mình đi qua phố lúc bình minh",
            "Giữ câu xin lỗi ở trong tim",
            "Baby, đừng quên lời hẹn nhé!!!",
        ]
        original = tuple(lines)
        first = critique_vietnamese_prosody(lines)
        second = critique_vietnamese_prosody(tuple(lines))

        self.assertEqual(tuple(lines), original)
        self.assertEqual(first, second)
        self.assertIn("native-speaker", first.claim_scope)
        self.assertTrue(all(issue.suggested_action for issue in first.issues))


def _wav(*, seconds: float, sample_rate: int = 8_000) -> bytes:
    samples = array(
        "h",
        (
            int(8_000 * math.sin(2 * math.pi * 220 * index / sample_rate))
            for index in range(int(seconds * sample_rate))
        ),
    )
    return _wav_from_samples(samples, sample_rate=sample_rate)


def _wav_from_samples(samples: array[int], *, sample_rate: int = 8_000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(samples.tobytes())
    return output.getvalue()


if __name__ == "__main__":
    unittest.main()
