"""Runtime selection for the immutable evaluation evidence authority."""

from __future__ import annotations

from agent_music.config import HarnessSettings
from agent_music.evaluation_repository import EvaluationRepository, SqliteEvaluationRepository


def build_evaluation_repository(settings: HarnessSettings) -> EvaluationRepository:
    """Build the configured evaluation authority without silent fallback."""

    if settings.job_store == "sqlite":
        return SqliteEvaluationRepository(settings.database_path)
    if settings.job_store == "postgres":
        from agent_music.postgres_evaluation_repository import PostgresEvaluationRepository

        return PostgresEvaluationRepository(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    raise ValueError(f"Unsupported evaluation repository strategy: {settings.job_store}")
