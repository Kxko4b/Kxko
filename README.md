# Kxko

Kxko is a local, autonomous agent that runs on a Windows machine and uses a local Ollama model for its decisions.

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
