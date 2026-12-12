ALTER TABLE sources ADD COLUMN copying_restricted boolean NOT NULL DEFAULT false;
ALTER TABLE sources ADD CONSTRAINT restricted_sources_inactive CHECK (NOT copying_restricted OR NOT enabled);
