"""Back up the app's own database: users, conversations and the audit log.

python -m app.backup now              make a backup
python -m app.backup daily --keep 14  make one a day and keep the newest 14
python -m app.backup list
python -m app.backup check            fails if the newest is older than a day
python -m app.backup restore NAME     stop the backend first

SQLite only. For PostgreSQL use pg_dump.
"""

import argparse
import logging
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import DatabaseSettings

logger = logging.getLogger(__name__)

DEFAULT_FOLDER = Path("/backups")
PATTERN = "app-*.db"
DAY = timedelta(days=1)
RETRY_SECONDS = 600


class BackupError(Exception):
    pass


def database_file() -> Path:
    url = make_url(DatabaseSettings().database_url.get_secret_value())
    if url.get_backend_name() != "sqlite" or not url.database:
        raise BackupError("This only backs up SQLite. For PostgreSQL use pg_dump.")
    return Path(url.database)


def _verify(file: Path) -> None:
    try:
        with closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True)) as database:
            sound = database.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            database.execute("SELECT count(*) FROM users")
    except sqlite3.Error as exc:
        raise BackupError(f"{file.name} is not a usable copy of the database.") from exc
    if not sound:
        raise BackupError(f"{file.name} is damaged.")


def _copy(source: Path, target: Path) -> None:
    """A consistent copy, also while the app is writing, that appears only when complete."""
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    os.close(os.open(partial, os.O_CREAT | os.O_WRONLY, 0o600))
    try:
        with (
            closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as old,
            closing(sqlite3.connect(partial)) as new,
        ):
            old.backup(new)
        _verify(partial)
        partial.replace(target)
    except sqlite3.Error as exc:
        raise BackupError(f"{source.name} could not be read: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)


def backups(folder: Path) -> list[Path]:
    """Oldest first."""
    return sorted(folder.glob(PATTERN))


def make(source: Path, folder: Path) -> Path:
    if not source.is_file():
        raise BackupError(f"There is no database at {source}.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"app-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
    _copy(source, target)
    return target


def prune(folder: Path, keep: int) -> None:
    for old in backups(folder)[:-keep]:
        old.unlink()


def age(folder: Path) -> timedelta | None:
    existing = backups(folder)
    if not existing:
        return None
    return datetime.now(UTC) - datetime.fromtimestamp(existing[-1].stat().st_mtime, UTC)


def restore(name: str, folder: Path, target: Path) -> Path | None:
    """Put a backup in place. Returns where the replaced database was kept."""
    source = folder / name
    if source not in backups(folder):
        raise BackupError(f"There is no backup called {name}.")
    _verify(source)
    # What is replaced is backed up first, so that a wrong choice can be undone.
    kept = _keep(target, folder) if target.exists() else None
    # A journal left by a crash belongs to the replaced database and would damage the new one.
    for suffix in ("-journal", "-wal", "-shm"):
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    _copy(source, target)
    return kept


def _keep(database: Path, folder: Path) -> Path:
    try:
        return make(database, folder)
    except BackupError:  # damaged, which may be why it is being replaced: keep it as it is
        kept = folder / f"damaged-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
        shutil.copyfile(database, kept)
        kept.chmod(0o600)
        return kept


def daily(source: Path, folder: Path, keep: int) -> None:
    while True:
        wait: float = RETRY_SECONDS
        try:
            old = age(folder)
            if old is None or old >= DAY:
                logger.info("Backup made: %s", make(source, folder).name)
                prune(folder, keep)
                old = timedelta()
            wait = max(1.0, (DAY - old).total_seconds())
        except (BackupError, OSError):
            logger.exception("The backup failed and will be tried again")
        time.sleep(wait)


def _parse(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("now", "list", "check"):
        commands.add_parser(name)
    commands.add_parser("daily").add_argument("--keep", type=int, default=14)
    commands.add_parser("restore").add_argument("name")
    args = parser.parse_args(arguments)
    if args.command == "daily" and args.keep < 1:
        parser.error("--keep must be at least 1")
    return args


def main() -> int:
    args = _parse(sys.argv[1:])
    logging.basicConfig(level="INFO")
    folder: Path = args.folder
    try:
        if args.command == "now":
            print(f"Backup made: {make(database_file(), folder).name}")
        elif args.command == "daily":
            daily(database_file(), folder, args.keep)
        elif args.command == "restore":
            kept = restore(args.name, folder, database_file())
            print("Restored." + (f" The replaced database is kept as {kept.name}." if kept else ""))
        elif args.command == "check":
            old = age(folder)
            if old is None or old > DAY + timedelta(hours=1):
                raise BackupError("There is no backup from the last day.")
        else:
            for file in backups(folder):
                print(f"{file.name}  {file.stat().st_size / 1024:.0f} KB")
    except BackupError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
