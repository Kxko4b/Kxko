# Kxko Roblox Studio Bridge

This integration lets the local Kxko agent communicate with a Roblox Studio plugin.
It is intentionally local-only: the Python bridge binds to 127.0.0.1, requires a
random bearer token, accepts only a small operation allowlist, and never evaluates
arbitrary Lua or Python supplied by the model.

## Automatic installation

On Windows, every normal Kxko startup checks and installs the plugin at:

`%LOCALAPPDATA%\\Roblox\\Plugins\\RobloxStudioBridge.plugin.lua`

The installed filename matches the source file
`roblox_studio/RobloxStudioBridge.plugin.lua`. Its toolbar button is named
**KxkoBridge**.

- If the installed plugin matches the repository version, it is left untouched.
- If missing, Kxko installs it.
- If a differing plugin file exists, Kxko creates a timestamped backup
  beside it before replacing it.
- Kxko never modifies unrelated Roblox plugins.
- If Roblox Studio is already running, Kxko reports that Studio must be restarted
  to load the newly installed/updated plugin.

The bridge token is generated and stored locally at
`memory\\roblox_studio_token.txt`. On the first connection only, open the
KxkoBridge dock widget in Studio, paste this token and press Connect. The plugin
persists it using `plugin:SetSetting`; later launches reconnect automatically.
If Kxko and Studio start in either order, the plugin retries the localhost bridge
connection every five seconds until it becomes available.

## First-time connection

1. Start Kxko normally and check its console for `ROBLOX STUDIO PLUGIN INSTALL`.
2. Open or restart Roblox Studio.
3. In the Plugins tab, open **KxkoBridge**.
4. Paste the token from `memory\\roblox_studio_token.txt` and press **Connect**.
5. Keep Kxko and Studio running.

Roblox Studio must allow HTTP requests for plugins. If the plugin cannot reach
`http://127.0.0.1:8766/health`, check Studio's HTTP request security setting.
Do not expose this port on the LAN or internet. The phone-control dashboard uses port 8765; the Roblox bridge uses 8766.

## Operations

Kxko exposes the roblox_studio action with a strict operation allowlist:

- status: current place metadata and play state.
- explorer: bounded Explorer tree (maximum 250 instances).
- read_script: read a Script, LocalScript, or ModuleScript source.
- create_instance: create allowlisted instances with allowlisted properties and optional script source.
- scenery_batch: create a bounded, geometry-only set of anchored tree/farm/building models under `Workspace.Kxko_Scenery`, using allowlisted built-in materials. The operation has strict group/part/material/position limits and does not execute Lua or load external assets.
- update_instance: edit allowlisted properties on an existing descendant.
- delete_instance: delete an existing descendant; the game root and top-level services are protected.
- output: recent Studio Output messages.
- playtest: play state and captured Output errors/warnings.
- write_script: replace an existing Script, LocalScript or ModuleScript without a separate approval prompt during the active Place1 development goal.
- visual QA: after successful create/edit/delete/script operations, Kxko captures the Roblox Studio window and asks an installed Ollama model with confirmed vision capability for a structured visual critique. The critique is returned to the next reasoning cycle for iterative improvements.

The plugin stores the token using plugin:SetSetting. The token is stored locally
in Kxko's memory folder and should not be shared. The bridge does not accept
remote connections, shell commands, arbitrary code execution or publishing. The
agent may freely edit game descendants as part of the active owner-authorised
development goal, while top-level services remain protected from deletion. Per-task owner
instructions take precedence over automatic visual QA: when the owner explicitly disables
vision for a task, Kxko must skip both cloud and local vision inspection and verify through
authenticated operation results, Explorer and text Output instead.

## Verification

A successful integration check requires live evidence from the same open place:

1. status reports success and a place ID.
2. explorer returns a real hierarchy from the open place.
3. create_instance creates a harmless test object in Workspace.
4. output returns captured Studio messages.
5. A Studio playtest is started and playtest reports its state and diagnostics.

Installing the plugin is not proof that it is connected. Kxko must report a
disconnected-plugin timeout if Studio does not poll the bridge.

## Kxko Rail Builder plugin

The separate Rail Builder plugin source is preserved at
`roblox_studio/KxkoRailBuilder.plugin.lua`. It provides a **Kxko Rail Builder**
toolbar and dock widget for placing straight track, curves, points/switches and
three-aspect signals into `Workspace.CustomRailLayout`.

This is a separate Studio plugin from **KxkoBridge**. Do not disable or replace
`RobloxStudioBridge.plugin.lua` when restoring the Rail Builder. If the Rail
Builder toolbar is missing, verify only the Rail Builder plugin entry and restore
it from the saved source file. The source does not install itself automatically;
installation and verification must be completed in the owner's open Studio session.
