-- Separate AI replica engine for owner-supplied, authorized inputs only.
-- It has no foreign key to messages/deliveries: collected channel signals never
-- enter this table, and the regular bot pipeline never reads it.
CREATE TABLE ai_jobs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by bigint REFERENCES team_users(id) ON DELETE SET NULL,
    origin text NOT NULL DEFAULT 'owner_upload' CHECK (origin IN ('owner_upload')),
    authorized_confirmed boolean NOT NULL CHECK (authorized_confirmed),
    source_label text NOT NULL CHECK (length(source_label) BETWEEN 1 AND 200),
    input_text text CHECK (input_text IS NULL OR length(input_text) <= 8000),
    image bytea,
    image_mime text CHECK (image_mime IS NULL OR image_mime IN ('image/png','image/jpeg','image/webp')),
    image_sha256 text,
    input_sha256 text NOT NULL,
    reconstruct_chart boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN
        ('queued','processing','needs_review','approved','sending','delivered','uncertain','rejected','failed')),
    method text CHECK (method IN ('rule_parser','ai','ai_double_check')),
    model text,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    extraction jsonb,
    issues jsonb NOT NULL DEFAULT '[]',
    output_text text CHECK (output_text IS NULL OR length(output_text) <= 4096),
    output_kind text CHECK (output_kind IN ('text','original_image','reconstructed_chart')),
    last_error text,
    reviewed_by bigint REFERENCES team_users(id) ON DELETE SET NULL,
    reviewed_at timestamptz,
    destination_peer_id bigint CHECK (destination_peer_id < 0),
    destination_thread_id bigint CHECK (destination_thread_id > 0),
    destination_message_ids bigint[] NOT NULL DEFAULT '{}',
    delivered_at timestamptz,
    CHECK (input_text IS NOT NULL OR image IS NOT NULL),
    CHECK ((image IS NULL) = (image_mime IS NULL))
);
CREATE INDEX ai_jobs_queue ON ai_jobs(status, next_attempt_at) WHERE status IN ('queued','approved','processing','sending');
CREATE INDEX ai_jobs_created ON ai_jobs(created_at DESC);
-- The same authorized input is processed once while an earlier copy is still open or delivered.
CREATE UNIQUE INDEX ai_jobs_input_once ON ai_jobs(input_sha256)
    WHERE status NOT IN ('rejected','failed');

CREATE TABLE ai_usage (
    day date NOT NULL,
    model text NOT NULL,
    requests integer NOT NULL DEFAULT 0,
    succeeded integer NOT NULL DEFAULT 0,
    failed integer NOT NULL DEFAULT 0,
    quota_hits integer NOT NULL DEFAULT 0,
    input_tokens bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (day, model)
);
-- Alert severity for ai_* kinds is defined in 025_alert_digest.sql.
