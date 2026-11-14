"""Immutable tenant-scoped S10 experiment, rating, metric, and report authority."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar, cast

from agent_music.domain import JsonObject, UserId, validate_identifier
from agent_music.evaluation import (
    EvaluationCandidate,
    EvaluationPolicyError,
    ExperimentArm,
    ExperimentSpec,
    PairwiseAssignment,
    PairwisePreference,
    PairwiseRating,
    RatingSource,
    RubricScores,
    json_checksum,
)
from agent_music.evaluation_benchmark import canonical_json

_RecordT = TypeVar("_RecordT")


class ImmutableEvaluationConflictError(RuntimeError):
    """An immutable identifier was reused with different evaluation content."""


@dataclass(frozen=True, slots=True)
class EvaluationMetricRecord:
    """One immutable, checksummed technical or heuristic metric payload."""

    metric_id: str
    experiment_id: str
    candidate_id: str
    metric_type: str
    payload: JsonObject
    created_at: float
    checksum: str

    def validate(self) -> None:
        """Validate identity, type, bounded content, and canonical checksum."""

        for value in (self.metric_id, self.experiment_id, self.candidate_id):
            validate_identifier(value)
        if self.metric_type not in {
            "technical_audio",
            "prosody_critic",
            "repair_observation",
        }:
            raise EvaluationPolicyError("Evaluation metric type is invalid")
        if not math.isfinite(self.created_at) or self.created_at < 0:
            raise EvaluationPolicyError("Evaluation metric creation time is invalid")
        if len(canonical_json(self.payload).encode("utf-8")) > 65_536:
            raise EvaluationPolicyError("Evaluation metric payload exceeds 65536 bytes")
        expected = json_checksum(self.to_json(include_checksum=False))
        if self.checksum != expected:
            raise EvaluationPolicyError("Evaluation metric checksum does not match content")

    def to_json(self, *, include_checksum: bool = True) -> JsonObject:
        """Return the canonical immutable metric record."""

        result: JsonObject = {
            "metric_id": self.metric_id,
            "experiment_id": self.experiment_id,
            "candidate_id": self.candidate_id,
            "metric_type": self.metric_type,
            "payload": self.payload,
            "created_at": self.created_at,
        }
        if include_checksum:
            result["checksum"] = self.checksum
        return result


@dataclass(frozen=True, slots=True)
class EvaluationReportRecord:
    """One immutable reproducible report in machine and human-readable forms."""

    report_id: str
    experiment_id: str
    population: str
    payload: JsonObject
    markdown: str
    created_at: float
    checksum: str

    def validate(self) -> None:
        """Validate bounded report content and its complete checksum."""

        validate_identifier(self.report_id)
        validate_identifier(self.experiment_id)
        if not self.population.strip() or len(self.population) > 256:
            raise EvaluationPolicyError("Evaluation report population is invalid")
        if not self.markdown.strip() or len(self.markdown.encode("utf-8")) > 1_048_576:
            raise EvaluationPolicyError("Evaluation report Markdown is empty or too large")
        if len(canonical_json(self.payload).encode("utf-8")) > 1_048_576:
            raise EvaluationPolicyError("Evaluation report JSON exceeds 1048576 bytes")
        if not math.isfinite(self.created_at) or self.created_at < 0:
            raise EvaluationPolicyError("Evaluation report creation time is invalid")
        expected = json_checksum(self.to_json(include_checksum=False))
        if self.checksum != expected:
            raise EvaluationPolicyError("Evaluation report checksum does not match content")

    def to_json(self, *, include_checksum: bool = True) -> JsonObject:
        """Return the complete report envelope used for deterministic hashing."""

        result: JsonObject = {
            "report_id": self.report_id,
            "experiment_id": self.experiment_id,
            "population": self.population,
            "payload": self.payload,
            "markdown": self.markdown,
            "created_at": self.created_at,
        }
        if include_checksum:
            result["checksum"] = self.checksum
        return result


class EvaluationRepository(Protocol):
    """Durable authority for immutable, tenant-scoped evaluation evidence."""

    def close(self) -> None: ...

    def create_experiment(self, *, owner_id: UserId, spec: ExperimentSpec) -> ExperimentSpec: ...

    def get_experiment(self, *, owner_id: UserId, experiment_id: str) -> ExperimentSpec: ...

    def list_experiments(
        self, *, owner_id: UserId, limit: int = 100
    ) -> tuple[ExperimentSpec, ...]: ...

    def register_candidate(
        self, *, owner_id: UserId, candidate: EvaluationCandidate
    ) -> EvaluationCandidate: ...

    def get_candidate(self, *, owner_id: UserId, candidate_id: str) -> EvaluationCandidate: ...

    def list_candidates(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationCandidate, ...]: ...

    def create_assignment(
        self, *, owner_id: UserId, assignment: PairwiseAssignment
    ) -> PairwiseAssignment: ...

    def get_assignment(self, *, owner_id: UserId, assignment_id: str) -> PairwiseAssignment: ...

    def list_assignments(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[PairwiseAssignment, ...]: ...

    def submit_rating(self, *, owner_id: UserId, rating: PairwiseRating) -> PairwiseRating: ...

    def get_rating_for_assignment(
        self, *, owner_id: UserId, assignment_id: str
    ) -> PairwiseRating | None: ...

    def list_ratings(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[PairwiseRating, ...]: ...

    def record_metric(
        self, *, owner_id: UserId, record: EvaluationMetricRecord
    ) -> EvaluationMetricRecord: ...

    def list_metrics(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationMetricRecord, ...]: ...

    def publish_report(
        self, *, owner_id: UserId, report: EvaluationReportRecord
    ) -> EvaluationReportRecord: ...

    def list_reports(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationReportRecord, ...]: ...


class SqliteEvaluationRepository:
    """SQLite implementation of the append-only evaluation evidence contract."""

    def __init__(
        self,
        database_path: Path,
        *,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            database_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            self._connection.executescript(_SQLITE_SCHEMA)

    def close(self) -> None:
        """Close the owned SQLite connection."""

        with self._lock:
            self._connection.close()

    def create_experiment(self, *, owner_id: UserId, spec: ExperimentSpec) -> ExperimentSpec:
        """Persist one preregistration or replay an exact retry."""

        validate_identifier(str(owner_id))
        spec.validate()
        payload_json = canonical_json(spec.payload())
        with self._lock:
            return cast(
                ExperimentSpec,
                self._insert_or_replay(
                    table="evaluation_experiments",
                    id_column="experiment_id",
                    record_id=spec.experiment_id,
                    owner_id=owner_id,
                    checksum=spec.checksum,
                    insert_sql="""
                        INSERT INTO evaluation_experiments(
                            experiment_id, owner_id, dataset_id, dataset_checksum,
                            subset, payload_json, checksum, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    parameters=(
                        spec.experiment_id,
                        str(owner_id),
                        spec.dataset_id,
                        spec.dataset_checksum,
                        spec.subset,
                        payload_json,
                        spec.checksum,
                        spec.created_at,
                    ),
                    decode=self._row_to_experiment,
                ),
            )

    def get_experiment(self, *, owner_id: UserId, experiment_id: str) -> ExperimentSpec:
        """Load one preregistration without cross-tenant disclosure."""

        return self._get_owned(
            "evaluation_experiments",
            "experiment_id",
            experiment_id,
            owner_id,
            self._row_to_experiment,
        )

    def list_experiments(self, *, owner_id: UserId, limit: int = 100) -> tuple[ExperimentSpec, ...]:
        """List newest preregistrations for one tenant."""

        _validate_limit(limit)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM evaluation_experiments
                WHERE owner_id = ?
                ORDER BY created_at DESC, experiment_id DESC
                LIMIT ?
                """,
                (str(owner_id), limit),
            ).fetchall()
        return tuple(self._row_to_experiment(row) for row in rows)

    def register_candidate(
        self, *, owner_id: UserId, candidate: EvaluationCandidate
    ) -> EvaluationCandidate:
        """Attach one immutable artifact candidate to a preregistered arm."""

        candidate.validate()
        checksum = json_checksum(candidate.to_json())
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                experiment = self._owned_row(
                    "evaluation_experiments",
                    "experiment_id",
                    candidate.experiment_id,
                    owner_id,
                )
                if str(experiment["checksum"]) != candidate.experiment_checksum:
                    raise EvaluationPolicyError("Candidate experiment checksum is stale")
                project = self._connection.execute(
                    "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
                    (candidate.project_id, str(owner_id)),
                ).fetchone()
                if project is None:
                    raise KeyError(candidate.project_id)
                try:
                    self._connection.execute(
                        """
                        INSERT INTO evaluation_candidates(
                            candidate_id, owner_id, experiment_id, experiment_checksum,
                            case_id, arm, project_id, take_id, audio_artifact_id,
                            audio_sha256, manifest_sha256, created_at, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            candidate.candidate_id,
                            str(owner_id),
                            candidate.experiment_id,
                            candidate.experiment_checksum,
                            candidate.case_id,
                            candidate.arm.value,
                            candidate.project_id,
                            candidate.take_id,
                            candidate.audio_artifact_id,
                            candidate.audio_sha256,
                            candidate.manifest_sha256,
                            candidate.created_at,
                            checksum,
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    existing = self._connection.execute(
                        "SELECT * FROM evaluation_candidates WHERE candidate_id = ?",
                        (candidate.candidate_id,),
                    ).fetchone()
                    if existing is not None and str(existing["owner_id"]) == str(owner_id):
                        if str(existing["checksum"]) == checksum:
                            self._connection.execute("COMMIT")
                            return self._row_to_candidate(existing)
                        raise ImmutableEvaluationConflictError(candidate.candidate_id) from error
                    raise ImmutableEvaluationConflictError(
                        "Candidate arm is already registered"
                    ) from error
                self._connection.execute("COMMIT")
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        return candidate

    def get_candidate(self, *, owner_id: UserId, candidate_id: str) -> EvaluationCandidate:
        """Load one candidate without disclosing another tenant's evidence."""

        return self._get_owned(
            "evaluation_candidates",
            "candidate_id",
            candidate_id,
            owner_id,
            self._row_to_candidate,
        )

    def list_candidates(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationCandidate, ...]:
        """List candidates for one owned experiment in stable order."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM evaluation_candidates
                WHERE owner_id = ? AND experiment_id = ?
                ORDER BY case_id, arm, candidate_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(self._row_to_candidate(row) for row in rows)

    def create_assignment(
        self, *, owner_id: UserId, assignment: PairwiseAssignment
    ) -> PairwiseAssignment:
        """Persist a blind assignment after verifying both candidate bindings."""

        assignment.validate()
        checksum = json_checksum(assignment.to_json())
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                candidates = self._connection.execute(
                    """
                    SELECT * FROM evaluation_candidates
                    WHERE owner_id = ? AND candidate_id IN (?, ?)
                    """,
                    (
                        str(owner_id),
                        assignment.sample_a_candidate_id,
                        assignment.sample_b_candidate_id,
                    ),
                ).fetchall()
                if len(candidates) != 2:
                    raise KeyError(assignment.assignment_id)
                for candidate in candidates:
                    if (
                        str(candidate["experiment_id"]) != assignment.experiment_id
                        or str(candidate["case_id"]) != assignment.case_id
                    ):
                        raise EvaluationPolicyError("Assignment candidate binding is invalid")
                try:
                    self._connection.execute(
                        """
                        INSERT INTO evaluation_assignments(
                            assignment_id, owner_id, experiment_id, pair_id, case_id,
                            reviewer_id, sample_a_candidate_id, sample_b_candidate_id,
                            created_at, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            assignment.assignment_id,
                            str(owner_id),
                            assignment.experiment_id,
                            assignment.pair_id,
                            assignment.case_id,
                            assignment.reviewer_id,
                            assignment.sample_a_candidate_id,
                            assignment.sample_b_candidate_id,
                            assignment.created_at,
                            checksum,
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    existing = self._connection.execute(
                        "SELECT * FROM evaluation_assignments WHERE assignment_id = ?",
                        (assignment.assignment_id,),
                    ).fetchone()
                    if existing is not None and str(existing["owner_id"]) == str(owner_id):
                        if str(existing["checksum"]) == checksum:
                            self._connection.execute("COMMIT")
                            return self._row_to_assignment(existing)
                        raise ImmutableEvaluationConflictError(assignment.assignment_id) from error
                    raise ImmutableEvaluationConflictError(
                        "Reviewer already has an assignment for this pair"
                    ) from error
                self._connection.execute("COMMIT")
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        return assignment

    def get_assignment(self, *, owner_id: UserId, assignment_id: str) -> PairwiseAssignment:
        """Load one private assignment binding for an authorized tenant."""

        return self._get_owned(
            "evaluation_assignments",
            "assignment_id",
            assignment_id,
            owner_id,
            self._row_to_assignment,
        )

    def list_assignments(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[PairwiseAssignment, ...]:
        """List assignments for report generation without changing them."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM evaluation_assignments
                WHERE owner_id = ? AND experiment_id = ?
                ORDER BY pair_id, reviewer_id, assignment_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(self._row_to_assignment(row) for row in rows)

    def submit_rating(self, *, owner_id: UserId, rating: PairwiseRating) -> PairwiseRating:
        """Commit one final rating for exactly its assigned opaque reviewer."""

        rating.validate()
        checksum = json_checksum(rating.to_json())
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                assignment = self._owned_row(
                    "evaluation_assignments",
                    "assignment_id",
                    rating.assignment_id,
                    owner_id,
                )
                if str(assignment["reviewer_id"]) != rating.reviewer_id:
                    raise EvaluationPolicyError("Rating reviewer does not match assignment")
                try:
                    self._connection.execute(
                        """
                        INSERT INTO evaluation_ratings(
                            rating_id, owner_id, assignment_id, reviewer_id, source,
                            reviewer_region, consented, preference, sample_a_scores_json,
                            sample_b_scores_json, note, submitted_at, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rating.rating_id,
                            str(owner_id),
                            rating.assignment_id,
                            rating.reviewer_id,
                            rating.source.value,
                            rating.reviewer_region,
                            1,
                            rating.preference.value,
                            canonical_json(rating.sample_a_scores.to_json()),
                            canonical_json(rating.sample_b_scores.to_json()),
                            rating.note.strip() if rating.note is not None else None,
                            rating.submitted_at,
                            checksum,
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    existing = self._connection.execute(
                        "SELECT * FROM evaluation_ratings WHERE rating_id = ?",
                        (rating.rating_id,),
                    ).fetchone()
                    if existing is not None and str(existing["owner_id"]) == str(owner_id):
                        if str(existing["checksum"]) == checksum:
                            self._connection.execute("COMMIT")
                            return self._row_to_rating(existing)
                        raise ImmutableEvaluationConflictError(rating.rating_id) from error
                    raise ImmutableEvaluationConflictError(
                        "Assignment already has a final rating"
                    ) from error
                self._connection.execute("COMMIT")
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        return rating

    def get_rating_for_assignment(
        self, *, owner_id: UserId, assignment_id: str
    ) -> PairwiseRating | None:
        """Return the final rating for one owned assignment, if submitted."""

        self.get_assignment(owner_id=owner_id, assignment_id=assignment_id)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM evaluation_ratings
                WHERE owner_id = ? AND assignment_id = ?
                """,
                (str(owner_id), assignment_id),
            ).fetchone()
        return self._row_to_rating(row) if row is not None else None

    def list_ratings(self, *, owner_id: UserId, experiment_id: str) -> tuple[PairwiseRating, ...]:
        """List final ratings attached to one owned experiment."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT ratings.*
                FROM evaluation_ratings AS ratings
                JOIN evaluation_assignments AS assignments
                  ON assignments.assignment_id = ratings.assignment_id
                WHERE ratings.owner_id = ? AND assignments.experiment_id = ?
                ORDER BY ratings.submitted_at, ratings.rating_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(self._row_to_rating(row) for row in rows)

    def record_metric(
        self, *, owner_id: UserId, record: EvaluationMetricRecord
    ) -> EvaluationMetricRecord:
        """Persist one checksummed metric after candidate ownership verification."""

        record.validate()
        with self._lock:
            candidate = self._owned_row(
                "evaluation_candidates",
                "candidate_id",
                record.candidate_id,
                owner_id,
            )
            if str(candidate["experiment_id"]) != record.experiment_id:
                raise EvaluationPolicyError("Metric candidate experiment is invalid")
            return cast(
                EvaluationMetricRecord,
                self._insert_or_replay(
                    table="evaluation_metrics",
                    id_column="metric_id",
                    record_id=record.metric_id,
                    owner_id=owner_id,
                    checksum=record.checksum,
                    insert_sql="""
                        INSERT INTO evaluation_metrics(
                            metric_id, owner_id, experiment_id, candidate_id,
                            metric_type, payload_json, created_at, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    parameters=(
                        record.metric_id,
                        str(owner_id),
                        record.experiment_id,
                        record.candidate_id,
                        record.metric_type,
                        canonical_json(record.payload),
                        record.created_at,
                        record.checksum,
                    ),
                    decode=self._row_to_metric,
                ),
            )

    def list_metrics(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationMetricRecord, ...]:
        """List immutable metrics in stable creation order."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM evaluation_metrics
                WHERE owner_id = ? AND experiment_id = ?
                ORDER BY created_at, metric_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(self._row_to_metric(row) for row in rows)

    def publish_report(
        self, *, owner_id: UserId, report: EvaluationReportRecord
    ) -> EvaluationReportRecord:
        """Publish one immutable report after experiment ownership verification."""

        report.validate()
        with self._lock:
            self._owned_row(
                "evaluation_experiments",
                "experiment_id",
                report.experiment_id,
                owner_id,
            )
            return cast(
                EvaluationReportRecord,
                self._insert_or_replay(
                    table="evaluation_reports",
                    id_column="report_id",
                    record_id=report.report_id,
                    owner_id=owner_id,
                    checksum=report.checksum,
                    insert_sql="""
                        INSERT INTO evaluation_reports(
                            report_id, owner_id, experiment_id, population,
                            payload_json, markdown, created_at, checksum
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    parameters=(
                        report.report_id,
                        str(owner_id),
                        report.experiment_id,
                        report.population,
                        canonical_json(report.payload),
                        report.markdown,
                        report.created_at,
                        report.checksum,
                    ),
                    decode=self._row_to_report,
                ),
            )

    def list_reports(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationReportRecord, ...]:
        """List immutable published reports for one owned experiment."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM evaluation_reports
                WHERE owner_id = ? AND experiment_id = ?
                ORDER BY created_at, report_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(self._row_to_report(row) for row in rows)

    def _insert_or_replay(
        self,
        *,
        table: str,
        id_column: str,
        record_id: str,
        owner_id: UserId,
        checksum: str,
        insert_sql: str,
        parameters: tuple[object, ...],
        decode: Callable[[sqlite3.Row], object],
    ) -> object:
        try:
            self._connection.execute(insert_sql, parameters)
        except sqlite3.IntegrityError as error:
            existing = self._connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} = ? AND owner_id = ?",
                (record_id, str(owner_id)),
            ).fetchone()
            if existing is not None and str(existing["checksum"]) == checksum:
                return decode(existing)
            raise ImmutableEvaluationConflictError(record_id) from error
        row = self._connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ? AND owner_id = ?",
            (record_id, str(owner_id)),
        ).fetchone()
        if row is None:
            raise RuntimeError("Evaluation record insert did not return authoritative state")
        return decode(row)

    def _owned_row(
        self,
        table: str,
        id_column: str,
        record_id: str,
        owner_id: UserId,
    ) -> sqlite3.Row:
        row = self._connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ? AND owner_id = ?",
            (record_id, str(owner_id)),
        ).fetchone()
        if row is None:
            raise KeyError(record_id)
        return cast(sqlite3.Row, row)

    def _get_owned(
        self,
        table: str,
        id_column: str,
        record_id: str,
        owner_id: UserId,
        decode: Callable[[sqlite3.Row], _RecordT],
    ) -> _RecordT:
        with self._lock:
            return decode(self._owned_row(table, id_column, record_id, owner_id))

    @staticmethod
    def _row_to_experiment(row: sqlite3.Row) -> ExperimentSpec:
        payload = _json_object(str(row["payload_json"]))
        spec = ExperimentSpec(
            experiment_id=_string(payload, "experiment_id"),
            dataset_id=_string(payload, "dataset_id"),
            dataset_checksum=_string(payload, "dataset_checksum"),
            subset=_string(payload, "subset"),
            arms=tuple(ExperimentArm(value) for value in _string_list(payload, "arms")),
            hypothesis=_string(payload, "hypothesis"),
            primary_outcome=_string(payload, "primary_outcome"),
            population=_string(payload, "population"),
            confidence_level=_number(payload, "confidence_level"),
            minimum_native_ratings_per_pair=_integer(payload, "minimum_native_ratings_per_pair"),
            random_seed=_integer(payload, "random_seed"),
            created_at=_number(payload, "created_at"),
            checksum=_string(payload, "checksum"),
        )
        spec.validate()
        return spec

    @staticmethod
    def _row_to_candidate(row: sqlite3.Row) -> EvaluationCandidate:
        candidate = EvaluationCandidate(
            candidate_id=str(row["candidate_id"]),
            experiment_id=str(row["experiment_id"]),
            experiment_checksum=str(
                row["experiment_checksum"] if "experiment_checksum" in row.keys() else ""
            ),
            case_id=str(row["case_id"]),
            arm=ExperimentArm(str(row["arm"])),
            project_id=str(row["project_id"]),
            take_id=str(row["take_id"]),
            audio_artifact_id=str(row["audio_artifact_id"]),
            audio_sha256=str(row["audio_sha256"]),
            manifest_sha256=str(row["manifest_sha256"]),
            created_at=float(row["created_at"]),
        )
        if not candidate.experiment_checksum:
            raise EvaluationPolicyError("Candidate experiment checksum is missing")
        candidate.validate()
        return candidate

    @staticmethod
    def _row_to_assignment(row: sqlite3.Row) -> PairwiseAssignment:
        assignment = PairwiseAssignment(
            assignment_id=str(row["assignment_id"]),
            experiment_id=str(row["experiment_id"]),
            pair_id=str(row["pair_id"]),
            case_id=str(row["case_id"]),
            reviewer_id=str(row["reviewer_id"]),
            sample_a_candidate_id=str(row["sample_a_candidate_id"]),
            sample_b_candidate_id=str(row["sample_b_candidate_id"]),
            created_at=float(row["created_at"]),
        )
        assignment.validate()
        return assignment

    @staticmethod
    def _row_to_rating(row: sqlite3.Row) -> PairwiseRating:
        rating = PairwiseRating(
            rating_id=str(row["rating_id"]),
            assignment_id=str(row["assignment_id"]),
            reviewer_id=str(row["reviewer_id"]),
            source=RatingSource(str(row["source"])),
            reviewer_region=(
                str(row["reviewer_region"]) if row["reviewer_region"] is not None else None
            ),
            consented=bool(row["consented"]),
            preference=PairwisePreference(str(row["preference"])),
            sample_a_scores=_rubric(str(row["sample_a_scores_json"])),
            sample_b_scores=_rubric(str(row["sample_b_scores_json"])),
            note=str(row["note"]) if row["note"] is not None else None,
            submitted_at=float(row["submitted_at"]),
        )
        rating.validate()
        return rating

    @staticmethod
    def _row_to_metric(row: sqlite3.Row) -> EvaluationMetricRecord:
        record = EvaluationMetricRecord(
            metric_id=str(row["metric_id"]),
            experiment_id=str(row["experiment_id"]),
            candidate_id=str(row["candidate_id"]),
            metric_type=str(row["metric_type"]),
            payload=_json_object(str(row["payload_json"])),
            created_at=float(row["created_at"]),
            checksum=str(row["checksum"]),
        )
        record.validate()
        return record

    @staticmethod
    def _row_to_report(row: sqlite3.Row) -> EvaluationReportRecord:
        report = EvaluationReportRecord(
            report_id=str(row["report_id"]),
            experiment_id=str(row["experiment_id"]),
            population=str(row["population"]),
            payload=_json_object(str(row["payload_json"])),
            markdown=str(row["markdown"]),
            created_at=float(row["created_at"]),
            checksum=str(row["checksum"]),
        )
        report.validate()
        return report


def create_metric_record(
    *,
    metric_id: str,
    experiment_id: str,
    candidate_id: str,
    metric_type: str,
    payload: JsonObject,
    created_at: float,
) -> EvaluationMetricRecord:
    """Create one metric record with its canonical checksum."""

    provisional = EvaluationMetricRecord(
        metric_id,
        experiment_id,
        candidate_id,
        metric_type,
        payload,
        created_at,
        "0" * 64,
    )
    record = EvaluationMetricRecord(
        metric_id,
        experiment_id,
        candidate_id,
        metric_type,
        payload,
        created_at,
        json_checksum(provisional.to_json(include_checksum=False)),
    )
    record.validate()
    return record


def create_report_record(
    *,
    report_id: str,
    experiment_id: str,
    population: str,
    payload: JsonObject,
    markdown: str,
    created_at: float,
) -> EvaluationReportRecord:
    """Create one report record with its complete canonical checksum."""

    provisional = EvaluationReportRecord(
        report_id,
        experiment_id,
        population,
        payload,
        markdown,
        created_at,
        "0" * 64,
    )
    report = EvaluationReportRecord(
        report_id,
        experiment_id,
        population,
        payload,
        markdown,
        created_at,
        json_checksum(provisional.to_json(include_checksum=False)),
    )
    report.validate()
    return report


def _validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or not 1 <= limit <= 1_000:
        raise ValueError("Evaluation list limit must be between 1 and 1000")


def _json_object(value: str) -> JsonObject:
    decoded = json.loads(value)
    if not isinstance(decoded, dict):
        raise EvaluationPolicyError("Stored evaluation JSON must be an object")
    return cast(JsonObject, decoded)


def _string(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str):
        raise EvaluationPolicyError(f"Stored evaluation {name} must be text")
    return value


def _string_list(payload: JsonObject, name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise EvaluationPolicyError(f"Stored evaluation {name} must be a string list")
    return tuple(cast(list[str], value))


def _number(payload: JsonObject, name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise EvaluationPolicyError(f"Stored evaluation {name} must be numeric")
    return float(value)


def _integer(payload: JsonObject, name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EvaluationPolicyError(f"Stored evaluation {name} must be an integer")
    return value


def _rubric(value: str) -> RubricScores:
    payload = _json_object(value)
    rubric = RubricScores(
        _integer(payload, "intelligibility"),
        _integer(payload, "tone"),
        _integer(payload, "phrasing"),
        _integer(payload, "singability"),
        _integer(payload, "structure"),
    )
    rubric.validate()
    return rubric


_IMMUTABLE_TABLES = (
    "evaluation_experiments",
    "evaluation_candidates",
    "evaluation_assignments",
    "evaluation_ratings",
    "evaluation_metrics",
    "evaluation_reports",
)

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluation_experiments (
    experiment_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    dataset_checksum TEXT NOT NULL,
    subset TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_evaluation_experiments_owner
ON evaluation_experiments(owner_id, created_at, experiment_id);

CREATE TABLE IF NOT EXISTS evaluation_candidates (
    candidate_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    experiment_checksum TEXT NOT NULL,
    case_id TEXT NOT NULL,
    arm TEXT NOT NULL,
    project_id TEXT NOT NULL,
    take_id TEXT NOT NULL,
    audio_artifact_id TEXT NOT NULL,
    audio_sha256 TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    created_at REAL NOT NULL,
    checksum TEXT NOT NULL,
    UNIQUE(owner_id, experiment_id, case_id, arm)
);
CREATE INDEX IF NOT EXISTS ix_evaluation_candidates_experiment
ON evaluation_candidates(owner_id, experiment_id, case_id, arm);

CREATE TABLE IF NOT EXISTS evaluation_assignments (
    assignment_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    pair_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reviewer_id TEXT NOT NULL,
    sample_a_candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    sample_b_candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    created_at REAL NOT NULL,
    checksum TEXT NOT NULL,
    UNIQUE(owner_id, experiment_id, pair_id, reviewer_id),
    CHECK(sample_a_candidate_id <> sample_b_candidate_id)
);

CREATE TABLE IF NOT EXISTS evaluation_ratings (
    rating_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    assignment_id TEXT NOT NULL UNIQUE REFERENCES evaluation_assignments(assignment_id),
    reviewer_id TEXT NOT NULL,
    source TEXT NOT NULL,
    reviewer_region TEXT,
    consented INTEGER NOT NULL CHECK(consented = 1),
    preference TEXT NOT NULL,
    sample_a_scores_json TEXT NOT NULL,
    sample_b_scores_json TEXT NOT NULL,
    note TEXT,
    submitted_at REAL NOT NULL,
    checksum TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluation_metrics (
    metric_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    metric_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    checksum TEXT NOT NULL,
    UNIQUE(owner_id, candidate_id, metric_type)
);

CREATE TABLE IF NOT EXISTS evaluation_reports (
    report_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    population TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    markdown TEXT NOT NULL,
    created_at REAL NOT NULL,
    checksum TEXT NOT NULL
);
""" + "\n".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_update
BEFORE UPDATE ON {table}
FOR EACH ROW BEGIN
    SELECT RAISE(ABORT, 'evaluation evidence is immutable');
END;
CREATE TRIGGER IF NOT EXISTS {table}_no_delete
BEFORE DELETE ON {table}
FOR EACH ROW BEGIN
    SELECT RAISE(ABORT, 'evaluation evidence is retained');
END;
"""
    for table in _IMMUTABLE_TABLES
)
