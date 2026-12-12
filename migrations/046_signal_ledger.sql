-- Source reply identities are metadata, never message bodies.
ALTER TABLE messages ADD COLUMN source_reply_id bigint;
ALTER TABLE ai_jobs ADD COLUMN source_reply_id bigint;

-- No references to the short-lived work queues. One record per successful
-- main-group receipt, including non-signal receipts for idempotent backfill.
CREATE TABLE signal_ledger (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    origin text NOT NULL CHECK (origin IN ('direct', 'ai')),
    receipt_id bigint NOT NULL,
    source_id bigint NOT NULL,
    source_title varchar(200) NOT NULL,
    source_message_ids bigint[] NOT NULL CHECK (cardinality(source_message_ids) > 0),
    source_reply_id bigint,
    destination_peer_id bigint NOT NULL CHECK (destination_peer_id < 0),
    destination_thread_id bigint,
    delivered_at timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('signal', 'update', 'other')),
    symbol varchar(32),
    side text CHECK (side IN ('BUY', 'SELL')),
    entry_price varchar(32),
    zone_low varchar(32),
    zone_high varchar(32),
    stop_loss varchar(32),
    take_profits varchar(32)[] NOT NULL DEFAULT '{}',
    events text[] NOT NULL DEFAULT '{}' CHECK (events <@ ARRAY['tp','sl','be','closed','cancelled','pips','update']),
    tp_hits smallint[] NOT NULL DEFAULT '{}',
    pips numeric,
    signal_id bigint REFERENCES signal_ledger(id) ON DELETE SET NULL,
    status text NOT NULL CHECK (status IN ('open','updated','closed','unlinked','linked','other')),
    UNIQUE(origin, receipt_id)
);
CREATE INDEX signal_ledger_day ON signal_ledger(delivered_at);
CREATE INDEX signal_ledger_lookup ON signal_ledger(source_id, destination_peer_id, symbol, delivered_at)
    WHERE kind = 'signal';
CREATE INDEX signal_ledger_updates ON signal_ledger(signal_id) WHERE signal_id IS NOT NULL;

-- A durable claim precedes any external effect. Preserve delivery evidence
-- independently from retention of raw inputs and the facts ledger.
CREATE TABLE daily_summary_runs (
    report_date date PRIMARY KEY,
    destination_peer_id bigint NOT NULL CHECK (destination_peer_id < 0),
    destination_thread_id bigint,
    status text NOT NULL CHECK (status IN ('sending','delivered','uncertain')),
    destination_message_ids bigint[] NOT NULL DEFAULT '{}',
    part_count integer NOT NULL CHECK (part_count > 0),
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);
