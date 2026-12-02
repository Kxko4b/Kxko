# Kxko

Kxko is a local, autonomous agent that runs on a Windows machine, uses Ollama for routine decisions, and can route complex engineering and modelling tasks through a secured OpenRouter connection hosted by Supabase.

## Where to start

- `CONFIGURATION.md`: `config.json` options, execution limits, memory and privacy controls, browser limits, and the phone bridge setup.
- `kxko.py`: main entry point. Inspect memory with `py kxko.py --inspect-memory`, resume after a pause with `py kxko.py --resume`.
- `tests/`: unit tests for blender tools, browser security, configuration, desktop vision, execution limits, internet image tools, memory privacy, permissions, the phone bridge and communication, usefulness, and vision tools.

## Main modules

- `browser_tools.py`, `desktop_tools.py`, `desktop_vision.py`, `vision_tools.py`: browser and desktop interaction.
- `blender_tools.py`, `blender_scene_runner.py`: Blender integration.
- `internet_image_tools.py`: image lookup from the internet.
- `phone_bridge.py`, `sync_service.py`: communication with the Kxko-brief Android app and V2 web card.

## Root-level scripts

Several `patch_*.py`, `upgrade_*.py`, and `apply_*.py` scripts sit in the project root. They are one-off helpers and are not part of the agent's runtime. Check each script before running it.

## Privacy

Event content is redacted before storage. Browser page text is treated as untrusted data. Do not commit secrets: the Kxko agent secret and any Supabase service-role or Firebase keys belong in the environment, not in the repository.

## Automatic GitHub updates

To bootstrap the updated manager once, open PowerShell in the Kxko folder and run:

```powershell
git pull --ff-only origin main
py .\sync_service.py --manage-agent --interval 60
```

After that, keep the managed sync service running instead of launching `kxko.py` directly.

The service checks GitHub once per minute, fetches updates, and applies only safe fast-forward updates after creating a local Git bundle backup. When a new commit is successfully pulled, it asks the managed Kxko process to stop cleanly and launches it again using the updated files. If Kxko has already exited, the manager starts it again on the next check. Local uncommitted changes, staged changes, and divergent branches are not overwritten automatically; those conditions are logged for manual handling.

The manager updates the local Python agent only. Supabase Edge Function code is deployed separately; see the OpenRouter assist deployment steps in `CONFIGURATION.md`.

Keep this sync-service window running while you want automatic updates. Stop both the service and its managed agent with Ctrl+C in that window. Do not also launch a separate `kxko.py --loop` process, or two agent instances may run at once.
