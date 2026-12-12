# Troubleshooting

| Symptom | First checks |
| --- | --- |
| No browser connection | Compose exposes the app inside its network. Check the HTTPS proxy or the local override in [installation](INSTALLATION.md). |
| Sign-in loops | Match `PUBLIC_ORIGIN` exactly to the browser origin. Check HTTPS and cookie handling. Confirm the selected authentication mode. |
| Signed in but denied | Ask the workspace owner to check approval, active status and account assignments. |
| Readiness fails | Check database connectivity, migration errors and available storage. Review [deployment probes](DEPLOYMENT_GUIDE.md). |
| Reads work but writes return 503 | Check active worker ownership and allow standby takeover to finish. |
| New source shows no history | New selections start at the current tip. Check a new permitted post, source enablement and collector authorization. |
| Caption appears without its image | Check the group default and the direct filter for that particular source. Verify Telegram permissions and attachment type. |
| An AI post is slow | Check provider calls, quota pauses, image checks, pending review and delivery status independently. |
| Duplicate risk after a timeout | Check for actual copies in the destination before retrying. See [operations](OPERATIONS.md). |
| Existing settings cannot be decrypted | Verify that the original session encryption key is present. Do not generate a replacement as a troubleshooting step. |

For a reproducible report include the software revision, sanitized error category, expected behavior and a synthetic example. Keep raw logs, environment files, message bodies, account identifiers and credentials out of issues. Follow [private reporting](../SECURITY.md) for potential security problems.
