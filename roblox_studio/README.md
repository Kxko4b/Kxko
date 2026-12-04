# Kxko Roblox Studio Bridge

This integration lets the local Kxko agent communicate with a Roblox Studio plugin.
It is intentionally local-only: the Python bridge binds to 127.0.0.1, requires a
random bearer token, accepts only a small operation allowlist, and never evaluates
arbitrary Lua or Python supplied by the model.

## Install

1. Update Kxko to the latest main commit and restart the managed Kxko process.
2. In PowerShell, from the Kxko repository root, install the plugin:
   powershell
   $pluginDir = "$env:LOCALAPPDATA\Roblox\Plugins"
   $pluginFile = Join-Path $pluginDir "KxkoBridge.plugin.lua"
   New-Item -ItemType Directory -Force $pluginDir | Out-Null
   if (Test-Path $pluginFile) { throw "KxkoBridge.plugin.lua already exists. Back it up or choose a different filename before replacing it." }
   Copy-Item ".\roblox_studio\RobloxStudioBridge.plugin.lua" $pluginFile
3. Restart Roblox Studio. Open the Plugins tab and click KxkoBridge.
4. Start Kxko. Its console reports the token file path:
   memory\roblox_studio_token.txt
5. Copy the token into the plugin's token field and press Connect.
6. Confirm the plugin says it is connected. Keep both Kxko and Studio running.

Roblox Studio must allow HTTP requests for plugins. If the plugin cannot reach
http://127.0.0.1:8765/health, check Studio's HTTP request security setting and
Windows firewall settings. Do not expose this port on the LAN or internet.

## Operations

Kxko exposes the roblox_studio action with a strict operation allowlist:

- status: current place metadata and play state.
- explorer: bounded Explorer tree (maximum 250 instances).
- read_script: read a Script, LocalScript, or ModuleScript source.
- create_instance: create allowlisted instances with allowlisted properties.
- output: recent Studio Output messages.
- playtest: play state and captured Output errors/warnings.
- write_script: replace an existing script only when the Kxko owner-approval
  flow marks the action approved.

The plugin stores the token using plugin:SetSetting. The token is stored locally
in Kxko's memory folder and should not be shared. The bridge does not accept
remote connections, shell commands, arbitrary code execution, publishing, or
destructive place operations.

## Verification

A successful integration check requires all of the following:

1. status reports success and a place ID.
2. explorer returns a real hierarchy from the open place.
3. create_instance creates a harmless test object in Workspace.
4. output returns captured Studio messages.
5. The user manually starts a Studio playtest; playtest then reports its state
   and diagnostics.

The code being installed is not proof that the plugin is connected. Kxko must
report a disconnected-plugin timeout if Studio does not poll the bridge.
