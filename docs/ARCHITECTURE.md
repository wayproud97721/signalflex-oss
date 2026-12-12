# Architecture

The application serves a React SPA, a FastAPI API and asynchronous workers from one runtime. PostgreSQL coordinates ownership and holds durable state.

```text
Browser → HTTPS proxy → FastAPI ↔ PostgreSQL
                             ↕
Telegram sources → Collectors → Direct jobs → Bot → Private groups
                    AI watcher → AI jobs → Review → Bot → Main group
PostgreSQL → Optional PilotX exporter → Authorized HTTPS receiver
```

## A direct post

1. Telethon events wake the collector. Ordered recovery reads from the source checkpoint and groups album members.
2. The capture transaction stores a message and revision, creates delivery rows for the main group and eligible extra routes, and advances the checkpoint. A duplicate capture does not fan out another set of copies.
3. The sender checks the destination binding and content policy. It retrieves permitted attachments and uses the configured bot to send. A collector session does not act as a destination bot.
4. Receipt IDs link deliveries and revisions. A separate edit worker reconciles changes. Missing acknowledgements can leave an uncertain outcome that requires human review.

## Optional processing

The AI watcher reads opted-in sources and queues inputs separately. Provider selection, verification, review and sending happen at distinct stages. Provider settings can affect latency and cost. Direct media filters apply to direct Telegram copies only.

The [PilotX exporter](PILOTX-WEBHOOK.md) is a separate process with independent receipts and an activation boundary. Its authorization requirements differ from Telegram mapping.

## Runtime boundaries

The [application entry point](../signalflex/api.py) starts the runtime and health monitoring. Database locks coordinate active workers during replacement. A standby may answer reads while rejecting changes. See [schema](DATABASE_SCHEMA.md), [authentication](AUTH.md) and [operations](OPERATIONS.md).
