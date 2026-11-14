"""Runtime selection for planner tool idempotency and minimal audit."""

from __future__ import annotations

from agent_music.config import HarnessSettings
from agent_music.tool_execution_repository import (
    InMemoryToolExecutionRepository,
    ToolExecutionRepository,
)


def build_tool_execution_repository(settings: HarnessSettings) -> ToolExecutionRepository:
    """Build the configured tool authority without provider-specific leakage."""

    if settings.job_store == "sqlite":
        return InMemoryToolExecutionRepository()
    if settings.job_store == "postgres":
        from agent_music.postgres_tool_execution_repository import (
            PostgresToolExecutionRepository,
        )

        return PostgresToolExecutionRepository(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    raise ValueError(f"Unsupported tool execution strategy: {settings.job_store}")
