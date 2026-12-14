from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base declarative class for all ORM models."""


class Database:
    """Async SQLite WAL database holder."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
        self.engine: AsyncEngine = create_async_engine(
            url,
            echo=False,
            future=True,
            connect_args={"timeout": 30},
        )
        self._configure_pragmas()
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    def _configure_pragmas(self) -> None:
        @event.listens_for(self.engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode = WAL")
            cursor.execute("PRAGMA synchronous = NORMAL")
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 5000")
            cursor.close()

    async def init_schema(self) -> None:
        # Import models to register metadata
        from app.models import models as _models  # noqa: F401

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        async with self.session_factory() as sess:
            yield sess

    async def dispose(self) -> None:
        await self.engine.dispose()
