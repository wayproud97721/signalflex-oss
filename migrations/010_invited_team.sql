CREATE TABLE team_users (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 email text UNIQUE NOT NULL,
 role text NOT NULL CHECK(role IN ('owner','manager','member')),
 active boolean NOT NULL DEFAULT true,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX team_single_owner ON team_users(role) WHERE role='owner';
ALTER TABLE accounts ADD COLUMN owner_user_id bigint REFERENCES team_users(id);
CREATE TABLE account_assignments (
 user_id bigint REFERENCES team_users(id),
 account_id bigint REFERENCES accounts(id),
 PRIMARY KEY(user_id,account_id)
);
CREATE TABLE team_invites (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 email text NOT NULL,
 role text NOT NULL CHECK(role IN ('manager','member')),
 token_hash text UNIQUE NOT NULL,
 expires_at timestamptz NOT NULL,
 consumed_at timestamptz,
 revoked_at timestamptz,
 created_by bigint NOT NULL REFERENCES team_users(id),
 created_at timestamptz NOT NULL DEFAULT now()
);
