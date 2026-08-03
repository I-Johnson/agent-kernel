import os

import asyncpg
import pytest
import pytest_asyncio

from agent_kernel.store.migrate import migrate

TEST_DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgres://kernel:kernel@postgres:5432/agent_kernel_test",
)


@pytest.fixture(scope="session")
def dsn() -> str:
    return TEST_DSN


@pytest_asyncio.fixture
async def migrated(dsn: str) -> str:
    """Bring the test database up to head.

    Function-scoped: a session-scoped async fixture would need a session-scoped
    event loop. After the first call this is a no-op query.
    """
    await migrate(dsn)
    return dsn


@pytest_asyncio.fixture
async def conn(migrated: str):
    """A connection with the log truncated, so tests never see each other's events."""
    connection = await asyncpg.connect(migrated)
    try:
        await connection.execute("TRUNCATE events")
        yield connection
    finally:
        await connection.close()
