"""The prefix-property test — the proof under the ``kill -9`` demo.

For every valid run log and *every prefix* of it:

  1. ``fold(prefix)`` is a legal state (never raises), non-terminal until the
     final event, terminal exactly at the end.
  2. Resuming from that prefix reconstructs the identical terminal state:
     ``fold(full) == reduce(apply, suffix, fold(prefix))`` for every split.

Property (2) is the durability guarantee expressed at the log level. A crashed
engine restarts, folds whatever prefix was persisted, and applies the rest; if
that ever diverged from folding the whole log in one shot, "resume from the last
event" would be a lie. Because these are pure, the property holds without a
database, a container, or a provider.

This covers the fold layer. Executor-level resume — re-running workflow code
with LLM/tool calls served from the recorded log instead of a live provider — is
tested against a running engine.
"""

from __future__ import annotations

from functools import reduce
from uuid import uuid4

import pytest

from agent_kernel.events import (
    Event,
    EventPayload,
    LlmCallCompleted,
    LlmCallStarted,
    RunCancelled,
    RunCompleted,
    RunStarted,
    StepCancelled,
    StepCompleted,
    StepFailed,
    StepScheduled,
    StepStarted,
    ToolCallCompleted,
    ToolCallStarted,
)
from agent_kernel.state import (
    IllegalTransition,
    RunState,
    RunStatus,
    apply,
    fold,
)

# --- golden logs ----------------------------------------------------------
# Each is a list of payloads; the builder stamps run_id and gapless seq.

_HAPPY: list[EventPayload] = [
    RunStarted(workflow="w", input={"q": 1}),
    StepScheduled(step_id="s1", attempt=0, kind="llm", input={}),
    StepStarted(step_id="s1", attempt=0),
    LlmCallStarted(step_id="s1", attempt=0, model="claude-opus-4-8", request_hash="h1"),
    LlmCallCompleted(
        step_id="s1",
        attempt=0,
        provider="anthropic",
        model="claude-opus-4-8",
        response={"text": "hi"},
        usage={"input_tokens": 10, "output_tokens": 5},
        cost_usd=0.01,
    ),
    StepCompleted(step_id="s1", attempt=0, output={"text": "hi"}),
    RunCompleted(output={"text": "hi"}),
]

_RETRY: list[EventPayload] = [
    RunStarted(workflow="w", input={}),
    StepScheduled(step_id="s1", attempt=0, kind="llm", input={}),
    StepStarted(step_id="s1", attempt=0),
    StepFailed(step_id="s1", attempt=0, error="429", retryable=True),
    StepScheduled(step_id="s1", attempt=1, kind="llm", input={}),
    StepStarted(step_id="s1", attempt=1),
    StepCompleted(step_id="s1", attempt=1, output={}),
    RunCompleted(output={}),
]

_TOOL: list[EventPayload] = [
    RunStarted(workflow="w", input={}),
    StepScheduled(step_id="s1", attempt=0, kind="tool", input={}),
    StepStarted(step_id="s1", attempt=0),
    ToolCallStarted(step_id="s1", attempt=0, tool="send", args={}, idempotency_key="k"),
    ToolCallCompleted(step_id="s1", attempt=0, tool="send", output={}, idempotency_key="k"),
    StepCompleted(step_id="s1", attempt=0, output={}),
    RunCompleted(output={}),
]

_CANCEL: list[EventPayload] = [
    RunStarted(workflow="w", input={}),
    StepScheduled(step_id="s1", attempt=0, kind="llm", input={}),
    StepStarted(step_id="s1", attempt=0),
    StepCancelled(step_id="s1", attempt=0, reason="run cancelled"),
    RunCancelled(reason="user asked"),
]

GOLDEN = {
    "happy": (_HAPPY, RunStatus.COMPLETED),
    "retry": (_RETRY, RunStatus.COMPLETED),
    "tool": (_TOOL, RunStatus.COMPLETED),
    "cancel": (_CANCEL, RunStatus.CANCELLED),
}


def _log(payloads: list[EventPayload]) -> list[Event]:
    run_id = uuid4()
    return [Event(run_id=run_id, seq=i, payload=p) for i, p in enumerate(payloads)]


@pytest.fixture(params=list(GOLDEN), ids=list(GOLDEN))
def golden(request):
    payloads, expected = GOLDEN[request.param]
    return _log(payloads), expected


# --- property 1: every prefix folds to a legal state ----------------------


def test_every_prefix_is_legal(golden):
    events, expected = golden
    n = len(events)

    for k in range(n + 1):
        state = fold(events[:k])
        if k < n:
            assert not state.is_terminal, f"prefix of length {k} is unexpectedly terminal"
        else:
            assert state.is_terminal
            assert state.status == expected


def test_seq_advances_with_each_event(golden):
    events, _ = golden
    for k in range(len(events) + 1):
        assert fold(events[:k]).next_seq == k


# --- property 2: resume from any prefix reaches the same terminal ---------


def test_resume_from_any_prefix_equals_full_fold(golden):
    events, _ = golden
    full = fold(events)

    for k in range(len(events) + 1):
        resumed = reduce(apply, events[k:], fold(events[:k]))
        assert resumed == full, f"resuming from prefix {k} diverged from the full fold"


# --- guardrails: the log-corruption paths crash loudly --------------------


def test_out_of_order_event_is_rejected():
    events = _log(_HAPPY)
    with pytest.raises(IllegalTransition, match="out of order"):
        # Skip seq 1: fold(seq 0) then apply seq 2.
        apply(fold(events[:1]), events[2])


def test_run_started_must_be_first():
    events = _log(_HAPPY)
    with pytest.raises(IllegalTransition):
        # A second run.started after the run is already running.
        apply(fold(events[:1]), Event(run_id=events[0].run_id, seq=1, payload=RunStarted(workflow="w", input={})))


def test_completing_a_step_with_open_effect_is_rejected():
    # ...through llm.call.started, then jump straight to step.completed.
    events = _log(_HAPPY)
    state = fold(events[:4])  # up to and including llm.call.started
    bad = Event(run_id=events[0].run_id, seq=4, payload=StepCompleted(step_id="s1", attempt=0, output={}))
    with pytest.raises(IllegalTransition, match="effect"):
        apply(state, bad)


def test_retry_must_bump_attempt_by_one():
    events = _log(_RETRY)
    state = fold(events[:4])  # up to step.failed attempt 0
    bad = Event(
        run_id=events[0].run_id,
        seq=4,
        payload=StepScheduled(step_id="s1", attempt=2, kind="llm", input={}),
    )
    with pytest.raises(IllegalTransition, match="attempt"):
        apply(state, bad)


def test_empty_log_is_the_empty_state():
    assert fold([]) == RunState.empty()
    assert fold([]).status == RunStatus.PENDING
