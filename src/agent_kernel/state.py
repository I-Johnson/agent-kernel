"""Derived state: ``RunState = fold(events)``.

Everything here is pure: no I/O, no clock, no randomness. The durability claim
is therefore testable without a database, a container, or a provider.

The property test over this module takes one valid complete run log and, for
every prefix of it, asserts that ``fold(prefix)`` is a legal state and that
resuming from that prefix — with the LLM client stubbed from the full log —
reaches the same terminal state.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import reduce
from typing import Any
from uuid import UUID

from agent_kernel.events import (
    Event,
    LlmCallCompleted,
    LlmCallFailed,
    LlmCallStarted,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepCancelled,
    StepCompleted,
    StepFailed,
    StepScheduled,
    StepStarted,
    ToolCallCompleted,
    ToolCallFailed,
    ToolCallStarted,
)


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
)

#: Run state machine. A transition absent from this table is a corrupt log.
RUN_TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}

#: Step state machine. FAILED -> SCHEDULED is the retry edge; ``apply`` also
#: requires the retry to bump ``attempt`` by exactly one. The *budget* (how many
#: retries are allowed) is an executor policy, not a fold concern — a fold cannot
#: know a limit that was never written to the log. A step can be CANCELLED out of
#: any non-terminal state when its run is cancelled.
STEP_TRANSITIONS: Mapping[StepStatus, frozenset[StepStatus]] = {
    StepStatus.SCHEDULED: frozenset({StepStatus.RUNNING, StepStatus.CANCELLED}),
    StepStatus.RUNNING: frozenset(
        {StepStatus.COMPLETED, StepStatus.FAILED, StepStatus.CANCELLED}
    ),
    StepStatus.FAILED: frozenset({StepStatus.SCHEDULED}),
    StepStatus.COMPLETED: frozenset(),
    StepStatus.CANCELLED: frozenset(),
}


class IllegalTransition(Exception):
    """The log implies a transition the state machine forbids.

    A log that produces this is corrupt. It is never recoverable and never
    repaired in place: the engine crashes with the offending ``(run_id, seq)``.
    """

    def __init__(self, event: Event, message: str) -> None:
        super().__init__(f"run={event.run_id} seq={event.seq} {event.type}: {message}")
        self.event = event


@dataclass(frozen=True, slots=True)
class StepState:
    step_id: str
    kind: str
    status: StepStatus
    attempt: int
    input: Mapping[str, Any] = field(default_factory=dict)
    output: Mapping[str, Any] | None = None
    error: str | None = None
    #: Set when an llm/tool ``*.started`` has no matching terminal event: the
    #: crash window.
    pending_effect: str | None = None


@dataclass(frozen=True, slots=True)
class RunState:
    run_id: UUID | None = None
    workflow: str | None = None
    status: RunStatus = RunStatus.PENDING
    #: seq of the last applied event; -1 means nothing applied yet. The next
    #: append goes at ``next_seq``.
    last_seq: int = -1
    steps: Mapping[str, StepState] = field(default_factory=dict)
    input: Mapping[str, Any] = field(default_factory=dict)
    output: Mapping[str, Any] | None = None
    error: str | None = None
    cost_usd: float = 0.0

    @classmethod
    def empty(cls) -> RunState:
        return cls()

    @property
    def next_seq(self) -> int:
        return self.last_seq + 1

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_RUN_STATUSES

    def runnable_steps(self) -> tuple[StepState, ...]:
        """Steps a recovering executor should pick back up.

        A step is runnable if it is SCHEDULED (never started), or RUNNING with a
        ``pending_effect`` (crashed mid-effect — the crash window). COMPLETED,
        FAILED-terminal, and CANCELLED steps are done; a RUNNING step with no
        pending effect crashed between ``step.started`` and its first effect and
        is also resumable.
        """
        return tuple(
            s
            for s in self.steps.values()
            if s.status in (StepStatus.SCHEDULED, StepStatus.RUNNING)
        )


def _check_run(state: RunState, event: Event, target: RunStatus) -> None:
    if target not in RUN_TRANSITIONS[state.status]:
        raise IllegalTransition(
            event, f"run {state.status} -> {target} is not a legal transition"
        )


def _check_step(step: StepState, event: Event, target: StepStatus) -> None:
    if target not in STEP_TRANSITIONS[step.status]:
        raise IllegalTransition(
            event,
            f"step {step.step_id} {step.status} -> {target} is not a legal transition",
        )


def _require_step(state: RunState, event: Event, step_id: str) -> StepState:
    step = state.steps.get(step_id)
    if step is None:
        raise IllegalTransition(event, f"step {step_id} does not exist")
    return step


def _with_step(state: RunState, step: StepState) -> Mapping[str, StepState]:
    return {**state.steps, step.step_id: step}


def apply(state: RunState, event: Event) -> RunState:  # noqa: C901, PLR0911, PLR0912
    """Fold one event into the state. Pure. Raises :class:`IllegalTransition`.

    Out-of-order application is rejected: ``event.seq`` must equal
    ``state.next_seq``, otherwise the caller is working from a log with a gap.
    """
    if event.seq != state.next_seq:
        raise IllegalTransition(
            event, f"out of order: expected seq {state.next_seq}, got {event.seq}"
        )

    p = event.payload
    base = replace(state, last_seq=event.seq)

    # --- run lifecycle ----------------------------------------------------
    if isinstance(p, RunStarted):
        if state.last_seq != -1:
            raise IllegalTransition(event, "run.started must be the first event")
        _check_run(state, event, RunStatus.RUNNING)
        return replace(
            base,
            run_id=event.run_id,
            workflow=p.workflow,
            input=p.input,
            status=RunStatus.RUNNING,
        )
    if isinstance(p, RunCompleted):
        _check_run(state, event, RunStatus.COMPLETED)
        return replace(base, status=RunStatus.COMPLETED, output=p.output)
    if isinstance(p, RunFailed):
        _check_run(state, event, RunStatus.FAILED)
        return replace(base, status=RunStatus.FAILED, error=p.error)
    if isinstance(p, RunCancelled):
        _check_run(state, event, RunStatus.CANCELLED)
        return replace(base, status=RunStatus.CANCELLED, error=p.reason)

    # Every remaining event is step-scoped and requires a running run.
    if state.status is not RunStatus.RUNNING:
        raise IllegalTransition(event, f"{p.type} on a run in status {state.status}")

    # --- step lifecycle ---------------------------------------------------
    if isinstance(p, StepScheduled):
        existing = state.steps.get(p.step_id)
        if existing is None:
            if p.attempt != 0:
                raise IllegalTransition(event, "first schedule must be attempt 0")
            step = StepState(
                step_id=p.step_id,
                kind=p.kind,
                status=StepStatus.SCHEDULED,
                attempt=0,
                input=p.input,
            )
        else:
            # Re-schedule is the retry edge: legal only from FAILED, and only
            # bumping attempt by exactly one.
            _check_step(existing, event, StepStatus.SCHEDULED)
            if p.attempt != existing.attempt + 1:
                raise IllegalTransition(
                    event,
                    f"retry attempt must be {existing.attempt + 1}, got {p.attempt}",
                )
            step = replace(
                existing,
                status=StepStatus.SCHEDULED,
                attempt=p.attempt,
                input=p.input,
                error=None,
                pending_effect=None,
            )
        return replace(base, steps=_with_step(base, step))

    if isinstance(p, StepStarted):
        step = _require_step(state, event, p.step_id)
        _check_step(step, event, StepStatus.RUNNING)
        return replace(
            base, steps=_with_step(base, replace(step, status=StepStatus.RUNNING))
        )

    if isinstance(p, StepCompleted):
        step = _require_step(state, event, p.step_id)
        _check_step(step, event, StepStatus.COMPLETED)
        if step.pending_effect is not None:
            raise IllegalTransition(
                event, f"step completed with effect {step.pending_effect} still open"
            )
        return replace(
            base,
            steps=_with_step(
                base, replace(step, status=StepStatus.COMPLETED, output=p.output)
            ),
        )

    if isinstance(p, StepFailed):
        step = _require_step(state, event, p.step_id)
        _check_step(step, event, StepStatus.FAILED)
        return replace(
            base,
            steps=_with_step(
                base,
                replace(step, status=StepStatus.FAILED, error=p.error, pending_effect=None),
            ),
        )

    if isinstance(p, StepCancelled):
        step = _require_step(state, event, p.step_id)
        _check_step(step, event, StepStatus.CANCELLED)
        return replace(
            base,
            steps=_with_step(
                base,
                replace(step, status=StepStatus.CANCELLED, error=p.reason, pending_effect=None),
            ),
        )

    # --- external effects: bracket a RUNNING step -------------------------
    # started opens the crash window (sets pending_effect); the terminal event
    # closes it. The step's own status stays RUNNING throughout.
    if isinstance(p, LlmCallStarted | ToolCallStarted):
        step = _require_step(state, event, p.step_id)
        if step.status is not StepStatus.RUNNING:
            raise IllegalTransition(event, f"{p.type} on step in {step.status}")
        if step.pending_effect is not None:
            raise IllegalTransition(
                event, f"{p.type} while {step.pending_effect} already open"
            )
        effect = "llm.call" if isinstance(p, LlmCallStarted) else "tool.call"
        return replace(
            base, steps=_with_step(base, replace(step, pending_effect=effect))
        )

    if isinstance(p, LlmCallCompleted | LlmCallFailed | ToolCallCompleted | ToolCallFailed):
        step = _require_step(state, event, p.step_id)
        expected = (
            "llm.call"
            if isinstance(p, LlmCallCompleted | LlmCallFailed)
            else "tool.call"
        )
        if step.pending_effect != expected:
            raise IllegalTransition(
                event, f"{p.type} with no matching open {expected} effect"
            )
        cost = base.cost_usd + p.cost_usd if isinstance(p, LlmCallCompleted) else base.cost_usd
        return replace(
            base,
            cost_usd=cost,
            steps=_with_step(base, replace(step, pending_effect=None)),
        )

    raise IllegalTransition(event, f"no transition defined for {p.type}")


def fold(events: Iterable[Event]) -> RunState:
    """Rebuild run state from its log. The only way state is ever produced."""
    return reduce(apply, events, RunState.empty())
