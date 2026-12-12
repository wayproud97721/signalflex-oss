-- In-app email/password sign-in with owner approval. Existing members stay approved.
ALTER TABLE team_users ADD COLUMN password_hash text;
ALTER TABLE team_users ADD COLUMN phone text NOT NULL DEFAULT '';
ALTER TABLE team_users ADD COLUMN approval text NOT NULL DEFAULT 'approved'
 CHECK(approval IN ('pending','approved','rejected'));
ALTER TABLE team_users ADD COLUMN approved_at timestamptz;
ALTER TABLE team_users ADD COLUMN approved_by bigint REFERENCES team_users(id) ON DELETE SET NULL;
CREATE TABLE auth_sessions (
 token_hash text PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES team_users(id) ON DELETE CASCADE,
 created_at timestamptz NOT NULL DEFAULT now(),
 last_seen_at timestamptz NOT NULL DEFAULT now(),
 expires_at timestamptz NOT NULL
);
CREATE INDEX auth_sessions_user ON auth_sessions(user_id);
CREATE INDEX auth_sessions_expiry ON auth_sessions(expires_at);
