# Deployment guide

Start with [installation](INSTALLATION.md) for a new instance.

## Network and ownership

Keep PostgreSQL and the application port private. Use a trusted reverse proxy with TLS. Preserve the browser host, set the expected public origin, and prevent untrusted requests from supplying proxy identity headers. Keep database and runtime credentials outside images, logs and version control.

The [Compose stack](../compose.yaml) includes the application and PostgreSQL. It does not provision DNS, a reverse proxy, certificates or an export receiver. Each independent workspace needs its own database and encryption keys. Start with one app process.

## Check a rollout

| Probe | Meaning |
| --- | --- |
| `GET /health/live` | The API process responds. |
| `GET /health/ready` | The database and runtime can answer the readiness check. A standby can pass. |
| `GET /health/worker` | The instance holds the runtime lock and is running or waiting for configuration. |

Verify that a signed-out browser cannot read `/api/session` or `/api/overview`. In password mode confirm that a pending test account cannot open workspace APIs. Check routing with synthetic messages in an isolated workspace. Avoid sharing health or deployment logs publicly.

## Upgrade

1. Review the exact revision, migrations and changes to required environment variables. Validate on an isolated copy with external effects disabled.
2. Create a [backup](BACKUP_RESTORE.md) and verify its restore. Keep the prior build and its matching configuration available.
3. Deploy the reviewed revision using `docker compose up -d --build`. The image runs migrations before serving the application.
4. Check the probes, worker ownership, account state, queue and unresolved alerts. Verify a controlled delivery before expanding use.

If migration or ownership checks fail, hold deployment and investigate. Do not repeatedly launch workers against a failing schema. A prior image may require restoration of the matching database into a separate environment. Reconcile receipts before allowing sends from recovered state.
