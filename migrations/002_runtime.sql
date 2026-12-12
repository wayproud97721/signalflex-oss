ALTER TABLE deliveries ADD COLUMN claimed_at timestamptz;
ALTER TABLE deliveries ADD CONSTRAINT deliveries_status_check
  CHECK (status IN ('pending','sending','delivered','uncertain','failed'));
CREATE UNIQUE INDEX accounts_secret_unique ON accounts(session_secret_ref);
