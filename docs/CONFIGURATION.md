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

## Optional settings

- Configure Telegram application credentials, collector sessions, the delivery bot, private groups and AI connections through the dashboard. `TELEGRAM_MAX_PENDING_LOGINS` limits concurrent pending logins.
- Optional notification settings include `ALERT_BOT_TOKEN`, `ALERT_CHAT_ID`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_FROM` and `HEARTBEAT_URL`. Treat webhook URLs as secrets.
- For an existing Access installation see [authentication](AUTH.md). For signed exports see [PilotX](PILOTX-WEBHOOK.md). Keep unused integrations disabled.

After editing `.env` run `docker compose up -d --force-recreate app`. Changing a password in `.env` does not change credentials in an initialized PostgreSQL volume. Plan database credential rotation separately.
