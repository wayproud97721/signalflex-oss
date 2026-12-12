CREATE TABLE app_settings (key text PRIMARY KEY,value text NOT NULL);
CREATE TABLE account_sessions (
  account_id bigint PRIMARY KEY REFERENCES accounts(id),
  encrypted_session text NOT NULL,
  telegram_user_id bigint UNIQUE NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
