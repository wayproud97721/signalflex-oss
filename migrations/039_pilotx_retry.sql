-- Durable retries and terminal receipts do not alter Telegram delivery state.
ALTER TABLE pilotx_export_receipts
    ADD COLUMN status text NOT NULL DEFAULT 'accepted' CHECK(status IN ('accepted','retry','failed')),
    ADD COLUMN reason_code text,
    ADD COLUMN attempt_count integer NOT NULL DEFAULT 0 CHECK(attempt_count>=0),
    ADD COLUMN retry_after timestamptz;
ALTER TABLE pilotx_ai_export_receipts
    ADD COLUMN status text NOT NULL DEFAULT 'accepted' CHECK(status IN ('accepted','retry','failed')),
    ADD COLUMN reason_code text,
    ADD COLUMN attempt_count integer NOT NULL DEFAULT 0 CHECK(attempt_count>=0),
    ADD COLUMN retry_after timestamptz;
