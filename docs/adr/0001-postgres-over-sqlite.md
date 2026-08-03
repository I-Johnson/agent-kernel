# ADR-0001: Postgres as the event store, not SQLite

- **Status:** accepted
- **Date:** 2026-08-02

## Context

The event log needs append-only writes with a uniqueness constraint on `(run_id, seq)`, a work
queue for the scheduler, and enough write concurrency to hold 200 concurrent runs. The obvious
starting point is SQLite — zero infrastructure, a file, done — with a port to Postgres if it
stops being enough.

## Decision

Start on **Postgres 16**, in Docker, behind an `EventStore` protocol.

## Why

1. **SQLite has one writer.** Every append across every concurrent run serializes on a single
   database-level write lock. That is survivable with one run at a time and fatal under the
   concurrency target, which is the number the project exists to produce.

2. **The scheduler wants `SELECT … FOR UPDATE SKIP LOCKED`.** Claiming ready work across
   multiple workers without double-claiming is a solved problem in Postgres and a hand-rolled
   lease table with expiry timestamps in SQLite. Hand-rolling it produces distributed-lease
   bugs, not orchestration.

3. **`LISTEN`/`NOTIFY` removes a polling loop.** Wakeups on new events fall out of the database
   instead of a tunable sleep interval.

4. **Docker was already a requirement.** The main advantage of SQLite — no infrastructure —
   evaporates the moment `docker compose up` is the entry point regardless.

5. **JSONB with expression indexes.** The idempotency constraint is
   `UNIQUE (run_id, type, (payload ->> 'idempotency_key'))`. SQLite can approximate this with a
   generated column; Postgres does it directly.

## What this costs

A container to run tests, and a marginally slower inner loop. Both are paid once.

## What stays open

The `EventStore` protocol in `store/base.py` is narrow on purpose: `append`, `read`, `stream`,
`unfinished_runs`. A SQLite implementation is roughly a hundred lines behind it. Running the
same load test against both turns "SQLite doesn't scale" from a claim into a measurement.

## Rejected alternatives

- **SQLite first, port under load.** Cheaper up front, but the port lands exactly when the load
  test does.
- **Both from day one.** Two implementations to keep in sync while the design is still moving.
- **Kafka or a dedicated log.** Correct shape, wrong scale. The operational weight buys nothing
  here and hides the mechanics.
