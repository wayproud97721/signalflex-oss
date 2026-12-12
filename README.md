<p align="center"><img src="dashboard/public/signalflex-logo.png" width="88" height="88" alt="SignalFlex logo"></p>

# SignalFlex

Self-host a workspace for routing messages from Telegram channels and groups you have permission to monitor. Connect a collector account, select sources, and use a bot to send copies to private groups or forum topics. Review what arrived, what was skipped and which deliveries need attention.

[Getting started](docs/GETTING_STARTED.md) · [API reference](docs/API.md) · [Security](SECURITY.md) · [MIT license](LICENSE)

![SignalFlex landing page with a sample Overview dashboard](docs/screenshots/landing.png)

## Inside the workspace

| Overview | Destinations |
| --- | --- |
| ![Overview with synthetic delivery metrics](docs/screenshots/overview.png) | ![Source routing and destination controls with synthetic data](docs/screenshots/destinations.png) |

- **Direct copies** keep the original routing behavior until you choose a filter for a particular source and group. Send text only, keep selected attachments or block that pair.
- **Optional AI analysis** uses configured provider connections and review controls. Restricted sources require separate authorization. AI output goes to the main group.
- **Delivery history** tracks receipts, revisions and retries. Ambiguous outcomes require review before any resend.
- **Team access** lets an owner approve accounts and assign responsibilities.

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
