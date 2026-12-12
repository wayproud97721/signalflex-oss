# Database schema

The numbered [SQL migrations](../migrations) define the schema. The migration runner checks the applied sequence and checksums. Use a new migration for a change and preserve existing migration bytes.

| Area | Principal records |
| --- | --- |
| Identity | `team_users`, `auth_sessions`, `team_invites`, `account_assignments` |
| Collection | `accounts`, `account_sessions`, `sources`, `account_sources`, `checkpoints` |
| Content | `messages`, `message_revisions`, `deliveries`, `edit_jobs` |
| Routing | `destination_routes`, `direct_media_policies`, `app_settings` |
| AI | `ai_jobs`, `ai_connections`, `ai_calls`, `ai_source_checkpoints` |
| Monitoring | `alerts`, `audit_events`, `recovery_runs`, `infra_samples` |
| Export | `pilotx_export_activation`, `pilotx_export_identities` and the two export receipt tables |

The main destination is configured through settings. Additional groups have route IDs. A direct policy belongs to a source and a nullable route ID. An absent policy inherits the existing default. An empty allowlist blocks all types for that pair.

Treat the entire database as sensitive. Encryption of individual credentials does not conceal message content, memberships or audit history. For a new table, review [backup coverage](../scripts/backup_common.py), permissions and retention, then exercise a [restore](BACKUP_RESTORE.md).
