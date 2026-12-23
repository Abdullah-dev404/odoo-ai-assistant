from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import DatabaseSettings
from app.db.models import Base


class Database:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._url = make_url(settings.database_url.get_secret_value())
        self._engine: AsyncEngine = create_async_engine(self._url)
        self.session: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self._engine, expire_on_commit=False
        )

    async def create_tables(self) -> None:
        """Create what is missing. Existing tables and their data are left alone."""
        file = self._url.database if self._url.get_backend_name() == "sqlite" else None
        if file and file != ":memory:":
            # Chat history quotes accounting data: keep other users of this machine out.
            Path(file).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()
