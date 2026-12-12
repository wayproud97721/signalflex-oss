CREATE TABLE infra_samples (
    sampled_at timestamptz PRIMARY KEY,
    host_cpu real,
    host_iowait real,
    host_steal real,
    host_memory real,
    host_disk real,
    load_1m real,
    net_rx_bps double precision,
    net_tx_bps double precision,
    app_cpu real,
    top_containers jsonb NOT NULL DEFAULT '[]'::jsonb
);
