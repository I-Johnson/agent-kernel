"""Schema tests.

The schema exists as written, and the primary key rejects a duplicate seq. If
the second assertion fails, the concurrency design does not hold.
"""

from uuid import uuid4

import asyncpg
import pytest

from agent_kernel.store.migrate import migrate


async def test_events_table_exists(conn):
    columns = {
        r["column_name"]: r["data_type"]
        for r in await conn.fetch(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = 'events'"
        )
    }
    assert columns["run_id"] == "uuid"
    assert columns["seq"] == "bigint"
    assert columns["payload"] == "jsonb"
    assert columns["created_at"] == "timestamp with time zone"


async def test_indexes_exist(conn):
    indexes = {
        r["indexname"] for r in await conn.fetch("SELECT indexname FROM pg_indexes WHERE tablename = 'events'")
    }
    assert {"events_run_step", "events_run_type", "events_type_created"} <= indexes


async def test_duplicate_seq_is_rejected(conn):
    """Invariant 2: the optimistic-concurrency check."""
    run_id = uuid4()
    insert = (
        "INSERT INTO events (run_id, seq, type, payload) VALUES ($1, $2, $3, $4::jsonb)"
    )
    await conn.execute(insert, run_id, 0, "run.started", "{}")

    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(insert, run_id, 0, "run.started", "{}")

    # A different run at the same seq is fine: the log is partitioned by run.
    await conn.execute(insert, uuid4(), 0, "run.started", "{}")


async def test_migrate_is_idempotent(migrated: str):
    assert await migrate(migrated) == []
