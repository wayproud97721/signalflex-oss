# Configuration

Copy [the environment template](../.env.example) once to a private `.env` at the repository root for Compose. Use distinct values for every installation. Standalone processes need variables injected into the process environment.

## Required values for password mode

| Name | What to supply |
| --- | --- |
| `POSTGRES_PASSWORD` | Compose only. Use a new random URL-safe password without URL delimiters. Compose constructs the app connection string. |
| `DATABASE_URL` | Standalone processes only. A PostgreSQL connection string for a dedicated database with migration privileges. |
| `AUTH_MODE` | `password` for built-in registration and owner approval. |
| `PUBLIC_ORIGIN` | The exact HTTPS origin users visit, including a nonstandard port if applicable. Omit paths and the trailing slash. |
| `OWNER_EMAIL` | An address the owner controls. Keep the address stable after registration. |
| `OWNER_SETUP_CODE` | A separate high-entropy bootstrap secret used during first owner registration. Clear it afterward. |
| `SESSION_ENCRYPTION_KEY` | A persistent Fernet key. Existing encrypted credentials require the original key. |

Use a password manager to generate credentials. To generate a URL-safe password or setup code in a private terminal, run the first command separately for each value. The second generates a Fernet-compatible key from 32 random bytes.

```sh
python -c "import secrets; print(secrets.token_urlsafe(32))"
python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Never capture this output in logs or paste it into issues. Back up the encryption key separately. A replacement key cannot decrypt existing values.

## Workspace settings

The owner changes these in the dashboard. They take effect without editing `.env`. Back up the database before upgrading an existing installation. See [migrations 046–049](DATABASE_SCHEMA.md#reporting-and-cleanup).

| Where | What to set |
| --- | --- |
| Automation → Destinations | Choose Main and any extra groups. For an exact copy, choose Full and allow all content types on the source filter. Extra groups receive Direct copies only. |
| AI → Connections and Restricted channels | Configure a free OpenRouter model (`openrouter/free` or a model ending in `:free`). Enable analysis only for sources you have permission to process. Use a vision-capable model for charts. |
| Settings → Notifications & recovery | **Send daily summary** starts on. It sends a Bangla recap to Main at 23:59 Dhaka time. **Main group cleanup age** defaults to 360 minutes. Set it to 0 to stop Main checks or choose 1–1440 minutes. |
| Settings → Storage & cleanup → Cleanup rules | Server checks run every 6 or 12 hours (default 6). Minimum age is 12–168 hours (default 12). **Check Main every 6 hours** starts on. |

**Deletion is off by default.** Leave **Server dry run** and **Main dry run** checked while reviewing the [previews](OPERATIONS.md#cleanup-previews). The first controls database history and abandoned temporary files. The second controls eligible bot posts in Main. Neither removes posts from extra groups.

## Optional settings

- Configure Telegram application credentials, collector sessions, the delivery bot, private groups and AI connections through the dashboard. `TELEGRAM_MAX_PENDING_LOGINS` limits concurrent pending logins.
- Optional notification settings include `ALERT_BOT_TOKEN`, `ALERT_CHAT_ID`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_FROM` and `HEARTBEAT_URL`. Treat webhook URLs as secrets.
- For an existing Access installation see [authentication](AUTH.md). For signed exports see [PilotX](PILOTX-WEBHOOK.md). Keep unused integrations disabled.

After editing `.env` run `docker compose up -d --force-recreate app`. Changing a password in `.env` does not change credentials in an initialized PostgreSQL volume. Plan database credential rotation separately.
