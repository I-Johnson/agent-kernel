# agent-kernel

A durable, event-sourced orchestration engine for multi-agent workflows. Built from scratch —
no LangGraph, no Temporal, no Celery — because the point is to own the systems concepts, not an
API surface.

Think of it as a very small Temporal that knows what an LLM call is.

---

## Guarantees

These three sentences are the product. Everything in this repo exists to make them true, and
any change that weakens one of them is a bug, not a tradeoff.

1. **A run survives process death.** Kill the engine at any instant; on restart the run resumes
   from the last recorded event and reaches the same terminal state.
2. **No step with side effects runs twice.** Retries are safe by construction, including the
   crash window between "called the external API" and "recorded that we called it."
3. **State is always reconstructable.** Run state is a pure function of the event log. There is
   no hidden state anywhere in the system.

## The five invariants

These are the mechanical rules that produce the guarantees above. They are load-bearing; read
them before changing any code in `src/agent_kernel/store/` or `src/agent_kernel/state.py`.

1. **Events are immutable and append-only. No `UPDATE`, ever.** Correcting a mistake means
   appending a compensating event, never editing history.
2. **`seq` is gapless per run; one writer per run at a time.** Enforced by the
   `PRIMARY KEY (run_id, seq)` — a second writer's insert collides and raises `ConcurrencyError`
   rather than silently interleaving.
3. **State is always `fold(events)`.** Anything not rebuildable from the log doesn't exist.
   Snapshots and projections are optimizations, never truth, and must be droppable and
   rebuildable at any time.
4. **Intent before call, result after call, for anything external.** Every side effect is
   bracketed by a `*.started` event written *before* it and a `*.completed` event written
   *after* it. A log containing a `started` with no `completed` is the crash window, and
   recovery has an explicit policy for it.
5. **Replay never calls a provider.** If `llm.call.completed` exists for `(step_id, attempt)`,
   the recorded response satisfies that call. This is what makes recorded runs usable as a
   regression suite.

Violating an invariant is a corrupt log. The engine crashes loudly; it never silently repairs.

## Non-goals

Deliberately out of scope, permanently: UI polish, authentication, multi-tenancy, framework
adapters, plugin marketplaces, anything adoption-shaped. Depth over surface area.

---

## Quickstart

Everything runs in Docker — including tests, linting, and type checking. You should never need
a local Python to work on this.

```bash
make up        # postgres + engine, waits for healthy
make migrate   # apply migrations/*.sql
make test      # pytest, in-container, against agent_kernel_test
make check     # lint + typecheck + test
make down      # stop; `make nuke` also drops volumes
```

A local `uv sync` is supported purely so your editor gets IntelliSense. It is not the
supported way to run anything.

## Architecture at a glance

```
                append-only
   Executor  ─────────────────▶  events (postgres)
      │                              │
      │                              │ fold()
      │                              ▼
      └──────── resumes from ─── RunState  (pure, in-memory, never persisted as truth)
```

- `events.py` — the event envelope and one payload model per event type.
- `state.py` — `RunState`, `StepState`, `apply()`, `fold()`. Pure. No I/O. Testable without a
  database, which is the whole reason the split exists.
- `store/` — `EventStore` protocol plus the Postgres implementation. Swappable; the engine
  never imports `asyncpg` directly.

See [docs/event-schema.md](docs/event-schema.md) for the event catalogue and the state machines,
and [docs/adr/](docs/adr/) for the decisions and their reasoning.

## Status

The pure core is implemented: `events.py`, and `apply`/`fold` in `state.py`, covered by the
prefix-property test in `tests/test_fold.py` — every prefix of a valid log folds to a legal
state, and resuming from any prefix reconstructs the identical terminal state.

The I/O layer is not: the executor does not exist yet, and `store/postgres.py` raises
`NotImplementedError` behind the `EventStore` protocol.

What is built on top of that seam, and what each piece has to demonstrate:

| Milestone | Demonstrates |
|---|---|
| Durable single-agent loop | `kill -9` mid-run → resumes, zero lost or duplicated steps |
| Graph execution | Cancel mid-fan-out → zero orphaned asyncio tasks |
| Retries + idempotency | Crash between API call and event write → no duplicate side effect |
| Provider layer | Provider 529s under load → rate limit, break, fall back, keep going |
| Sandboxed tool execution | Model-generated code runs with CPU/memory/network limits |
| Observability + eval harness | Recorded trajectories replay in CI, fail the build on regression |
| Chaos + load | Recovery rate, duplicate-side-effect count (target 0), p99 step latency |

Dead ends and things that broke are logged in [FAILURES.md](FAILURES.md).
