CREATE TABLE recovery_runs (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 account_id bigint NOT NULL REFERENCES accounts(id), source_id bigint NOT NULL REFERENCES sources(id),
 phase text NOT NULL CHECK(phase IN ('scanning','completed','failed','interrupted')),
 started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
 checkpoint_before bigint, checkpoint_after bigint,
 recovered_count integer CHECK(recovered_count>=0), error_type text,
 UNIQUE(account_id,source_id)
);
CREATE TABLE recovery_events (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 account_id bigint NOT NULL REFERENCES accounts(id), source_id bigint NOT NULL REFERENCES sources(id),
 phase text NOT NULL, started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL,
 checkpoint_before bigint, checkpoint_after bigint, recovered_count integer, error_type text
);
CREATE INDEX recovery_events_scope ON recovery_events(account_id,source_id,id DESC);
