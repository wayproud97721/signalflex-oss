ALTER TABLE deliveries ADD COLUMN expected_message_count integer
    CHECK (expected_message_count BETWEEN 1 AND 100);
ALTER TABLE deliveries DROP CONSTRAINT destination_message_ids_valid;
ALTER TABLE deliveries ADD CONSTRAINT destination_message_ids_valid
CHECK (cardinality(destination_message_ids)<=100
    AND array_position(destination_message_ids,NULL) IS NULL
    AND 0 < ALL(destination_message_ids));
