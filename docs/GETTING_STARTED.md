# Getting started

[Install SignalFlex](INSTALLATION.md) and review [configuration](CONFIGURATION.md) before connecting a Telegram account.

## Create a workspace

1. Open `/signup` on your own installation. In password mode, use the exact owner email and the bootstrap code configured for this instance.
2. Sign in as the owner. Remove `OWNER_SETUP_CODE` from runtime configuration and recreate the app container. Review [team access](TEAM_ACCESS.md) before inviting anyone.
3. In Settings, enter the Telegram application credentials issued for your account. Add a collector in Telegram accounts and complete Telegram verification in the workspace.
4. Choose a private test group and add your delivery bot with permission to send the content you intend to copy. Configure and verify the bot and main group, including the topic if needed.
5. Select a permitted channel or group under Source channels and assign a connected collector. Before enabling forwarding, confirm the source and destination identities.

## Choose what goes where

Open **Destinations → Source routing**. For a direct source, choose **Filter** next to the main group or an additional group. Each source and destination pair has its own settings.

| Control | Result |
| --- | --- |
| Use default | Remove the custom filter and inherit the original delivery behavior. |
| Text only | Send available text and captions without attachments. |
| All supported | Select every supported type. Telegram restrictions and size limits still apply. |
| Individual checkboxes | Allow text and captions, images, GIFs, stickers, videos, files, audio and voice, polls or other supported content independently. |
| Block all | Clear all checks and confirm to stop copies on this pair. |

Turning off text also removes source captions. A copied poll opens a new vote with its own results. Hidden quiz answers and unsupported attachments are held. Other includes dice results. An explicit filter can override an extra group's text-only default. Main filters follow the main group when its destination changes. Review filters before switching groups.

## Verify a delivery

Use a new synthetic post in a test source you control. A newly selected source starts at its current tip. Check Message history for a receipt, then compare the copy and caption in the destination. The Ready indicator describes configuration and connection status. It does not confirm a particular delivery.

Keep optional AI disabled until you have reviewed what the configured providers will receive. [Operations](OPERATIONS.md) explains review, retries and edits.
