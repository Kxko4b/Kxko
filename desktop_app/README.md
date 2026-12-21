# Kxko Desktop

Electron desktop workspace for the existing Kxko Python agent.

## Start on Windows

The desktop app talks to the existing local control server and agent. It does not launch a second agent process.

1. Start Kxko from the repository root: `py -3.14 .\\kxko.py --loop`.
2. Start the local control server in a second PowerShell window: `py -3.14 .\\phone_control_server.py`.
3. Start the desktop app in a third window:

```powershell
cd "$env:USERPROFILE\\Kxko\\desktop_app"
npm install
npm start
```

The desktop client reads the pairing token from `%LOCALAPPDATA%\\KxkoControlDeck\\config.json` in Electron's main process. It never exposes that token to renderer JavaScript.

## Working features

- Persistent conversations routed through Kxko's existing owner-message pipeline.
- Per-message modes: Chat, Agent, Code and Research.
- Per-message effort: Low, Medium and High. These tune the request instructions and verification expectations; they do not guarantee a different model or a fixed token budget.
- Image attachments (PNG, JPEG, WEBP and GIF; up to four images, 5 MB each, 8 MB total). Images are stored under `workspace/desktop_attachments` and their local paths are sent to Kxko for vision-tool inspection.
- Live runtime telemetry for provider/model attempts, concise plan summaries and action steps.
- Steps include real action events such as Blender file inspection when Kxko publishes those actions.
- Projects view lists top-level workspace files and folders.
- Activity view displays recorded tool-use events.
- Settings dialog shows live model telemetry and configured local model roles.
- Electron context isolation, sandboxing and no Node integration in renderer.

## Runtime transparency

The model shown in the header is based on Kxko's live provider-attempt telemetry. A fallback can change the model during a request. Configured local, coding and decision models are shown separately in Settings. If Kxko has not emitted model telemetry yet, the app says so rather than guessing.

Working notes show short plan summaries and tool/action progress only. They are not a transcript of private internal reasoning.

## Known limitations

- Responses are polled from the local database; token-by-token streaming is not implemented.
- Images are passed to Kxko as local workspace file paths. Kxko must use an available vision/image tool to inspect them.
- Project view is a workspace browser, not a full project editor.
- Model/effort controls influence request instructions; the existing agent/provider router still chooses the actual provider and model.
- Conversation rename/delete and file/folder management are not implemented.
