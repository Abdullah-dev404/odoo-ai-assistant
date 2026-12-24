from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import DatabaseSettings

MIGRATIONS = Path(__file__).parent / "migrations"


def _upgrade(connection: Connection) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


class Database:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._url = make_url(settings.database_url.get_secret_value())
        self._engine: AsyncEngine = create_async_engine(self._url)
        self.session: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self._engine, expire_on_commit=False
        )

    async def migrate(self) -> None:
        """Create the database or bring it up to date. Existing data is kept."""
        file = self._url.database if self._url.get_backend_name() == "sqlite" else None
        if file and file != ":memory:":
            # Chat history quotes accounting data: keep other users of this machine out.
            Path(file).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        async with self._engine.begin() as connection:
            await connection.run_sync(_upgrade)

    async def close(self) -> None:
        await self._engine.dispose()
