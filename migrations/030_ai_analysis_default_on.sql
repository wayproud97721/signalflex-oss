-- Owner's rule (26 Nov 2026): every copy-restricted source added from now on gets the
-- same short AI analysis automatically. The watcher only reads sources that are both
-- copy-restricted and switched on, so the default only matters for restricted ones.
-- Existing sources keep the switch the owner set; it can still be turned off per source.
ALTER TABLE sources ALTER COLUMN ai_analysis SET DEFAULT true;
