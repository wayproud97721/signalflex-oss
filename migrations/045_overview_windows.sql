-- Time-window counts and top sources avoid reading old message bodies.
CREATE INDEX messages_captured_at_idx ON messages(captured_at) INCLUDE (source_id,id);
