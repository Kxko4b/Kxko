# Kxko Control

A Windows desktop control center for the local Kxko agent. The GUI is a separate app; the existing sync manager remains the supervisor and continues syncing GitHub.

## Controls
- Start: starts the managed agent without stopping GitHub sync.
- Restart: requests a clean stop, then starts the agent again.
- Turn off: stops the agent; sync remains running and the Start button can bring it back.
- Efficient: applies a Windows Job Object hard CPU-rate limit of 25% to the managed Kxko Python process tree when supported, plus below-normal priority. If Job Objects are unavailable, it reports a reduced-priority fallback.
- Full: removes the CPU-rate restriction and restores normal process priority.

The cap applies to the managed Kxko Python process tree. It does not cap separately running services such as Ollama, Roblox Studio, Blender, or GPU drivers. Memory is reported but not capped.

## PowerShell bar
The command bar executes PowerShell locally as the current Windows user. It has the same permissions as that account. Only enter commands you understand.

## Build
GitHub Actions builds a standalone `KxkoControl.exe` on Windows. Run the **Build Kxko Control EXE** workflow manually or push a change to the desktop app/workflow. Download the `KxkoControl-Windows` artifact from the completed workflow run.

The EXE expects the Kxko checkout at `%USERPROFILE%\Kxko`, beside the EXE, or at the path in `KXKO_HOME`. The sync manager must be running with `--manage-agent` to process GUI commands.
