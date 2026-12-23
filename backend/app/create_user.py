"""Create a login for the chatbot: python -m app.create_user NAME (asks for the password)"""

import asyncio
import getpass
import sys

from app.config import DatabaseSettings
from app.db.session import Database
from app.security.auth import AuthService


async def _create(username: str, password: str) -> None:
    database = Database(DatabaseSettings())
    try:
        await database.create_tables()
        user = await AuthService(database, session_hours=1).create_user(username, password)
        print(f"Created user {user.username}.")
    finally:
        await database.close()


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    password = getpass.getpass("Password (at least 12 characters): ")
    if password != getpass.getpass("Repeat the password: "):
        print("The passwords differ.")
        return 1
    try:
        asyncio.run(_create(sys.argv[1], password))
    except ValueError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
