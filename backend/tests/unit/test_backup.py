import asyncio
import os
import sqlite3
import stat
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from app import backup
from app.config import DatabaseSettings
from app.db.session import Database
from app.security.auth import AuthService

Run = Callable[..., tuple[int, str]]


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Run:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'data' / 'app.db'}")

    def run(*arguments: str) -> tuple[int, str]:
        folder = str(tmp_path / "backups")
        monkeypatch.setattr(backup.sys, "argv", ["backup", "--folder", folder, *arguments])
        return backup.main(), capsys.readouterr().out

    return run


def add_user(name: str) -> None:
    async def add() -> None:
        database = Database(DatabaseSettings())
        await database.migrate()
        await AuthService(database, 1).create_user(name, "a long enough password")
        await database.close()

    asyncio.run(add())


def names(file: Path) -> list[str]:
    with sqlite3.connect(file) as database:
        return [row[0] for row in database.execute("SELECT username FROM users ORDER BY id")]


def test_backup_and_restore(run: Run, tmp_path: Path) -> None:
    assert run("now")[0] == 1  # no database yet
    add_user("amina")
    assert run("check")[0] == 1
    assert run("now")[0] == 0 and run("check")[0] == 0
    folder, live = tmp_path / "backups", tmp_path / "data" / "app.db"
    (first,) = backup.backups(folder)
    assert stat.S_IMODE(first.stat().st_mode) == 0o600 and first.name in run("list")[1]

    add_user("bilal")
    code, text = run("restore", first.name)
    assert code == 0 and names(live) == ["amina"]
    kept = backup.backups(folder)[-1]
    assert kept.name in text and names(kept) == ["amina", "bilal"]
    assert run("restore", kept.name)[0] == 0 and names(live) == ["amina", "bilal"]


def test_a_damaged_or_foreign_file_is_never_restored(run: Run, tmp_path: Path) -> None:
    add_user("amina")
    run("now")
    folder, live = tmp_path / "backups", tmp_path / "data" / "app.db"
    (folder / "app-damaged.db").write_bytes(b"not a database" * 100)
    assert run("restore", "app-damaged.db")[0] == 1
    assert run("restore", "../data/app.db")[0] == 1
    assert names(live) == ["amina"]


def test_a_damaged_database_can_be_replaced(run: Run, tmp_path: Path) -> None:
    add_user("amina")
    run("now")
    folder, live = tmp_path / "backups", tmp_path / "data" / "app.db"
    (good,) = backup.backups(folder)
    live.write_bytes(b"damaged" * 1000)
    live.with_name("app.db-journal").write_bytes(b"left by a crash")
    code, text = run("now")
    assert code == 1 and "could not be read" in text
    assert backup.backups(folder) == [good] and not list(folder.glob("*.partial"))
    assert run("restore", good.name)[0] == 0
    assert names(live) == ["amina"] and not live.with_name("app.db-journal").exists()
    (kept,) = folder.glob("damaged-*.db")
    assert kept.read_bytes() == b"damaged" * 1000


def test_old_backups_are_removed_and_an_old_one_fails_the_check(run: Run, tmp_path: Path) -> None:
    add_user("amina")
    for _ in range(4):
        run("now")
    folder = tmp_path / "backups"
    newest = backup.backups(folder)[-2:]
    backup.prune(folder, 2)
    assert backup.backups(folder) == newest
    past = newest[-1].stat().st_mtime - timedelta(days=2).total_seconds()
    os.utime(newest[-1], (past, past))
    assert run("check")[0] == 1


def test_postgresql_is_refused(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:secret@db/app")
    code, text = run("now")
    assert code == 1 and "pg_dump" in text and "secret" not in text
