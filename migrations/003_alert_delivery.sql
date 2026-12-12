CREATE TABLE alert_notifications (
  alert_id bigint NOT NULL REFERENCES alerts(id),
  channel text NOT NULL CHECK(channel IN ('telegram','email')),
  sent_at timestamptz,
  attempt_count integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text,
  PRIMARY KEY(alert_id,channel)
);
