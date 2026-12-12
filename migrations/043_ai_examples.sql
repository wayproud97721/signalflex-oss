-- No examples are created automatically. Only owner-approved, encrypted text
-- pairs are stored. Deleting a source must never turn its examples global.
CREATE TABLE ai_examples (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_by bigint NOT NULL REFERENCES team_users(id) ON DELETE CASCADE,
    source_id bigint REFERENCES sources(id) ON DELETE CASCADE,
    input_text text NOT NULL,
    approved_output text NOT NULL,
    notes text,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ai_examples_enabled ON ai_examples(source_id, updated_at DESC, id DESC) WHERE enabled;
-- Keep historical identifiers when the owner removes the example itself.
ALTER TABLE ai_calls ADD COLUMN example_ids bigint[] NOT NULL DEFAULT '{}';
