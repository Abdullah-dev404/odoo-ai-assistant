"""Manage who can log in. Passwords are asked for, never given on the command line.

python -m app.users list
python -m app.users add NAME --role accountant
python -m app.users role NAME drafter
python -m app.users password NAME      (also ends the user's logins)
python -m app.users disable NAME       (also ends the user's logins)
python -m app.users enable NAME
"""

import argparse
import asyncio
import getpass
import sys

from app.config import DatabaseSettings
from app.db.session import Database
from app.security.auth import MIN_PASSWORD_LENGTH, AuthService
from app.security.permissions import DESCRIPTIONS, Role


def _parse(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.users",
        description="Manage who can log in.",
        epilog="Roles: " + "; ".join(f"{role} {text}" for role, text in DESCRIPTIONS.items()),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("add", "role", "password", "disable", "enable"):
        command = commands.add_parser(name)
        command.add_argument("username")
        if name == "add":
            command.add_argument("--role", choices=list(Role), default=Role.VIEWER)
        if name == "role":
            command.add_argument("role", choices=list(Role))
    return parser.parse_args(arguments)


def _ask_password() -> str:
    password = getpass.getpass(f"Password (at least {MIN_PASSWORD_LENGTH} characters): ")
    if password != getpass.getpass("Repeat the password: "):
        raise ValueError("The passwords differ.")
    return password


async def _run(args: argparse.Namespace, password: str | None) -> None:
    database = Database(DatabaseSettings())
    try:
        await database.migrate()
        auth = AuthService(database, session_hours=1)
        if args.command == "list":
            for user in await auth.users():
                state = "" if user.active else "  (disabled)"
                print(f"{user.username}  {user.role}{state}")
            return
        if args.command == "add":
            await auth.create_user(args.username, password or "", Role(args.role))
        elif args.command == "role":
            await auth.set_role(args.username, Role(args.role))
        elif args.command == "password":
            await auth.set_password(args.username, password or "")
        else:
            await auth.set_active(args.username, args.command == "enable")
        print("Done.")
    finally:
        await database.close()


def main() -> int:
    args = _parse(sys.argv[1:])
    try:
        password = _ask_password() if args.command in ("add", "password") else None
        asyncio.run(_run(args, password))
    except ValueError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
