# Kxko Desktop

Electron desktop workspace for the existing Kxko Python agent. The desktop app uses the existing local control server and agent; it does not start a second Kxko process.

## Start on Windows

1. Start Kxko from the repository root in one PowerShell window:

   py -3.14 .\kxko.py --loop

2. Start the local control server in another PowerShell window:

   py -3.14 .\phone_control_server.py

3. Start the desktop app in a third PowerShell window:

   ~~~powershell
   cd "$env:USERPROFILE\Kxko\desktop_app"
   npm install
   npm start
   ~~~

The desktop client reads the pairing token from %LOCALAPPDATA%\KxkoControlDeck\config.json in Electron's main process. It is not exposed to renderer JavaScript. The sync manager is not required for this app.

## Workspace

- **Chat:** persistent conversations, Chat / Agent / Code / Research modes, Low / Medium / High effort, image attachments, compact progress events, rich Markdown answers and automatic follow-to-bottom while the reader is already at the bottom.
- **Browser:** an optional Chromium pane docked to the left of chat. Kxko opens it when it needs to show a research page or test a website; it can also be opened manually. It includes tabs, address/search bar, back/forward/reload, bookmarks, local history, download status and save prompts. Only HTTP(S) URLs are accepted; site permission requests are denied by default.
- **Visible cursor:** website tests show an animated cursor inside the visible browser pane and send actual input events to the BrowserView. The separate transparent overlay displays native desktop mouse movement/click telemetry and follows the primary display.
- **Projects:** lists top-level files and folders in Kxko's local workspace.
- **Activity:** displays recorded Kxko tool-use events.
- **Settings:** a full in-workspace, scrollable page with General, Behaviour, Responses, Models & intelligence, Browser, Agent & permissions, Appearance, Privacy and Advanced preferences.

## Integrations

### Amazon Music
Uses the Amazon-specific Windows media session already supported by Kxko. The agent can inspect now-playing metadata and control play/pause/previous/next without sending global media keys to another app. It can report the current track, provide session-specific play/pause/previous/next controls through Amazon's Windows media session, and use the existing repeat-five controller. It does not store an Amazon Music password or create a separate Amazon login session.

### GitHub
Connect a fine-grained personal access token. The current integration verifies the account and exposes read-only account/repository discovery. Give the token only the minimum metadata/repository-read permissions needed for the repositories Kxko should see. Repository editing and pull-request writes are not part of this desktop connector yet.

### Supabase
Connect a scoped Supabase personal access token. Project discovery requires **Projects — Read only**. The optional SQL tool additionally requires **Database — Read only** on the project. It calls Supabase's experimental read-only query endpoint as supabase_read_only_user; it accepts one bounded SQL statement, blocks common side-effect functions, and does not provide migrations, table writes, or deployment. Table references in queries must be schema-qualified, for example public.your_table.

### Google Workspace
Connect using a Google OAuth client with application type **Desktop app**. Enable Gmail API, Google Drive API and Google Calendar API in the Google Cloud project, and add your account as a test user while the OAuth app is in testing. Kxko uses a loopback redirect with PKCE and read-only scopes:
- Gmail: recent message headers and snippets (not full message bodies).
- Drive: recent file metadata (not file downloads or edits).
- Calendar: upcoming primary-calendar event metadata (not event changes).

Google OAuth client ID and tokens are stored in the local encrypted integration store. The client secret is optional for Desktop clients. Google may require app verification before wider distribution.

## Security and local storage

- Integration tokens are encrypted at rest using Windows DPAPI in %LOCALAPPDATA%\KxkoControlDeck\integrations.secure.json.
- The local control API remains paired with the existing local token.
- The browser uses its own persistent Electron session partition and denies website permission requests by default.
- Browser history and bookmarks are stored in the desktop app's local profile. History can be disabled or cleared in Settings / Browser.
- Downloads ask where to save files and are bounded to 100 MB by the current browser handler.
- Google, GitHub and Supabase capabilities currently exposed to the agent are read-only. The existing Kxko permission engine remains authoritative for desktop actions.

## Behaviour and model settings

Saved preferences include personality, tone, initiative, clarification behaviour, response style, context depth, examples, accuracy, formatting, response language, default mode/effort, model routing preference, browser search/homepage, theme, accent and progress visibility.

Model and effort preferences guide the existing model router; they do not guarantee a particular provider or model. Runtime labels are based on reported provider/model telemetry. Progress entries are short action summaries, not private internal reasoning.

## Automated checks

The desktop workflow runs Python compilation, Electron JavaScript syntax checks, desktop telemetry tests, integration validation tests and phone API tests. These tests do not replace testing the full Electron/browser/cursor experience on the Windows PC.

## Known limitations

- Chat responses are polled from the local database; token-by-token streaming is not implemented.
- Image attachments are stored in the workspace and passed to Kxko as local file paths. Kxko must use an available vision tool to inspect them.
- Projects view is a workspace browser, not a full editor.
- GitHub and Supabase connectors are read-only; Google Workspace access is read-only. Google OAuth requires the user's own OAuth client setup.
- Desktop cursor overlay currently tracks the primary display; multi-monitor cursor overlays are not implemented.
- Visible browser inspection returns the page's visible text and button/link labels. Safe, uniquely labelled non-submit button/link clicks are visibly animated and checked afterwards. Form submissions and labels indicating sensitive actions are blocked.
