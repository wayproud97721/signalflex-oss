# Operations

## Follow a message

1. Check **Destinations** for the source, its collector and the intended group. Verify whether the source uses Direct or AI. Check the content filter on each direct route.
2. In **Message history**, compare the posted, captured and delivered times. A receipt records the Telegram acknowledgement. Verify the actual copy when checking formatting or attachments.
3. Use **Delivery queue** for incomplete or failed jobs and **Edit synchronization** for later source changes.
4. For an AI post, compare its job status with the provider calls. A second image check can run in parallel. When another eligible connection is available, an error or five-second timeout moves that call to the next provider. The final provider can take longer. A pinned or free-only configuration can narrow the available choices.

## Handle exceptions

| Outcome | Operator action |
| --- | --- |
| Pending | Check collection, the destination and the next retry time. Allow Telegram rate limits to expire. |
| Skipped | Inspect the source and destination filter. Check whether the post had any allowed content. |
| Incomplete | Inspect the reported media type and check the original before requesting a retry. |
| Uncertain | Inspect the destination. Reconcile confirmed message IDs in order. Avoid automatic replay. |
| Failed | Correct the cause, verify the original route and use an eligible retry only after checking for a copy. |

A group change may leave an old route awaiting review. Confirm the exact original group, topic and sender before restoring a route. Keep receipts for previous messages.

## Routine checks

Review unresolved alerts, recovery checkpoints, storage growth and retention settings. Test a [restore](BACKUP_RESTORE.md) before changing retention or clearing history. Use synthetic data when sharing [diagnostics](TROUBLESHOOTING.md).
