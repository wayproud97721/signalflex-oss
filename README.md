<p align="center"><img src="dashboard/public/signalflex-logo.png" width="88" height="88" alt="SignalFlex logo"></p>

# SignalFlex

[![Tests](https://github.com/wayproud97721/signalflex-oss/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/wayproud97721/signalflex-oss/actions/workflows/test.yml) [![License MIT](https://img.shields.io/badge/license-MIT-2563EB)](LICENSE) [![Python 3.12](https://img.shields.io/badge/Python-3.12-3476EF)](docs/TESTING.md) [![Node 22](https://img.shields.io/badge/Node-22-15803D)](docs/TESTING.md)

Self-host a workspace for routing messages from Telegram channels and groups you have permission to monitor. Connect a collector account, select sources, and use a bot to send copies to private groups or forum topics. Review what arrived, what was skipped and which deliveries need attention.

[Getting started](docs/GETTING_STARTED.md) · [API reference](docs/API.md) · [Security](SECURITY.md) · [MIT license](LICENSE)

![SignalFlex landing page with a sample Overview dashboard](docs/screenshots/landing.png)

## Inside the workspace

| Overview | Destinations |
| --- | --- |
| ![Overview with synthetic delivery metrics](docs/screenshots/overview.png) | ![Source routing and destination controls with synthetic data](docs/screenshots/destinations.png) |

- **Exact-copy groups** receive the original text, formatting and supported media from selected sources. Set a filter for each source and group to allow specific types, send text only or block the pair.
- **Restricted sources** need separate permission. With AI enabled, SignalFlex filters member chat and sends analysis to Main only. Review uncertain results before approval.
- **Reports** show Main deliveries, Direct and AI timing, tokens and costs for the last 24 hours, 7 days, 30 days, all time or custom dates. Copies to extra groups appear in the queue without inflating totals.
- **Daily summary** posts a Bangla recap to Main at 11:59 PM Dhaka time. Preview the signals and reported outcomes in Settings.
- **Cleanup** starts in dry run for both server history and Main. Deletion stays off until the owner [enables each mode separately](docs/OPERATIONS.md#cleanup-previews).
- **Delivery history** tracks receipts, revisions and retries. Ambiguous outcomes require review before any resend.
- **Team access** lets an owner approve accounts and assign responsibilities.

![AI review queue with synthetic image and text jobs awaiting approval](docs/screenshots/ai-review.png)

Use only content you have permission to process and share. Verify generated analysis independently. SignalFlex does not execute trades.

## Quick start with Docker Compose

Use Docker with Compose v2, a private directory and a trusted HTTPS reverse proxy. The included Compose file keeps both services off host ports.

```sh
git clone https://github.com/wayproud97721/signalflex-oss.git
cd signalflex-oss
umask 077
cp .env.example .env
```

Set `POSTGRES_PASSWORD`, `OWNER_EMAIL`, `OWNER_SETUP_CODE`, `PUBLIC_ORIGIN` and `SESSION_ENCRYPTION_KEY` using the [configuration guide](docs/CONFIGURATION.md). Set `AUTH_MODE=password` for owner approval. Compose supplies `DATABASE_URL`.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

Route HTTPS to `app:8000` from a proxy on the Compose network. For a host proxy or local evaluation, follow [installation](docs/INSTALLATION.md). Register at `/signup` with the owner email and setup code. Remove the setup code after registration and recreate the app container.

## How it works

The React dashboard and FastAPI service share an origin. Telethon collectors read selected sources. PostgreSQL stores checkpoints and delivery jobs. The sender uses the Telegram Bot API and records receipts. AI jobs and optional [PilotX exports](docs/PILOTX-WEBHOOK.md) have separate processing paths.

[Architecture](docs/ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT_GUIDE.md) · [Backup and restore](docs/BACKUP_RESTORE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

## Development and testing

Use Python 3.12, Node.js 22 and PostgreSQL 17. Set up an isolated environment and disposable test databases as described in [testing](docs/TESTING.md).

```sh
python -m pip install -c constraints-tested.txt -e '.[test]'
npm --prefix dashboard ci
python -m pytest -q
python -m scripts.verify_pilotx_export
npm --prefix dashboard test
npm --prefix dashboard run build
```

Read the [contribution guide](CONTRIBUTING.md) and [code of conduct](CODE_OF_CONDUCT.md) before opening a pull request. Report vulnerabilities [privately](SECURITY.md).
