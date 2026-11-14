"""Opt-in fixed-cardinality evaluation telemetry with no creative content or IDs."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_music.config import HarnessSettings
from agent_music.domain import JsonObject
from agent_music.postgres_migrations import PostgresMigrator, PostgresPool

TelemetryValue = bool | int | float

_ALLOWED_FIELDS = {
    "assignment_presented": frozenset({"completed_assignments", "remaining_assignments"}),
    "rating_submitted": frozenset({"native_declared", "note_supplied"}),
    "report_generated": frozenset(
        {"eligible_native_ratings", "excluded_ratings", "claim_eligible"}
    ),
    "repair_completed": frozenset({"processing_seconds", "source_preservation"}),
}


class EvaluationTelemetryPolicyError(ValueError):
    """Telemetry input contains unallowlisted, identifying, or non-numeric content."""


@dataclass(frozen=True, slots=True)
class EvaluationTelemetryEvent:
    """One content-free product telemetry event."""

    event_name: str
    measurements: dict[str, TelemetryValue]
    occurred_at: float

    def validate(self) -> None:
        """Require a fixed event and only its allowlisted numeric/boolean fields."""

        allowed = _ALLOWED_FIELDS.get(self.event_name)
        if allowed is None:
            raise EvaluationTelemetryPolicyError("Evaluation telemetry event is not allowlisted")
        if not self.measurements or not set(self.measurements).issubset(allowed):
            raise EvaluationTelemetryPolicyError("Evaluation telemetry fields are not allowlisted")
        for value in self.measurements.values():
            if isinstance(value, bool):
                continue
            if not isinstance(value, int | float) or not math.isfinite(value):
                raise EvaluationTelemetryPolicyError(
                    "Evaluation telemetry measurements must be finite numeric or boolean values"
                )
            if abs(value) > 1_000_000_000_000:
                raise EvaluationTelemetryPolicyError(
                    "Evaluation telemetry measurement is too large"
                )
        if not math.isfinite(self.occurred_at) or self.occurred_at < 0:
            raise EvaluationTelemetryPolicyError("Evaluation telemetry time is invalid")

    def payload(self) -> JsonObject:
        """Return the content-minimal stored payload."""

        return {
            "event_name": self.event_name,
            "measurements": dict(self.measurements),
            "occurred_at": self.occurred_at,
        }


class EvaluationTelemetrySink(Protocol):
    """Storage boundary for already-validated content-free telemetry."""

    def close(self) -> None: ...

    def append(self, event: EvaluationTelemetryEvent) -> None: ...

    def list_events(self, *, limit: int = 100) -> tuple[EvaluationTelemetryEvent, ...]: ...


class PrivacyControlledEvaluationTelemetry:
    """Disabled-by-default policy wrapper around a telemetry sink."""

    def __init__(
        self,
        sink: EvaluationTelemetrySink,
        *,
        enabled: bool = False,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._sink = sink
        self._enabled = enabled
        self._wall_clock = wall_clock

    @property
    def enabled(self) -> bool:
        """Return whether deployment policy opted into telemetry."""

        return self._enabled

    def record(self, event_name: str, measurements: Mapping[str, TelemetryValue]) -> bool:
        """Validate and store one event only when explicitly enabled."""

        if not self._enabled:
            return False
        event = EvaluationTelemetryEvent(event_name, dict(measurements), self._wall_clock())
        event.validate()
        self._sink.append(event)
        return True

    def close(self) -> None:
        """Close the configured sink."""

        self._sink.close()


class SqliteEvaluationTelemetrySink:
    """Local SQLite telemetry sink kept separate from evaluation evidence tables."""

    def __init__(self, database_path: Path) -> None:
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            database_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS evaluation_telemetry_events (
                    event_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_name TEXT NOT NULL,
                    measurements_json TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                )
                """
            )

    def append(self, event: EvaluationTelemetryEvent) -> None:
        """Append one validated event."""

        event.validate()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO evaluation_telemetry_events(
                    event_name, measurements_json, occurred_at
                ) VALUES (?, ?, ?)
                """,
                (
                    event.event_name,
                    json.dumps(
                        event.measurements,
                        allow_nan=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    event.occurred_at,
                ),
            )

    def list_events(self, *, limit: int = 100) -> tuple[EvaluationTelemetryEvent, ...]:
        """List newest local events for operator inspection."""

        _validate_limit(limit)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT event_name, measurements_json, occurred_at
                FROM evaluation_telemetry_events
                ORDER BY event_sequence DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return tuple(_sqlite_row(row) for row in reversed(rows))

    def close(self) -> None:
        """Close the owned SQLite connection."""

        with self._lock:
            self._connection.close()


class PostgresEvaluationTelemetrySink:
    """PostgreSQL telemetry sink using the same content-free policy."""

    def __init__(
        self,
        dsn: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 4,
        connection_timeout_seconds: float = 10.0,
    ) -> None:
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
            PostgresMigrator(self._pool).apply()
        except BaseException:
            self._pool.close()
            raise

    def append(self, event: EvaluationTelemetryEvent) -> None:
        """Append one validated event without tenant or content identifiers."""

        event.validate()
        with self._pool.connection() as connection:
            connection.execute(
                """
                INSERT INTO evaluation_telemetry_events(
                    event_name, measurements_json, occurred_at
                ) VALUES (%s, %s, %s)
                """,
                (event.event_name, Jsonb(event.measurements), event.occurred_at),
            )

    def list_events(self, *, limit: int = 100) -> tuple[EvaluationTelemetryEvent, ...]:
        """List newest events for local operator inspection."""

        _validate_limit(limit)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """
                SELECT event_name, measurements_json, occurred_at
                FROM evaluation_telemetry_events
                ORDER BY event_sequence DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return tuple(_postgres_row(row) for row in reversed(rows))

    def close(self) -> None:
        """Close all pooled PostgreSQL connections."""

        self._pool.close()


def build_evaluation_telemetry(
    settings: HarnessSettings,
) -> PrivacyControlledEvaluationTelemetry:
    """Build disabled-by-default telemetry using the configured storage strategy."""

    if settings.job_store == "sqlite":
        sink: EvaluationTelemetrySink = SqliteEvaluationTelemetrySink(settings.database_path)
    elif settings.job_store == "postgres":
        sink = PostgresEvaluationTelemetrySink(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    else:
        raise ValueError(f"Unsupported evaluation telemetry strategy: {settings.job_store}")
    return PrivacyControlledEvaluationTelemetry(
        sink,
        enabled=settings.evaluation_telemetry_enabled,
    )


def _sqlite_row(row: sqlite3.Row) -> EvaluationTelemetryEvent:
    measurements = json.loads(str(row["measurements_json"]))
    if not isinstance(measurements, dict):
        raise EvaluationTelemetryPolicyError("Stored telemetry measurements must be an object")
    return _event(
        str(row["event_name"]),
        cast(dict[str, object], measurements),
        float(row["occurred_at"]),
    )


def _postgres_row(row: dict[str, object]) -> EvaluationTelemetryEvent:
    measurements = row["measurements_json"]
    if not isinstance(measurements, dict):
        raise EvaluationTelemetryPolicyError("Stored telemetry measurements must be an object")
    return _event(
        str(row["event_name"]),
        cast(dict[str, object], measurements),
        float(cast(float, row["occurred_at"])),
    )


def _event(
    event_name: str,
    raw_measurements: dict[str, object],
    occurred_at: float,
) -> EvaluationTelemetryEvent:
    measurements: dict[str, TelemetryValue] = {}
    for name, value in raw_measurements.items():
        if isinstance(value, bool | int | float):
            measurements[name] = value
        else:
            raise EvaluationTelemetryPolicyError("Stored telemetry measurement is invalid")
    event = EvaluationTelemetryEvent(event_name, measurements, occurred_at)
    event.validate()
    return event


def _validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or not 1 <= limit <= 1_000:
        raise ValueError("Telemetry list limit must be between 1 and 1000")
