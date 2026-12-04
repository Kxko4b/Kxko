"""Safe automatic installation for the Kxko Roblox Studio plugin."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

# Must match the plugin source filename in roblox_studio/.
# The toolbar button inside the plugin is still named "KxkoBridge".
PLUGIN_NAME = "RobloxStudioBridge.plugin.lua"
STUDIO_PROCESS_NAMES = ("RobloxStudioBeta.exe", "RobloxStudio.exe")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _studio_is_running() -> bool:
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        output = (result.stdout or "").lower()
        return any(name.lower() in output for name in STUDIO_PROCESS_NAMES)
    except (OSError, subprocess.SubprocessError):
        return True  # conservative: ask for a restart if detection failed


def install_plugin(source_path=None, plugin_dir=None, *, windows=None, studio_running=None):
    """Install/update only KxkoBridge; back up a differing prior copy first."""
    is_windows = (os.name == "nt") if windows is None else bool(windows)
    if not is_windows:
        return {"success": False, "status": "unsupported_platform",
                "message": "Automatic plugin installation is currently Windows-only."}

    source = Path(source_path) if source_path else (
        Path(__file__).resolve().parent / "roblox_studio" / PLUGIN_NAME
    )
    if not source.is_file():
        return {"success": False, "status": "source_missing",
                "message": f"Plugin source file was not found: {source}"}

    if plugin_dir is None:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data:
            return {"success": False, "status": "localappdata_missing",
                    "message": "LOCALAPPDATA is unavailable; plugin was not installed."}
        destination_dir = Path(local_app_data) / "Roblox" / "Plugins"
    else:
        destination_dir = Path(plugin_dir)

    destination = destination_dir / PLUGIN_NAME
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
        source_hash = _sha256(source)
        if destination.is_file() and _sha256(destination) == source_hash:
            running = _studio_is_running() if studio_running is None else bool(studio_running)
            return {"success": True, "status": "already_current",
                    "plugin_path": str(destination), "studio_running": running,
                    "restart_required": running,
                    "message": "Kxko Roblox Studio plugin is already up to date."}

        backup_path = None
        if destination.exists():
            if not destination.is_file():
                return {"success": False, "status": "destination_conflict",
                        "message": "Plugin destination is not a regular file; left unchanged."}
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = destination.with_name(f"{destination.name}.backup-{stamp}")
            suffix = 1
            while backup_path.exists():
                backup_path = destination.with_name(f"{destination.name}.backup-{stamp}-{suffix}")
                suffix += 1
            shutil.copy2(destination, backup_path)

        temporary = destination.with_name(destination.name + ".tmp")
        try:
            shutil.copy2(source, temporary)
            if _sha256(temporary) != source_hash:
                raise OSError("Copied plugin checksum did not match source.")
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

        running = _studio_is_running() if studio_running is None else bool(studio_running)
        return {"success": True, "status": "installed" if backup_path is None else "updated",
                "plugin_path": str(destination),
                "backup_path": str(backup_path) if backup_path else None,
                "studio_running": running, "restart_required": running,
                "message": ("Roblox Studio plugin installed automatically." if backup_path is None
                            else "Roblox Studio plugin updated; previous file backed up.")}
    except (OSError, shutil.Error) as error:
        return {"success": False, "status": "installation_failed",
                "message": f"{type(error).__name__}: {str(error)[:300]}"}
