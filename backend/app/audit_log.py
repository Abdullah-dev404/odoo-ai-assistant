"""Print the audit log, newest last: python -m app.audit_log [number of entries]"""

import asyncio
import json
import sys

from sqlalchemy import select

from app.config import DatabaseSettings
from app.db.models import AuditEntry, User
from app.db.session import Database


async def _run(limit: int) -> None:
    database = Database(DatabaseSettings())
    await database.migrate()
    async with database.session() as session:
        rows = await session.execute(
            select(AuditEntry, User.username)
            .outerjoin(User, User.id == AuditEntry.user_id)
            .order_by(AuditEntry.id.desc())
            .limit(limit)
        )
        for entry, username in reversed(rows.all()):
            details = json.dumps(entry.details, ensure_ascii=False)
            print(
                f"{entry.at:%Y-%m-%d %H:%M:%S} UTC  {username or '-'}  {entry.event}  "
                f"{entry.operation}  {entry.operation_id}\n    {details}"
            )
    await database.close()


if __name__ == "__main__":
    asyncio.run(_run(int(sys.argv[1]) if len(sys.argv) > 1 else 50))
