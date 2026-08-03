-- 0001_events: the one table that is the source of truth.
--
-- Everything else in this system is derived from it and can be dropped and
-- rebuilt. Nothing here is ever UPDATEd; see invariant 1 in README.md.

CREATE TABLE events (
    run_id     UUID        NOT NULL,
    seq        BIGINT      NOT NULL,
    type       TEXT        NOT NULL,
    -- Promoted out of payload because nearly every recovery query filters on it.
    step_id    TEXT,
    -- Everything else, including schema_version.
    payload    JSONB       NOT NULL,
    -- When the engine recorded the event. NOT a domain timestamp: anything the
    -- workflow reasons about must live in the payload, or replay stops being
    -- deterministic.
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- The concurrency control for the whole engine. An appender writes at
    -- seq = expected_seq; if another writer got there first this collides and
    -- the store raises ConcurrencyError. No locks, no sequences, no gaps.
    PRIMARY KEY (run_id, seq)
);

-- Recovery: "which steps of this run have events?"
CREATE INDEX events_run_step ON events (run_id, step_id) WHERE step_id IS NOT NULL;

-- Replay: "find the llm.call.completed for this step/attempt", and boot-time
-- scans for runs lacking a terminal event.
CREATE INDEX events_run_type ON events (run_id, type);

CREATE INDEX events_type_created ON events (type, created_at);
