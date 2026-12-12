-- Older destinations never recorded their discovery account. Leave them
-- unassigned until the owner explicitly chooses an account for verification.
ALTER TABLE destination_routes
    ADD COLUMN discovery_account_id bigint REFERENCES accounts(id) ON DELETE SET NULL;
