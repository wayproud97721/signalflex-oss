ALTER TABLE messages ADD COLUMN telegram_grouped_id bigint;
ALTER TABLE messages ADD CONSTRAINT messages_source_group_unique UNIQUE(source_id,telegram_grouped_id);
