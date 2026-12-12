-- Store discrete entries separately from zones. Preserve target numbers
-- even when an earlier target has no readable price.
ALTER TABLE signal_ledger
    ADD COLUMN entry_prices varchar(32)[] NOT NULL DEFAULT '{}',
    ADD COLUMN entry_numbers integer[] NOT NULL DEFAULT '{}',
    ADD COLUMN take_profit_numbers integer[] NOT NULL DEFAULT '{}';
