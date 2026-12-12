-- Opt-in mapping; existing destinations, receipts and sessions are unchanged.
CREATE TABLE destination_routes (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 label text NOT NULL CHECK(length(label) BETWEEN 1 AND 100),
 peer_id bigint NOT NULL UNIQUE CHECK(peer_id<0),
 thread_id bigint CHECK(thread_id>0),
 enabled boolean NOT NULL DEFAULT false,
 all_sources boolean NOT NULL DEFAULT false,
 source_ids bigint[] NOT NULL DEFAULT '{}',
 verified_bot_id bigint NOT NULL,
 verified_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE deliveries ADD COLUMN routing_id bigint REFERENCES destination_routes(id);
