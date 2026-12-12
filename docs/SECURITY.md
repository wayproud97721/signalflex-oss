# Security model

See [private reporting](../SECURITY.md) to report a vulnerability. This guide describes the system boundaries for operators and contributors.

## Access and data

- The landing page, sign-in and registration pages are public entry points. The browser can load the dashboard shell without authority to read workspace data. Enforce membership, role and account scope on the server.
- Password sessions use HttpOnly cookies. Keep HTTPS and secure cookie defaults. Configure the exact origin and ensure the reverse proxy handles forwarded headers safely.
- Telegram sessions, provider keys and bot credentials require the application encryption key. Keep that key out of images, logs and database archives. The database also stores sensitive content and metadata that require separate access controls.
- A collector reads selected channels and groups through an authorized Telegram account. A separate bot sends direct copies. Restrict bot membership and permissions and verify each destination before enabling sends.
- AI providers and the optional [PilotX exporter](PILOTX-WEBHOOK.md) are external recipients. Evaluate authorization, privacy and retention independently for each. Telegram filters do not define export policy.

## Review before deployment

Test anonymous access, pending approval, revoked access, cross-account reads and owner-only writes using synthetic identities. Review any new sensitive fields in logs, API responses and backups. Verify [restore isolation](BACKUP_RESTORE.md) before relying on backup coverage.

If a credential is exposed, isolate the affected integration, notify the responsible operator privately and rotate or revoke the credential with its issuer. Review sessions and access records. Removing a file from the latest commit does not remove it from Git history, clones, artifacts or cached copies.
