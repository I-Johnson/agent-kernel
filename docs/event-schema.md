# Event schema

The event catalogue and the state machines it drives. The executable version is
[`src/agent_kernel/events.py`](../src/agent_kernel/events.py) and
[`src/agent_kernel/state.py`](../src/agent_kernel/state.py).

## The central split

**An event is something that happened.** **State is something you compute.** Every argument
about where a field belongs resolves to that sentence.

- If it can be recomputed from earlier events, it does not go in the payload.
- If it cannot — an LLM response, a wall-clock deadline, which provider actually served the
  call — it *must* go in the payload, because replay has no other source for it.

That second bullet is the determinism boundary, and it is the whole reason this is an event log
and not a state table.

## Envelope

| Field | Where | Note |
|---|---|---|
| `run_id` | column + model | Partition key. The log is per-run; there is no global ordering and we don't want one. |
| `seq` | column + model | Gapless, 0-based, assigned by the appender. `PRIMARY KEY (run_id, seq)` is the concurrency control. |
| `type` | column, derived from payload | Denormalized so indexes and ad-hoc SQL work without JSONB extraction. |
| `step_id` | column, derived from payload | Same reason; nearly every recovery query filters on it. |
| `payload` | JSONB | The discriminated union. Carries `schema_version`. |
| `created_at` | column only | **Deliberately not on the `Event` model.** If `fold` could read it, code would branch on it and replay would stop being deterministic. Domain-meaningful time goes in a payload field instead. |

## Event catalogue

**Run lifecycle** — `run.started` (workflow, input) · `run.completed` (output) · `run.failed`
(error) · `run.cancelled` (reason)

**Step lifecycle** — `step.scheduled` (step_id, attempt, kind, input) · `step.started` ·
`step.completed` (output) · `step.failed` (error, retryable) · `step.cancelled` (reason)

**External effects** — `llm.call.started` (model, request_hash) · `llm.call.completed`
(provider, model, response, usage, cost_usd) · `llm.call.failed` (provider, error, retryable) ·
`tool.call.started` (tool, args, idempotency_key) · `tool.call.completed` ·
`tool.call.failed`

Every step-scoped payload carries `(step_id, attempt)`. The attempt number is part of the
identity of an effect, not decoration: retry 2 of a step is a different LLM call than retry 1,
and replay must not confuse them.

## Design decisions

1. **`kind` and `input` are recorded on `step.scheduled`**, rather than looked up from the
   workflow definition at replay time. Cost: duplication. Benefit: a recorded run replays even
   after the workflow code changes — which is exactly when you most want to replay it.

2. **`retryable` is recorded, not re-derived.** The error taxonomy will change. History must
   not. A replay of an old log must make the same retry decision the engine made at the time.

3. **`provider` is on `llm.call.completed`, not only on `started`.** Fallback chains mean the
   provider that served the call differs from the one requested. Recording only the intent
   breaks replay the first time a fallback fires.

4. **`step.failed` does not imply run failure.** The retry edge `failed → scheduled` lives in
   the step machine; the run only fails when the executor gives up and appends `run.failed`.

5. **No `step.retried` event.** A retry is a second `step.scheduled` with `attempt + 1`. One
   fewer event type, and the attempt counter is derivable by counting.

6. **Batch appends are atomic.** `append()` takes a sequence of payloads and writes them
   contiguously or not at all, so "record the result and mark the step complete" cannot tear.

7. **`request_hash` covers exactly the determinism-affecting inputs, and nothing else.** It is
   the guard that detects "this log was produced by a different version of the workflow" on
   replay, so what it hashes is load-bearing. Hash, in a canonicalized (key-sorted, stable
   JSON) form:

   - **`model`** — the requested model id
   - **`messages`** — the full ordered conversation, roles and content, including the system
     prompt
   - **`tools`** — tool/function names and their JSON schemas, order-normalized
   - **`tool_choice` / `response_format`** — anything constraining the output shape
   - **sampling params that change output**: `temperature`, `top_p`, `top_k`, `max_tokens`,
     `stop` sequences, `seed` (if pinned), `frequency_penalty` / `presence_penalty`

   Deliberately **excluded**, because they do not change the model's output distribution and
   including them would cause false divergence: `api_key`, `request_id` / idempotency headers,
   `stream`, timeouts and retry config, `user`/metadata tags, and the provider base URL (which
   provider *served* the call is recorded on `llm.call.completed`, not hashed into intent).

   A hash mismatch on replay is a reported divergence, never a silent re-call.

8. **`cost_usd` is recorded alongside `usage`, and is write-time-derived.** Both are on
   `llm.call.completed`. `cost_usd` is `usage` priced against the table in effect when the call
   completed, then frozen — so historical cost is stable across price changes, while `usage`
   keeps the log free to be re-priced. The log answers "what did this cost" without a runtime
   dependency on the current pricing policy.

9. **`step.cancelled` is its own event.** Any non-terminal step can transition to `cancelled`.
   Every torn-down in-flight step leaves a record, so "cancel mid-fan-out leaves zero orphaned
   tasks" is provable from the log alone rather than reasoned about per step from the run's
   single `run.cancelled`.

10. **`step.started` is kept despite `step.scheduled`.** It marks the scheduled → running edge,
    which is what distinguishes a step that never began from one that crashed after beginning.

## State machines

```
run:   pending ──▶ running ──▶ completed
                     │  └────▶ failed
                     └───────▶ cancelled          (also legal from pending)

step:  scheduled ──▶ running ──▶ completed
          │             └─────▶ failed ──▶ scheduled   (retry, attempt + 1)
          └──────────────┴────▶ cancelled              (any non-terminal → cancelled)
```

Transitions are tables in `state.py` (`RUN_TRANSITIONS`, `STEP_TRANSITIONS`). A transition not
in the table means the log is corrupt: `apply` raises `IllegalTransition` with `(run_id, seq)`
and crashes. Never repair silently.

The retry edge `failed → scheduled` is in the table, but the *budget* (how many retries are
allowed) is not enforced by `apply` — a fold cannot know a limit that was never written to the
log. `apply` enforces only that a retry bumps `attempt` by exactly one; the executor owns the
budget. LLM/tool effects do not move the step's status: `*.started` opens `pending_effect`, the
terminal effect event closes it, and the step stays `running` throughout.

## The crash window

Invariant 4 means every external effect appears as `*.started` … `*.completed`. A log ending in
a `started` with no terminal event is the crash window: the call may or may not have happened.

The fold layer represents it (`StepState.pending_effect`); recovery picks a policy per effect
class:

- **pure** (LLM calls, reads): re-run, it costs nothing but tokens
- **idempotent-by-key** (writes with an idempotency key): re-run, the key deduplicates
- **query-by-key** (payment-like): ask the provider whether the key already landed
- **at-most-once** (send email, no key): do not re-run; fail the step and surface it
