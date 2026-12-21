# Kxko Desktop

Initial Electron desktop shell for the Kxko AI application.

## Development

```powershell
cd desktop_app
npm install
npm start
```

## Current state

This commit establishes the desktop application boundary and the first ChatGPT/Claude-inspired interface:

- Electron main process with context isolation, sandboxing and Node integration disabled in the renderer.
- Minimal preload bridge with a small, explicit IPC surface.
- Responsive chat workspace layout with sidebar, conversation search area, composer, model selector and agent-mode entry point.
- No fake chat responses and no duplicate Kxko agent process.

## Next integration phase

Connect this shell to the existing Kxko runtime through an authenticated localhost API. The API should expose conversation CRUD, message streaming, model selection, agent status, activity events and explicit agent controls. The desktop app should attach to an existing agent instance where possible rather than launching a second copy.

Do not put Supabase secrets or agent credentials in renderer code. Keep credentials and process management in the main process or the existing Python backend.
