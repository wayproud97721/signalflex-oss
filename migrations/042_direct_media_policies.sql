-- Explicit opt-ins per Direct source and destination. NULL route_id is the main group.
-- No row follows the existing delivery mode. An empty array blocks every kind.
CREATE TABLE direct_media_policies (
    source_id bigint NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    route_id bigint REFERENCES destination_routes(id) ON DELETE CASCADE,
    allowed text[] NOT NULL CHECK (
        cardinality(allowed) <= 9
        AND allowed <@ ARRAY['text','photo','gif','sticker','video','document','audio','poll','other']::text[]
    ),
    UNIQUE NULLS NOT DISTINCT (source_id, route_id)
);
CREATE INDEX direct_media_policies_route ON direct_media_policies(route_id);
