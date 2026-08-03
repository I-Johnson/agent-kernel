"""The storage seam.

The engine never imports ``asyncpg``; it talks to this protocol, so swapping the
backend is a new implementation rather than a rewrite.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Protocol
from uuid import UUID

from agent_kernel.events import Event, EventPayload


class StoreError(Exception):
    """Base for storage failures."""


class ConcurrencyError(StoreError):
    """Another writer already appended at this seq.

    This is the enforcement point for invariant 2, one writer per run. It is an
    expected outcome under contention: the caller re-reads, re-folds, and
    decides whether its work is still needed.
    """


class EventStore(Protocol):
    """Append-only log, partitioned by run."""

    async def append(
        self,
        run_id: UUID,
        expected_seq: int,
        payloads: Sequence[EventPayload],
    ) -> int:
        """Append ``payloads`` starting at ``expected_seq``, atomically.

        A batch is all-or-nothing: either every payload lands contiguously or
        none does. Returns the seq of the last event written.

        Raises :class:`ConcurrencyError` if ``expected_seq`` is already taken.
        """
        ...

    async def read(self, run_id: UUID, *, from_seq: int = 0) -> list[Event]:
        """Read a run's log in seq order. This is the input to ``fold``."""
        ...

    def stream(self, run_id: UUID, *, from_seq: int = 0) -> AsyncIterator[Event]:
        """Same as :meth:`read`, without holding the whole log in memory."""
        ...

    async def unfinished_runs(self, *, limit: int = 100) -> list[UUID]:
        """Runs with no terminal event — the boot-time recovery work list.

        Backed by a derived projection, never by a scan of the log. The
        projection is a read model: droppable and rebuildable at any time, never
        authoritative.
        """
        ...
