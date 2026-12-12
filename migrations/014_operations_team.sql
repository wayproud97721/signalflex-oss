ALTER TABLE deliveries DROP CONSTRAINT deliveries_status_check;
ALTER TABLE deliveries ADD CONSTRAINT deliveries_status_check CHECK(status IN ('pending','sending','delivered','uncertain','failed','incomplete','skipped'));
ALTER TABLE team_users ADD COLUMN display_name text NOT NULL DEFAULT '';
ALTER TABLE team_users ADD COLUMN last_active_at timestamptz;
ALTER TABLE team_users ADD COLUMN suspended boolean NOT NULL DEFAULT false;
ALTER TABLE team_invites ADD COLUMN display_name text NOT NULL DEFAULT '';
ALTER TABLE team_invites ADD COLUMN account_ids bigint[] NOT NULL DEFAULT '{}';
