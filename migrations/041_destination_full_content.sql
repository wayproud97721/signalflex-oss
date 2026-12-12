-- Secondary destinations may receive full messages (images, albums, stickers) and all sources.
-- Existing routes keep their text-only behavior.
ALTER TABLE destination_routes ADD COLUMN full_content boolean NOT NULL DEFAULT false;
