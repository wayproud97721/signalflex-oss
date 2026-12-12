ALTER TABLE sources ADD CONSTRAINT source_group_peer CHECK(telegram_peer_id<0);
ALTER TABLE deliveries ADD CONSTRAINT destination_group_peer CHECK(destination_peer_id<0);
