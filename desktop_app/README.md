# Kxko Desktop

Electron desktop chat client for the existing Kxko Python agent.

## Start on Windows

The desktop app talks to the existing local control server and agent. It does not launch a second agent process.

1. Start the Kxko agent using your normal launcher (for example, from the repository root: `py -3.14 .\\kxko.py --loop`).
2. Start the local control server in a second PowerShell window: `py -3.14 .\\phone_control_server.py`.
3. Start the desktop app in a third window:

```powershell
cd desktop_app
npm install
npm start
```

The desktop client reads the pairing token from `%LOCALAPPDATA%\\KxkoControlDeck\\config.json` in Electron's main process. It never exposes that token to renderer JavaScript.

## Implemented

- Electron isolation: context isolation, sandboxing and Node integration disabled in the renderer.
- Authenticated localhost requests to the existing control server.
- Persistent conversations and messages in the Kxko SQLite database.
- Messages enter Kxko's existing owner inbox and are handled by the normal agent cycle.
- Conversational replies are persisted back to the same desktop conversation.
- The UI polls for replies and agent status; no fake responses and no second agent process.

## Current limitations

This is the first functional chat integration, not yet feature-complete parity with ChatGPT. Streaming tokens, attachments, model selection, conversation deletion/renaming, and a dedicated activity view are not implemented yet. Agent work requests are routed through Kxko's existing owner-task planner and may take longer than conversational replies.
