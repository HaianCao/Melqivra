"""Runtime selection for the project repository authority."""

from __future__ import annotations

from agent_music.config import HarnessSettings
from agent_music.project_repository import ProjectRepository, SqliteProjectRepository


def build_project_repository(settings: HarnessSettings) -> ProjectRepository:
    """Build the configured project repository without silent fallback."""

    if settings.job_store == "sqlite":
        return SqliteProjectRepository(settings.database_path)
    if settings.job_store == "postgres":
        from agent_music.postgres_project_repository import PostgresProjectRepository

        return PostgresProjectRepository(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    raise ValueError(f"Unsupported project repository strategy: {settings.job_store}")
