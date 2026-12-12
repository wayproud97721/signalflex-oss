-- Owner-chosen source order (drag and drop on the Sources page): smaller comes first.
ALTER TABLE sources ADD COLUMN sort_order integer NOT NULL DEFAULT 1000000;
UPDATE sources SET sort_order = id;
