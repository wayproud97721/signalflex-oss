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

## Reporting and cleanup

| Migration | What it changes |
| --- | --- |
| [046](../migrations/046_signal_ledger.sql) | Adds `source_reply_id` to messages and AI jobs. `signal_ledger` stores structured facts per Main receipt for 30 days. `daily_summary_runs` claims one report date and tracks the receipts for its parts. |
| [047](../migrations/047_cleanup_stats.sql) | Adds AI call attribution and cleanup markers. Backfills `stats_messages`, `stats_deliveries`, `stats_edit_jobs`, `stats_ai_jobs` and `stats_ai_calls`. Triggers preserve final facts in the transaction that deletes raw rows. |
| [048](../migrations/048_restricted.sql) | Adds `last_polled_at` to AI checkpoints and `sender_trusted` to AI jobs. `ai_source_drops` records source and message IDs, time and reason without the chat text. |
| [049](../migrations/049_main_reports.sql) | Scopes `main_deliveries` and `main_analyses` to Main. Matching peer and topic keeps former extra routes out even if their route ID is cleared. Analyses awaiting a destination remain visible. |

[050](../migrations/050_numbered_levels.sql) adds discrete entry prices and original entry and target numbers to `signal_ledger`. Separate entries stay separate. A missing TP2 does not change the label of TP3. Older rows keep their existing prices and sequential target labels.

The `metric_*` views combine current rows and archived facts once. Exact timestamps keep rolling windows and percentiles reproducible. `metric_model_hours` groups calls by model and Dhaka hour. Reporting facts and `ai_usage` have no scheduled expiry. Raw messages and images are excluded from the reporting tables.

Permanent source deletion keeps report totals by default. The owner can explicitly remove test activity while deleting an archived source. Check the source ID, peer ID and counts before typing its name. This exception uses only the source ID and linked message and job IDs. It removes the ledger and matching reporting facts after the archive triggers finish, in the same transaction. Unlinked calls, quota accounting in `ai_usage` and already posted summaries stay unchanged. The audit event records the source ID and counts.

The dashboard stores `daily_summary_enabled` and `cleanup_policy` in `app_settings`. Cleanup authorization is separate from the flags. The [restore tool](../scripts/restore.py) invalidates authorization and the Main binding on an isolated restore.

Treat the entire database as sensitive. Encryption of individual credentials does not conceal message content, memberships or audit history. For a new table, review [backup coverage](../scripts/backup_common.py), permissions and retention, then exercise a [restore](BACKUP_RESTORE.md).
