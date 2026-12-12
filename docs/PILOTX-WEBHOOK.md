# Optional PilotX webhook

PilotX export is disabled by default. The [exporter](../signalflex/pilotx_webhook.py) runs separately from the dashboard and Telegram sender. The default Compose stack does not launch it.

## Decide whether to enable it

The exporter can send source names, original text, timestamps, stable message identifiers, revisions, an attachment indicator, parsed fields and optional AI extraction to another service. The payload does not include the original image bytes. Treat the destination as a separate data recipient.

**Direct destination filters do not control webhook export.** Review every eligible source before enabling export. Never enable it unless the receiver is authorized to process this content, including restricted inputs where applicable. If the permitted scope is narrower than the exporter selection, leave it disabled.

The first activation records a durable boundary. Ordinary export selects revisions created from that boundary for enabled, unarchived sources that allow copying. The restricted job path checks authorization confirmation, source and AI status, extraction availability and job status. Approved or delivered jobs may include available original text. Generated extraction is marked unverified. Re-enabling an existing exporter can pick up eligible records since its original activation.

## Configure a dedicated process

Provide `DATABASE_URL`, `PILOTX_WEBHOOK_ENABLED=true`, `PILOTX_WEBHOOK_URL` for a trusted HTTPS endpoint and `PILOTX_WEBHOOK_SECRET` through a private runtime environment. Use a high-entropy secret unique to this integration. Keep credentials out of URLs and logs. Restrict egress to the intended receiver.

Run `python -m signalflex.pilotx_webhook` from the matching installed checkout. Keep a single supervised exporter per workspace. Disable export during restore drills.

## Receiver contract

The exporter sends JSON with schema `signalflex.signal.v1`. Verify `X-SF-Signature` as the hexadecimal HMAC-SHA256 of the exact concatenation of `X-SF-Timestamp`, a period, `X-SF-Nonce`, a period and the raw request body. Compare in constant time. Apply a timestamp freshness window, reject reused nonces and deduplicate the source, message and version tuple.

Return HTTP 202 for acceptance. A 409 JSON response with `{"reason":"duplicate"}` acknowledges an already accepted revision. Other errors have different outcomes.

- HTTP 401 and 403 mark the affected export failed. Consecutive authentication failures raise an alert at `PILOTX_WEBHOOK_AUTH_ALERT_THRESHOLD` (default 5).
- HTTP 429, server errors and transport failures use a capped exponential backoff. `PILOTX_WEBHOOK_MAX_ATTEMPTS` defaults to 10.
- Other rejected responses are terminal. Redirects are not followed.

Use [the isolated exporter check](TESTING.md) to exercise request signing and receipt handling with mocked HTTP. A local test does not establish authorization for an external receiver.
