# Backup and restore

The logical backup utility creates an authenticated encrypted archive of the supported application tables with migration checksums, row counts and sequence information. The snapshot includes private messages, identities and stored credentials. Keep it outside the checkout and Docker build context. Never attach it to an issue or workflow run.

## Create a backup

Use a trusted host with the matching checkout and Python dependencies. Supply `DATABASE_URL` and a dedicated Fernet `BACKUP_ENCRYPTION_KEY` through a private environment manager. Keep the backup key separate from the archive and from `SESSION_ENCRYPTION_KEY`. Recovery of encrypted application settings requires the original session encryption key.

```sh
umask 077
mkdir -p "$HOME/private-backups"
python -m scripts.backup "$HOME/private-backups/workspace.sfbak"
```

Choose a new name each time. The script refuses overwrites and checks the supported schema. The logical snapshot has a 256 MiB safety limit. For larger databases, use a separately tested PostgreSQL backup strategy with encryption, restricted access and a restore drill.

## Validate a restore

1. Provision an isolated PostgreSQL instance of the same major version. Block outbound delivery, AI and webhook access. Do not point running services at this instance.
2. Supply `RESTORE_ADMIN_DSN` for that instance with permission to create a database. Use the original `BACKUP_ENCRYPTION_KEY` and matching trusted migrations.
3. Choose a fresh database name starting with `signalflex_restore_` followed by 8–40 lowercase letters, digits or underscores.

```sh
python -m scripts.restore "$HOME/private-backups/workspace.sfbak" --new-database signalflex_restore_example01
```

The tool refuses an existing destination. It validates the archive, uses local migration SQL, checks columns and row counts, restores sequence state and sets forwarding off with external effects suspended. A failed restore can leave a partial validation database. Investigate privately and use a new name for the next drill.

Confirm the isolated result, inspect recent receipt and checkpoint consistency, and verify recoverability of encrypted settings in a controlled environment. Treat any restored user sessions as sensitive. Production cutover requires a separate recovery plan to avoid replay or duplicate delivery.

[Backup implementation](../scripts/backup.py) · [Restore implementation](../scripts/restore.py) · [Archive validation](../scripts/backup_common.py)
