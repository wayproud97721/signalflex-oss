-- Several saved AI connections (OpenAI, Anthropic, OpenRouter, Gemini, custom
-- gateways). One is primary; others may be ordered fallbacks. API keys and extra
-- headers live encrypted in `secret` (application key, never in backups as plain text).
CREATE TABLE ai_connections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    provider text NOT NULL CHECK (provider IN ('gemini','openai','anthropic','openrouter','custom')),
    api_format text NOT NULL CHECK (api_format IN ('gemini','openai','anthropic')),
    base_url text CHECK (base_url IS NULL OR base_url LIKE 'https://%'),
    auth_style text NOT NULL DEFAULT 'default' CHECK (auth_style IN ('default','bearer','x-api-key','both','api-key')),
    model text NOT NULL CHECK (length(model) BETWEEN 1 AND 150),
    secret text NOT NULL,
    key_hint text NOT NULL DEFAULT '',
    header_names text[] NOT NULL DEFAULT '{}',
    role text NOT NULL DEFAULT 'off' CHECK (role IN ('primary','fallback','off')),
    fallback_rank integer NOT NULL DEFAULT 100,
    price_input_per_mtok numeric(12,6) CHECK (price_input_per_mtok IS NULL OR price_input_per_mtok >= 0),
    price_output_per_mtok numeric(12,6) CHECK (price_output_per_mtok IS NULL OR price_output_per_mtok >= 0),
    status text NOT NULL DEFAULT 'untested' CHECK (status IN ('untested','ok','error','quota','unavailable')),
    status_message text,
    last_checked_at timestamptz,
    last_ok_at timestamptz,
    last_error_at timestamptz,
    last_latency_ms integer,
    consecutive_failures integer NOT NULL DEFAULT 0,
    paused_until timestamptz,
    models jsonb NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX ai_connections_name ON ai_connections(lower(name));
CREATE UNIQUE INDEX ai_connections_one_primary ON ai_connections(role) WHERE role='primary';

-- One row per AI request: who answered, tokens, actual cost and the exact error.
CREATE TABLE ai_calls (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    connection_id bigint REFERENCES ai_connections(id) ON DELETE SET NULL,
    connection_name text NOT NULL,
    provider text NOT NULL,
    model text NOT NULL,
    purpose text NOT NULL DEFAULT 'extraction',
    ok boolean NOT NULL,
    is_test boolean NOT NULL DEFAULT false,
    fallback boolean NOT NULL DEFAULT false,
    error_kind text,
    error_message text,
    http_status integer,
    input_tokens integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0,
    cost_usd numeric(14,8),
    cost_source text NOT NULL DEFAULT 'unknown' CHECK (cost_source IN ('provider','price','unknown')),
    latency_ms integer
);
CREATE INDEX ai_calls_at ON ai_calls(at DESC);
CREATE INDEX ai_calls_connection ON ai_calls(connection_id, at DESC);

-- Status changes per connection: failures, recoveries, tests and owner edits.
CREATE TABLE ai_connection_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    connection_id bigint REFERENCES ai_connections(id) ON DELETE SET NULL,
    connection_name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('created','updated','deleted','role_changed','test_ok','test_failed','error','recovered','fallback_used')),
    message text
);
CREATE INDEX ai_connection_events_at ON ai_connection_events(at DESC);
