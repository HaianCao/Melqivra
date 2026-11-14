"""Application service for preregistration, blinding, ratings, metrics, and reports."""

from __future__ import annotations

from agent_music.domain import JsonObject, UserId
from agent_music.evaluation import (
    EvaluationCandidate,
    EvaluationPolicyError,
    ExperimentSpec,
    PairwiseAssignment,
    PairwiseRating,
    balance_assignment_order,
)
from agent_music.evaluation_benchmark import BenchmarkDataset, load_vietnamese_benchmark
from agent_music.evaluation_reporting import build_evaluation_report
from agent_music.evaluation_repository import (
    EvaluationMetricRecord,
    EvaluationReportRecord,
    EvaluationRepository,
)


class EvaluationService:
    """Enforce benchmark, preregistration, candidate, and blind-review invariants."""

    def __init__(
        self,
        repository: EvaluationRepository,
        *,
        benchmark: BenchmarkDataset | None = None,
    ) -> None:
        self._repository = repository
        self._benchmark = benchmark or load_vietnamese_benchmark()

    @property
    def benchmark(self) -> BenchmarkDataset:
        """Return the frozen validated benchmark version."""

        return self._benchmark

    def preregister(self, *, owner_id: UserId, spec: ExperimentSpec) -> ExperimentSpec:
        """Register a comparison only against the exact frozen dataset."""

        spec.validate()
        if (
            spec.dataset_id != self._benchmark.dataset_id
            or spec.dataset_checksum != self._benchmark.checksum
        ):
            raise EvaluationPolicyError("Experiment does not bind the frozen benchmark version")
        if not any(case.subset == spec.subset for case in self._benchmark.cases):
            raise EvaluationPolicyError("Experiment subset has no benchmark cases")
        return self._repository.create_experiment(owner_id=owner_id, spec=spec)

    def register_candidate(
        self,
        *,
        owner_id: UserId,
        candidate: EvaluationCandidate,
    ) -> EvaluationCandidate:
        """Register a take only for a preregistered arm and case in the frozen subset."""

        candidate.validate()
        spec = self._repository.get_experiment(
            owner_id=owner_id,
            experiment_id=candidate.experiment_id,
        )
        if candidate.experiment_checksum != spec.checksum:
            raise EvaluationPolicyError("Candidate experiment checksum is stale")
        if candidate.arm not in spec.arms:
            raise EvaluationPolicyError("Candidate arm was not preregistered")
        benchmark_case = next(
            (case for case in self._benchmark.cases if case.case_id == candidate.case_id),
            None,
        )
        if benchmark_case is None or benchmark_case.subset != spec.subset:
            raise EvaluationPolicyError("Candidate case is outside the preregistered subset")
        return self._repository.register_candidate(owner_id=owner_id, candidate=candidate)

    def create_assignment(
        self,
        *,
        owner_id: UserId,
        assignment_id: str,
        experiment_id: str,
        pair_id: str,
        case_id: str,
        reviewer_id: str,
        first_candidate_id: str,
        second_candidate_id: str,
        created_at: float,
    ) -> PairwiseAssignment:
        """Create one deterministic blind order from two registered candidates."""

        spec = self._repository.get_experiment(
            owner_id=owner_id,
            experiment_id=experiment_id,
        )
        first = self._repository.get_candidate(
            owner_id=owner_id,
            candidate_id=first_candidate_id,
        )
        second = self._repository.get_candidate(
            owner_id=owner_id,
            candidate_id=second_candidate_id,
        )
        if (
            first.experiment_id != experiment_id
            or second.experiment_id != experiment_id
            or first.case_id != case_id
            or second.case_id != case_id
        ):
            raise EvaluationPolicyError("Blind pair candidate binding is invalid")
        if first.arm is second.arm:
            raise EvaluationPolicyError("Blind pair must compare two different experiment arms")
        sample_a, sample_b = balance_assignment_order(
            first_candidate_id,
            second_candidate_id,
            experiment_checksum_value=spec.checksum,
            reviewer_id=reviewer_id,
            pair_id=pair_id,
        )
        assignment = PairwiseAssignment(
            assignment_id=assignment_id,
            experiment_id=experiment_id,
            pair_id=pair_id,
            case_id=case_id,
            reviewer_id=reviewer_id,
            sample_a_candidate_id=sample_a,
            sample_b_candidate_id=sample_b,
            created_at=created_at,
        )
        return self._repository.create_assignment(owner_id=owner_id, assignment=assignment)

    def get_blind_assignment(
        self,
        *,
        owner_id: UserId,
        assignment_id: str,
        reviewer_id: str,
    ) -> JsonObject:
        """Return a review payload without candidate identity or experiment arm."""

        assignment = self._repository.get_assignment(
            owner_id=owner_id,
            assignment_id=assignment_id,
        )
        if assignment.reviewer_id != reviewer_id:
            raise KeyError(assignment_id)
        payload = assignment.public_payload()
        payload["completed"] = (
            self._repository.get_rating_for_assignment(
                owner_id=owner_id,
                assignment_id=assignment_id,
            )
            is not None
        )
        return payload

    def resolve_blind_sample(
        self,
        *,
        owner_id: UserId,
        assignment_id: str,
        reviewer_id: str,
        sample: str,
    ) -> EvaluationCandidate:
        """Resolve A/B audio server-side without exposing candidate IDs to the client."""

        assignment = self._repository.get_assignment(
            owner_id=owner_id,
            assignment_id=assignment_id,
        )
        if assignment.reviewer_id != reviewer_id:
            raise KeyError(assignment_id)
        if sample == "sample_a":
            candidate_id = assignment.sample_a_candidate_id
        elif sample == "sample_b":
            candidate_id = assignment.sample_b_candidate_id
        else:
            raise EvaluationPolicyError("Blind sample must be sample_a or sample_b")
        return self._repository.get_candidate(owner_id=owner_id, candidate_id=candidate_id)

    def submit_rating(self, *, owner_id: UserId, rating: PairwiseRating) -> PairwiseRating:
        """Commit one final consented rating after assignment verification."""

        assignment = self._repository.get_assignment(
            owner_id=owner_id,
            assignment_id=rating.assignment_id,
        )
        if assignment.reviewer_id != rating.reviewer_id:
            raise EvaluationPolicyError("Rating reviewer does not match blind assignment")
        return self._repository.submit_rating(owner_id=owner_id, rating=rating)

    def record_metric(
        self,
        *,
        owner_id: UserId,
        record: EvaluationMetricRecord,
    ) -> EvaluationMetricRecord:
        """Commit one metric only for a registered experiment candidate."""

        return self._repository.record_metric(owner_id=owner_id, record=record)

    def publish_report(
        self,
        *,
        owner_id: UserId,
        experiment_id: str,
        report_id: str,
        created_at: float,
    ) -> EvaluationReportRecord:
        """Build and publish a reproducible report from immutable records."""

        report = build_evaluation_report(
            self._repository,
            owner_id=owner_id,
            experiment_id=experiment_id,
            report_id=report_id,
            created_at=created_at,
        )
        return self._repository.publish_report(owner_id=owner_id, report=report)
