"""Runtime selection for durable chat history and event replay."""

from __future__ import annotations

from agent_music.chat_repository import ChatRepository, SqliteChatRepository
from agent_music.config import HarnessSettings


def build_chat_repository(settings: HarnessSettings) -> ChatRepository:
    """Build the configured chat repository without silent fallback."""

    if settings.job_store == "sqlite":
        return SqliteChatRepository(settings.database_path)
    if settings.job_store == "postgres":
        from agent_music.postgres_chat_repository import PostgresChatRepository

        return PostgresChatRepository(
            settings.postgres_dsn,
            min_pool_size=settings.postgres_pool_min_size,
            max_pool_size=settings.postgres_pool_max_size,
            connection_timeout_seconds=settings.postgres_connect_timeout_seconds,
        )
    raise ValueError(f"Unsupported chat repository strategy: {settings.job_store}")
