ALTER TABLE deliveries ADD COLUMN destination_message_ids bigint[] NOT NULL DEFAULT '{}';
UPDATE deliveries SET destination_message_ids=ARRAY[destination_message_id]
WHERE destination_message_id IS NOT NULL;
ALTER TABLE deliveries ADD CONSTRAINT destination_message_ids_valid
CHECK (cardinality(destination_message_ids)<=10
    AND array_position(destination_message_ids,NULL) IS NULL
    AND 0 < ALL(destination_message_ids));
