"""Migration applier.

Contract:
  - migrations are numbered files ``NNNN_name.sql``, applied in filename order
  - each file runs inside a transaction together with the insert into
    ``schema_migrations``, so a file is either fully applied and recorded, or
    neither
  - applying twice is a no-op
  - a file whose checksum changed after being applied is an error, not a re-run
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"

_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name        TEXT        PRIMARY KEY,
    checksum    TEXT        NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class MigrationError(RuntimeError):
    """A migration file conflicts with what was already applied."""


def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode()).hexdigest()


async def migrate(dsn: str, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations. Returns the names actually applied."""
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(_SCHEMA_MIGRATIONS)
        applied: dict[str, str] = {
            r["name"]: r["checksum"]
            for r in await conn.fetch("SELECT name, checksum FROM schema_migrations")
        }

        newly_applied: list[str] = []
        for path in sorted(migrations_dir.glob("*.sql")):
            sql = path.read_text()
            checksum = _checksum(sql)

            if path.name in applied:
                if applied[path.name] != checksum:
                    raise MigrationError(
                        f"{path.name} was modified after it was applied "
                        f"(recorded {applied[path.name][:12]}, file {checksum[:12]}). "
                        "Write a new migration instead."
                    )
                continue

            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (name, checksum) VALUES ($1, $2)",
                    path.name,
                    checksum,
                )
            newly_applied.append(path.name)

        return newly_applied
    finally:
        await conn.close()


def main() -> int:
    if "--help" in sys.argv or "-h" in sys.argv:
        print("usage: python -m agent_kernel.store.migrate   (reads $DATABASE_URL)")
        return 0

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2

    applied = asyncio.run(migrate(dsn))
    if applied:
        for name in applied:
            print(f"applied {name}")
    else:
        print("no pending migrations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
