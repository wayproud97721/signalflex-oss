CREATE TABLE pilotx_export_activation (
    singleton boolean PRIMARY KEY CHECK(singleton),
    started_at timestamptz NOT NULL
);
CREATE TABLE pilotx_export_receipts (
    message_id bigint NOT NULL,
    revision integer NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(message_id,revision)
);
