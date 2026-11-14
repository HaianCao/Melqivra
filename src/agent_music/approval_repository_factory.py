"""Runtime selection for durable consequential-action approvals."""

from __future__ import annotations

from agent_music.approval_repository import ApprovalRepository, SqliteApprovalRepository
from agent_music.config import HarnessSettings


def build_approval_repository(settings: HarnessSettings) -> ApprovalRepository:
    """Build the configured approval authority without silent fallback."""

    if settings.job_store == "sqlite":
        return SqliteApprovalRepository(settings.database_path)
    if settings.job_store == "postgres":
        from agent_music.postgres_approval_repository import PostgresApprovalRepository

        return PostgresApprovalRepository(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    raise ValueError(f"Unsupported approval repository strategy: {settings.job_store}")
