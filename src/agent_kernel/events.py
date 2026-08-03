"""The event catalogue.

An :class:`Event` is a thin envelope — identity plus position in the log —
wrapping a discriminated-union ``payload``. The payload carries the ``type``
literal, so a new event type is one model and one union member.

See docs/event-schema.md for the catalogue in prose.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


class _Payload(BaseModel):
    """Base for every event payload.

    Frozen: an appended event is history. ``extra="forbid"``: a typo in a
    payload key fails at write time rather than during a later replay.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = SCHEMA_VERSION


class _StepPayload(_Payload):
    """Payloads scoped to a single step attempt."""

    step_id: str
    attempt: int = Field(ge=0)


# --- run lifecycle --------------------------------------------------------


class RunStarted(_Payload):
    type: Literal["run.started"] = "run.started"
    workflow: str
    input: dict[str, Any]


class RunCompleted(_Payload):
    type: Literal["run.completed"] = "run.completed"
    output: dict[str, Any]


class RunFailed(_Payload):
    type: Literal["run.failed"] = "run.failed"
    error: str


class RunCancelled(_Payload):
    type: Literal["run.cancelled"] = "run.cancelled"
    reason: str


# --- step lifecycle -------------------------------------------------------


class StepScheduled(_StepPayload):
    type: Literal["step.scheduled"] = "step.scheduled"
    #: Resolved at schedule time, so replay does not depend on the current
    #: workflow definition.
    kind: str
    input: dict[str, Any]


class StepStarted(_StepPayload):
    type: Literal["step.started"] = "step.started"


class StepCompleted(_StepPayload):
    type: Literal["step.completed"] = "step.completed"
    output: dict[str, Any]


class StepFailed(_StepPayload):
    type: Literal["step.failed"] = "step.failed"
    error: str
    #: Decided by the error taxonomy at failure time and recorded, never
    #: re-derived on replay.
    retryable: bool


class StepCancelled(_StepPayload):
    """A step torn down because its run was cancelled.

    Every in-flight step that gets torn down leaves its own record, so "cancel
    mid-fan-out leaves zero orphaned tasks" is provable from the log alone
    rather than inferred per step from the run's single ``run.cancelled``.
    """

    type: Literal["step.cancelled"] = "step.cancelled"
    reason: str


# --- external effects -----------------------------------------------------
# Invariant 4: intent before the call, result after it. A *.started with no
# matching *.completed is the crash window.


class LlmCallStarted(_StepPayload):
    type: Literal["llm.call.started"] = "llm.call.started"
    model: str
    #: Hash of the exact request body. On replay a mismatch means the workflow
    #: is no longer the one that produced this log, and is reported as a
    #: divergence.
    request_hash: str


class LlmCallCompleted(_StepPayload):
    """The determinism record. Replay reads this instead of calling a provider."""

    type: Literal["llm.call.completed"] = "llm.call.completed"
    #: Which provider actually served the call. Fallback chains make this differ
    #: from what was requested.
    provider: str
    model: str
    response: dict[str, Any]
    #: Raw token counts as reported by the provider. The primary source of truth
    #: for what the call consumed.
    usage: dict[str, int]
    #: ``usage`` priced against the price table in effect at the moment the call
    #: completed, then frozen into the log. Recorded rather than computed at read
    #: time so historical cost stays stable across price changes. ``usage``
    #: remains the source of truth.
    cost_usd: float = 0.0


class LlmCallFailed(_StepPayload):
    type: Literal["llm.call.failed"] = "llm.call.failed"
    provider: str
    error: str
    retryable: bool


class ToolCallStarted(_StepPayload):
    type: Literal["tool.call.started"] = "tool.call.started"
    tool: str
    args: dict[str, Any]
    #: Present for side-effecting tools only.
    idempotency_key: str | None = None


class ToolCallCompleted(_StepPayload):
    type: Literal["tool.call.completed"] = "tool.call.completed"
    tool: str
    output: dict[str, Any]
    idempotency_key: str | None = None


class ToolCallFailed(_StepPayload):
    type: Literal["tool.call.failed"] = "tool.call.failed"
    tool: str
    error: str
    retryable: bool


EventPayload = Annotated[
    RunStarted
    | RunCompleted
    | RunFailed
    | RunCancelled
    | StepScheduled
    | StepStarted
    | StepCompleted
    | StepFailed
    | StepCancelled
    | LlmCallStarted
    | LlmCallCompleted
    | LlmCallFailed
    | ToolCallStarted
    | ToolCallCompleted
    | ToolCallFailed,
    Field(discriminator="type"),
]


class Event(BaseModel):
    """One immutable entry in one run's log."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    #: Gapless, 0-based, unique per run. Assigned by the appender, not the
    #: database.
    seq: int = Field(ge=0)
    payload: EventPayload

    @property
    def type(self) -> str:
        return self.payload.type

    @property
    def step_id(self) -> str | None:
        return getattr(self.payload, "step_id", None)
