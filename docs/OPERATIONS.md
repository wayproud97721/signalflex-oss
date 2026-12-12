# Operations

## Follow a message

1. Check **Destinations** for the source, its collector and the intended group. Verify whether the source uses Direct or AI. Check the content filter on each direct route.
2. In **Message history**, compare the posted, captured and delivered times. A receipt records the Telegram acknowledgement. Verify the actual copy when checking formatting or attachments.
3. Use **Delivery queue** for incomplete or failed jobs and **Edit synchronization** for later source changes.
4. For an AI post, compare its job status with the provider calls. A second image check can run in parallel. When another eligible connection is available, an error or five-second timeout moves that call to the next provider. The final provider can take longer. A pinned or free-only configuration can narrow the available choices.

## Check a restricted source

Open **AI → Restricted channels**. Compare the last check with the message checkpoint. A successful poll can advance the check time while the message ID stays still on a quiet source. For a stalled watcher alert, check the collector connection, source access and free model availability before retrying anything.

SignalFlex filters ordinary member chat and accepts eligible signals, market news and administrator posts. An unknown sender is treated as a member. Review uncertain jobs under **AI → Review & history**. Check each marked level against the authorized input. Extra groups never receive this analysis.

## Read a report

In **Overview**, choose 24 hours, 7 days, 30 days, All time or custom dates in Dhaka time. Open **By source** to inspect tokens and cost. The latency card measures Direct deliveries. **AI time** shows AI delivery P95 separately. An info button next to cost counts calls without reported prices.

A post copied to Main and two extra groups contributes one Main delivery. Check **Delivery queue** for all three receipts. Use the time of each event when comparing periods. A post received before midnight may arrive the next day.

## Check the daily summary

In **Settings → Notifications & recovery**, choose **Preview today** to inspect the Bangla summary without sending it. When enabled, the summary runs at 23:59 Dhaka time. Later posts belong to the next report. A missed run can catch up before 02:00. Check the date, status and confirmed parts before investigating a missing report.

A check mark means a target hit was reported. A dash means no hit was confirmed. Open means no update was linked. Updates match by reply first, then by a unique open signal from the same source and symbol. Ambiguous updates appear separately.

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

## Cleanup previews

Open **Settings → Storage & cleanup → Cleanup rules** as owner. Both scheduled
paths start in dry run. Preview buttons always count only. An owner may clear
**Server dry run** or **Main dry run** and save. Each active mode requires
its own confirmation before saving. Cancelling either leaves both unchanged.
Disabling Main checks resets Main to dry run. Changing the bot, group or
topic invalidates the Main binding. Restored and legacy flags do not activate
either cleanup.

- Server preview runs every 6 hours by default. Owners can select 6 or 12
  hours and an age from 12 to 168 hours. The preview counts settled raw
  message history, AI work and abandoned application temporary files. It
  protects pending, uncertain, failed, incomplete and in-flight work, plus
  Main receipts awaiting review. The facts ledger has a 30-day window.
- Main preview checks verified bot receipts every 6 hours. The age defaults to 360 minutes.
  Pin or author uncertainty protects the message. Extra destinations and
  daily summaries are excluded. Pictures needing classification are counted
  separately without sending them to a provider in preview. With removal
  enabled, ambiguous images are kept. The worker considers only receipts
  younger than 46 hours and checks authorship and pin status again before removal.
- Reporting facts stay permanently. The migration backfills typed facts
  without message bodies or images. A cleanup transaction preserves final
  timestamps, status and usage before clearing eligible rows. Reports read
  archived events plus live rows without counting the backfill twice.
  Provider quota days keep their original time zone. Cost reports use exact
  call times and amounts.

Explicit manual history clearing is separate from these scheduled previews.
