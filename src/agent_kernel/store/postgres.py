"""Postgres implementation of :class:`~agent_kernel.store.base.EventStore`.

Append is a single multi-row INSERT with explicit seq values:

    INSERT INTO events (run_id, seq, type, step_id, payload)
    VALUES ($1, $2, $3, $4, $5), ...

No sequence, no advisory lock, no SELECT max(seq) first. The caller already
knows ``expected_seq`` because it folded the log to get there, and the primary
key turns a lost race into a ``UniqueViolationError`` that becomes
:class:`ConcurrencyError`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from uuid import UUID

import asyncpg

from agent_kernel.events import Event, EventPayload
from agent_kernel.store.base import ConcurrencyError, EventStore


class PostgresEventStore(EventStore):
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str, *, min_size: int = 1, max_size: int = 10) -> PostgresEventStore:
        pool = await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size)
        assert pool is not None
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def append(
        self,
        run_id: UUID,
        expected_seq: int,
        payloads: Sequence[EventPayload],
    ) -> int:
        raise NotImplementedError

    async def read(self, run_id: UUID, *, from_seq: int = 0) -> list[Event]:
        raise NotImplementedError

    def stream(self, run_id: UUID, *, from_seq: int = 0) -> AsyncIterator[Event]:
        raise NotImplementedError

    async def unfinished_runs(self, *, limit: int = 100) -> list[UUID]:
        raise NotImplementedError


__all__ = ["ConcurrencyError", "PostgresEventStore"]
