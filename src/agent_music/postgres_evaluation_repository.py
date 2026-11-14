"""PostgreSQL authority for immutable tenant-scoped evaluation evidence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar, cast

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_music.domain import JsonObject, UserId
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
from agent_music.evaluation_repository import (
    EvaluationMetricRecord,
    EvaluationReportRecord,
    EvaluationRepository,
    ImmutableEvaluationConflictError,
)
from agent_music.postgres_migrations import PostgresMigrator, PostgresPool

_RecordT = TypeVar("_RecordT")


class PostgresEvaluationRepository(EvaluationRepository):
    """PostgreSQL implementation of the append-only S10 evidence contract."""

    def __init__(
        self,
        dsn: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 4,
        connection_timeout_seconds: float = 10.0,
        migrate: bool = True,
    ) -> None:
        if not dsn:
            raise ValueError("PostgreSQL DSN must not be empty")
        if min_pool_size < 1 or max_pool_size < min_pool_size:
            raise ValueError("PostgreSQL pool sizes are invalid")
        if connection_timeout_seconds <= 0:
            raise ValueError("PostgreSQL connection timeout must be positive")
        self._pool: PostgresPool = ConnectionPool(
            dsn,
            min_size=min_pool_size,
            max_size=max_pool_size,
            timeout=connection_timeout_seconds,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        try:
            self._pool.wait(timeout=connection_timeout_seconds)
            if migrate:
                PostgresMigrator(self._pool).apply()
        except BaseException:
            self._pool.close()
            raise

    def close(self) -> None:
        """Close all pooled PostgreSQL connections."""

        self._pool.close()

    def create_experiment(self, *, owner_id: UserId, spec: ExperimentSpec) -> ExperimentSpec:
        """Persist one preregistration or replay an exact retry."""

        spec.validate()
        return self._insert_or_replay(
            table="evaluation_experiments",
            id_column="experiment_id",
            record_id=spec.experiment_id,
            owner_id=owner_id,
            checksum=spec.checksum,
            insert_sql="""
                INSERT INTO evaluation_experiments(
                    experiment_id, owner_id, dataset_id, dataset_checksum,
                    subset, payload_json, checksum, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
            """,
            parameters=(
                spec.experiment_id,
                str(owner_id),
                spec.dataset_id,
                spec.dataset_checksum,
                spec.subset,
                Jsonb(spec.payload()),
                spec.checksum,
                spec.created_at,
            ),
            decode=_row_to_experiment,
        )

    def get_experiment(self, *, owner_id: UserId, experiment_id: str) -> ExperimentSpec:
        """Load one preregistration without cross-tenant disclosure."""

        return self._get_owned(
            "evaluation_experiments",
            "experiment_id",
            experiment_id,
            owner_id,
            _row_to_experiment,
        )

    def list_experiments(self, *, owner_id: UserId, limit: int = 100) -> tuple[ExperimentSpec, ...]:
        """List newest preregistrations for one tenant."""

        if isinstance(limit, bool) or not 1 <= limit <= 1_000:
            raise ValueError("Evaluation list limit must be between 1 and 1000")
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_experiments
                WHERE owner_id = %s
                ORDER BY created_at DESC, experiment_id DESC
                LIMIT %s
                """,
                (str(owner_id), limit),
            ).fetchall()
        return tuple(_row_to_experiment(row) for row in rows)

    def register_candidate(
        self, *, owner_id: UserId, candidate: EvaluationCandidate
    ) -> EvaluationCandidate:
        """Attach one immutable candidate after experiment and project authorization."""

        candidate.validate()
        checksum = json_checksum(candidate.to_json())
        with self._pool.connection() as connection, connection.transaction():
            experiment = connection.execute(
                """
                SELECT checksum FROM evaluation_experiments
                WHERE experiment_id = %s AND owner_id = %s
                """,
                (candidate.experiment_id, str(owner_id)),
            ).fetchone()
            if experiment is None:
                raise KeyError(candidate.experiment_id)
            if str(experiment["checksum"]) != candidate.experiment_checksum:
                raise EvaluationPolicyError("Candidate experiment checksum is stale")
            project = connection.execute(
                "SELECT id FROM projects WHERE id = %s AND owner_id = %s",
                (candidate.project_id, str(owner_id)),
            ).fetchone()
            if project is None:
                raise KeyError(candidate.project_id)
            row = connection.execute(
                """
                INSERT INTO evaluation_candidates(
                    candidate_id, owner_id, experiment_id, experiment_checksum,
                    case_id, arm, project_id, take_id, audio_artifact_id,
                    audio_sha256, manifest_sha256, created_at, checksum
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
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
            ).fetchone()
            if row is not None:
                return _row_to_candidate(row)
            existing = connection.execute(
                "SELECT * FROM evaluation_candidates WHERE candidate_id = %s AND owner_id = %s",
                (candidate.candidate_id, str(owner_id)),
            ).fetchone()
            if existing is not None and str(existing["checksum"]) == checksum:
                return _row_to_candidate(existing)
            raise ImmutableEvaluationConflictError("Candidate arm is already registered")

    def get_candidate(self, *, owner_id: UserId, candidate_id: str) -> EvaluationCandidate:
        """Load one candidate without cross-tenant disclosure."""

        return self._get_owned(
            "evaluation_candidates",
            "candidate_id",
            candidate_id,
            owner_id,
            _row_to_candidate,
        )

    def list_candidates(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationCandidate, ...]:
        """List candidates for one owned experiment in stable order."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_candidates
                WHERE owner_id = %s AND experiment_id = %s
                ORDER BY case_id, arm, candidate_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(_row_to_candidate(row) for row in rows)

    def create_assignment(
        self, *, owner_id: UserId, assignment: PairwiseAssignment
    ) -> PairwiseAssignment:
        """Persist a blind assignment after checking both candidate bindings."""

        assignment.validate()
        checksum = json_checksum(assignment.to_json())
        with self._pool.connection() as connection, connection.transaction():
            rows = connection.execute(
                """
                SELECT experiment_id, case_id FROM evaluation_candidates
                WHERE owner_id = %s AND candidate_id IN (%s, %s)
                """,
                (
                    str(owner_id),
                    assignment.sample_a_candidate_id,
                    assignment.sample_b_candidate_id,
                ),
            ).fetchall()
            if len(rows) != 2:
                raise KeyError(assignment.assignment_id)
            if any(
                str(row["experiment_id"]) != assignment.experiment_id
                or str(row["case_id"]) != assignment.case_id
                for row in rows
            ):
                raise EvaluationPolicyError("Assignment candidate binding is invalid")
            row = connection.execute(
                """
                INSERT INTO evaluation_assignments(
                    assignment_id, owner_id, experiment_id, pair_id, case_id,
                    reviewer_id, sample_a_candidate_id, sample_b_candidate_id,
                    created_at, checksum
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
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
            ).fetchone()
            if row is not None:
                return _row_to_assignment(row)
            existing = connection.execute(
                "SELECT * FROM evaluation_assignments WHERE assignment_id = %s AND owner_id = %s",
                (assignment.assignment_id, str(owner_id)),
            ).fetchone()
            if existing is not None and str(existing["checksum"]) == checksum:
                return _row_to_assignment(existing)
            raise ImmutableEvaluationConflictError(
                "Reviewer already has an assignment for this pair"
            )

    def get_assignment(self, *, owner_id: UserId, assignment_id: str) -> PairwiseAssignment:
        """Load one private assignment binding for an authorized tenant."""

        return self._get_owned(
            "evaluation_assignments",
            "assignment_id",
            assignment_id,
            owner_id,
            _row_to_assignment,
        )

    def list_assignments(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[PairwiseAssignment, ...]:
        """List assignments for report generation."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_assignments
                WHERE owner_id = %s AND experiment_id = %s
                ORDER BY pair_id, reviewer_id, assignment_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(_row_to_assignment(row) for row in rows)

    def submit_rating(self, *, owner_id: UserId, rating: PairwiseRating) -> PairwiseRating:
        """Commit one final consented rating for its exact assignment."""

        rating.validate()
        checksum = json_checksum(rating.to_json())
        with self._pool.connection() as connection, connection.transaction():
            assignment = connection.execute(
                """
                SELECT reviewer_id FROM evaluation_assignments
                WHERE assignment_id = %s AND owner_id = %s
                """,
                (rating.assignment_id, str(owner_id)),
            ).fetchone()
            if assignment is None:
                raise KeyError(rating.assignment_id)
            if str(assignment["reviewer_id"]) != rating.reviewer_id:
                raise EvaluationPolicyError("Rating reviewer does not match assignment")
            row = connection.execute(
                """
                INSERT INTO evaluation_ratings(
                    rating_id, owner_id, assignment_id, reviewer_id, source,
                    reviewer_region, consented, preference, sample_a_scores_json,
                    sample_b_scores_json, note, submitted_at, checksum
                ) VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
                """,
                (
                    rating.rating_id,
                    str(owner_id),
                    rating.assignment_id,
                    rating.reviewer_id,
                    rating.source.value,
                    rating.reviewer_region,
                    rating.preference.value,
                    Jsonb(rating.sample_a_scores.to_json()),
                    Jsonb(rating.sample_b_scores.to_json()),
                    rating.note.strip() if rating.note is not None else None,
                    rating.submitted_at,
                    checksum,
                ),
            ).fetchone()
            if row is not None:
                return _row_to_rating(row)
            existing = connection.execute(
                "SELECT * FROM evaluation_ratings WHERE rating_id = %s AND owner_id = %s",
                (rating.rating_id, str(owner_id)),
            ).fetchone()
            if existing is not None and str(existing["checksum"]) == checksum:
                return _row_to_rating(existing)
            raise ImmutableEvaluationConflictError("Assignment already has a final rating")

    def get_rating_for_assignment(
        self, *, owner_id: UserId, assignment_id: str
    ) -> PairwiseRating | None:
        """Return the final rating for one owned assignment, if submitted."""

        self.get_assignment(owner_id=owner_id, assignment_id=assignment_id)
        with self._pool.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM evaluation_ratings
                WHERE owner_id = %s AND assignment_id = %s
                """,
                (str(owner_id), assignment_id),
            ).fetchone()
        return _row_to_rating(row) if row is not None else None

    def list_ratings(self, *, owner_id: UserId, experiment_id: str) -> tuple[PairwiseRating, ...]:
        """List final ratings for one owned experiment."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT ratings.*
                FROM evaluation_ratings AS ratings
                JOIN evaluation_assignments AS assignments
                  ON assignments.assignment_id = ratings.assignment_id
                WHERE ratings.owner_id = %s AND assignments.experiment_id = %s
                ORDER BY ratings.submitted_at, ratings.rating_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(_row_to_rating(row) for row in rows)

    def record_metric(
        self, *, owner_id: UserId, record: EvaluationMetricRecord
    ) -> EvaluationMetricRecord:
        """Persist one checksummed metric after candidate ownership verification."""

        record.validate()
        with self._pool.connection() as connection:
            candidate = connection.execute(
                """
                SELECT experiment_id FROM evaluation_candidates
                WHERE candidate_id = %s AND owner_id = %s
                """,
                (record.candidate_id, str(owner_id)),
            ).fetchone()
        if candidate is None:
            raise KeyError(record.candidate_id)
        if str(candidate["experiment_id"]) != record.experiment_id:
            raise EvaluationPolicyError("Metric candidate experiment is invalid")
        return self._insert_or_replay(
            table="evaluation_metrics",
            id_column="metric_id",
            record_id=record.metric_id,
            owner_id=owner_id,
            checksum=record.checksum,
            insert_sql="""
                INSERT INTO evaluation_metrics(
                    metric_id, owner_id, experiment_id, candidate_id,
                    metric_type, payload_json, created_at, checksum
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
            """,
            parameters=(
                record.metric_id,
                str(owner_id),
                record.experiment_id,
                record.candidate_id,
                record.metric_type,
                Jsonb(record.payload),
                record.created_at,
                record.checksum,
            ),
            decode=_row_to_metric,
        )

    def list_metrics(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationMetricRecord, ...]:
        """List immutable metrics in stable order."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_metrics
                WHERE owner_id = %s AND experiment_id = %s
                ORDER BY created_at, metric_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(_row_to_metric(row) for row in rows)

    def publish_report(
        self, *, owner_id: UserId, report: EvaluationReportRecord
    ) -> EvaluationReportRecord:
        """Publish one immutable report for an owned experiment."""

        report.validate()
        self.get_experiment(owner_id=owner_id, experiment_id=report.experiment_id)
        return self._insert_or_replay(
            table="evaluation_reports",
            id_column="report_id",
            record_id=report.report_id,
            owner_id=owner_id,
            checksum=report.checksum,
            insert_sql="""
                INSERT INTO evaluation_reports(
                    report_id, owner_id, experiment_id, population,
                    payload_json, markdown, created_at, checksum
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING *
            """,
            parameters=(
                report.report_id,
                str(owner_id),
                report.experiment_id,
                report.population,
                Jsonb(report.payload),
                report.markdown,
                report.created_at,
                report.checksum,
            ),
            decode=_row_to_report,
        )

    def list_reports(
        self, *, owner_id: UserId, experiment_id: str
    ) -> tuple[EvaluationReportRecord, ...]:
        """List immutable reports for one owned experiment."""

        self.get_experiment(owner_id=owner_id, experiment_id=experiment_id)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_reports
                WHERE owner_id = %s AND experiment_id = %s
                ORDER BY created_at, report_id
                """,
                (str(owner_id), experiment_id),
            ).fetchall()
        return tuple(_row_to_report(row) for row in rows)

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
        decode: Callable[[dict[str, Any]], _RecordT],
    ) -> _RecordT:
        with self._pool.connection() as connection, connection.transaction():
            row = connection.execute(insert_sql, parameters).fetchone()
            if row is not None:
                return decode(row)
            existing = connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} = %s AND owner_id = %s",
                (record_id, str(owner_id)),
            ).fetchone()
            if existing is not None and str(existing["checksum"]) == checksum:
                return decode(existing)
            raise ImmutableEvaluationConflictError(record_id)

    def _get_owned(
        self,
        table: str,
        id_column: str,
        record_id: str,
        owner_id: UserId,
        decode: Callable[[dict[str, Any]], _RecordT],
    ) -> _RecordT:
        with self._pool.connection() as connection:
            row = connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} = %s AND owner_id = %s",
                (record_id, str(owner_id)),
            ).fetchone()
        if row is None:
            raise KeyError(record_id)
        return decode(row)


def _row_to_experiment(row: dict[str, Any]) -> ExperimentSpec:
    payload = _json_object(row["payload_json"])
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


def _row_to_candidate(row: dict[str, Any]) -> EvaluationCandidate:
    candidate = EvaluationCandidate(
        candidate_id=str(row["candidate_id"]),
        experiment_id=str(row["experiment_id"]),
        experiment_checksum=str(row["experiment_checksum"]),
        case_id=str(row["case_id"]),
        arm=ExperimentArm(str(row["arm"])),
        project_id=str(row["project_id"]),
        take_id=str(row["take_id"]),
        audio_artifact_id=str(row["audio_artifact_id"]),
        audio_sha256=str(row["audio_sha256"]),
        manifest_sha256=str(row["manifest_sha256"]),
        created_at=float(row["created_at"]),
    )
    candidate.validate()
    return candidate


def _row_to_assignment(row: dict[str, Any]) -> PairwiseAssignment:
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


def _row_to_rating(row: dict[str, Any]) -> PairwiseRating:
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
        sample_a_scores=_rubric(row["sample_a_scores_json"]),
        sample_b_scores=_rubric(row["sample_b_scores_json"]),
        note=str(row["note"]) if row["note"] is not None else None,
        submitted_at=float(row["submitted_at"]),
    )
    rating.validate()
    return rating


def _row_to_metric(row: dict[str, Any]) -> EvaluationMetricRecord:
    record = EvaluationMetricRecord(
        metric_id=str(row["metric_id"]),
        experiment_id=str(row["experiment_id"]),
        candidate_id=str(row["candidate_id"]),
        metric_type=str(row["metric_type"]),
        payload=_json_object(row["payload_json"]),
        created_at=float(row["created_at"]),
        checksum=str(row["checksum"]),
    )
    record.validate()
    return record


def _row_to_report(row: dict[str, Any]) -> EvaluationReportRecord:
    report = EvaluationReportRecord(
        report_id=str(row["report_id"]),
        experiment_id=str(row["experiment_id"]),
        population=str(row["population"]),
        payload=_json_object(row["payload_json"]),
        markdown=str(row["markdown"]),
        created_at=float(row["created_at"]),
        checksum=str(row["checksum"]),
    )
    report.validate()
    return report


def _json_object(value: object) -> JsonObject:
    if not isinstance(value, dict):
        raise EvaluationPolicyError("Stored evaluation JSON must be an object")
    return cast(JsonObject, value)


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


def _rubric(value: object) -> RubricScores:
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
