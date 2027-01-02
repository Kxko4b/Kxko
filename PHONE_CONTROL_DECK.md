# Kxko Phone Control Deck

The phone dashboard is hosted by the Windows PC and is designed for devices on
the same trusted home Wi-Fi network. It does not use Supabase, a Discord bot,
or a cloud relay.

## Install

1. Update the Kxko checkout to the branch containing this feature.
2. Open PowerShell in the Kxko folder.
3. Run: powershell -ExecutionPolicy Bypass -File .\\install_phone_control.ps1
4. On the phone, open http://<PC-local-IP>:8765. The dashboard connects automatically; there is no token to copy or enter.

The installer registers a Task Scheduler task that starts the server at the
current Windows user's logon, waits 20 seconds for networking, and retries
after failures. It also attempts to add a Windows Firewall rule limited to
the Private profile and local subnet.

The server starts at sign-in rather than before sign-in because Windows media
sessions and notification access belong to the interactive user session.

## Current implementation

- Local-only HTTP server with a server-side random secret and an automatic HttpOnly browser session cookie (no manual phone pairing).
- Fixed allowlist for Kxko start, pause/stop, and restart commands, using the
  existing Kxko sync manager command file.
- Standard Windows media keys for previous, play/pause, and next.
- A repeat-current-track-five-times control that restarts the selected track and stops after five completed plays (requires Amazon Music seeking support).
- Amazon Music now-playing metadata (title, artist, album) and elapsed/duration display through the Windows Global System Media Transport Controls session API. The installer adds the PyWinRT media-control package; metadata is shown only when the detected session belongs to Amazon Music.
- Status endpoint returns only a small allowlist of Kxko status fields.\n- Activity panel builds a small local timeline from changes to the supervisor status file; it does not display raw logs or use Supabase.
- No arbitrary shell, filesystem, or Supabase access is exposed.

Amazon Music metadata and elapsed time are implemented. Repeat-five is implemented using the Windows media-session seek API, but both features still need validation on the target Windows PC and Amazon Music app. Playlist browsing is not exposed by the Windows media-session API; it requires Amazon Music's separate Web API, which is currently beta and access-controlled. A separate packaged Windows companion now uses the documented User Notification Listener API. It requests Windows permission explicitly, filters notifications by Discord app identity, and sends only the available title/body/time fields to the local server over loopback. It does not use a Discord bot, self-bot, Discord API, cloud relay, or Windows notification database. The companion must be built and installed separately; it is not installed by the Python server installer.

## Security notes

Use this only on a trusted Private Wi-Fi network. The random server secret
remains on the PC under %LOCALAPPDATA%\\KxkoControlDeck\\config.json. When
the phone opens the page, the server provisions it as an HttpOnly, SameSite
browser cookie; page JavaScript cannot read or store the secret. The server
checks that the connecting device is on a private/loopback network and that
the Host address is actually assigned to this PC (or loopback for local access).
It does not enable cross-origin API access. Anyone already on your trusted
local Wi-Fi can open the dashboard, so do not use guest/untrusted Wi-Fi,
configure router port forwarding, or expose port 8765 to the public internet.

To remove auto-start and the firewall rule, run:
powershell -ExecutionPolicy Bypass -File .\\uninstall_phone_control.ps1
The uninstaller deliberately keeps the local server secret because the Windows
notification companion also uses it for loopback authentication.

## Discord notification companion (experimental)

The source project is in `discord_notification_bridge/`. The GitHub Actions workflow builds a signed MSIX package and publishes it with the matching public certificate as an artifact named **Kxko Discord Notification Bridge**. Download and extract that artifact, then run:

```powershell
powershell -ExecutionPolicy Bypass -File .\\install_discord_bridge.ps1 -PackagePath .\\KxkoDiscordNotificationBridge.msix -CertificatePath .\\KxkoDiscordNotificationBridge.cer
```

The installer trusts the build's self-signed certificate for the current Windows user, installs the package, and schedules the companion to launch at sign-in. On first launch, select **Allow access and start** and approve Windows' own notification permission prompt. After that, the companion resumes automatically at sign-in while permission remains granted. If access is denied or later revoked, change it in Windows Settings.

The companion reads the internal server secret from `%LOCALAPPDATA%\\KxkoControlDeck\\config.json` and posts to `127.0.0.1:8765`. The server accepts that ingestion endpoint only from loopback clients and only with the internal server secret. The phone dashboard reads the authenticated Discord feed and shows whether the companion has synced recently. Notifications are kept in memory by the server (up to 60 entries) and are cleared when the server restarts. Windows only exposes the notification preview content it has; truncated previews cannot be expanded by this integration.

This is an experimental first implementation and still requires Windows runtime validation on the target PC. The package declares the User Notification Listener capability for notification access and the runFullTrust capability required by its packaged desktop-app entry point. Windows still asks the user to grant notification access explicitly, and forwarding can be stopped at any time. This is a locally sideloaded package, not a Microsoft Store distribution.
