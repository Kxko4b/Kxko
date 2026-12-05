"""Accept more colour formats in the Roblox Studio bridge plugin.

Run once from the Kxko project folder:  py patch_11_roblox_color3.py

Problem: toColor3 only accepted [r,g,b], {r=,g=,b=} and #RRGGBB. The model
sometimes sends rgb(r,g,b), Color3.fromRGB(r,g,b), 3-digit hex, common colour
names, or 0-255 values. Every such command failed with
"Expected Color3 as [r,g,b] ...", so Roblox actions never completed.

Fix: the original function is kept as legacyToColor3 and still handles the
formats it already accepted. The new toColor3 normalises the other formats
first, then calls the original logic. Unknown inputs get an error that shows
what was received.

The Studio plugin is reinstalled by roblox_studio_installer.py when the file
changes. Studio must be restarted to load it.

The script refuses to run unless each anchor matches exactly once, writes a
.bak first, and does nothing if already applied.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "roblox_studio" / "RobloxStudioBridge.plugin.lua"
MARKER = "local function legacyToColor3(value)"

OLD_HEADER = "local function toColor3(value)\n"
NEW_HEADER = "local function legacyToColor3(value)\n"

OLD_ANCHOR = "local ALLOWED_CLASSES = {"

NEW_BLOCK = '''local NAMED_COLORS = {
    black = {0, 0, 0}, white = {255, 255, 255}, grey = {128, 128, 128},
    gray = {128, 128, 128}, silver = {192, 192, 192}, red = {200, 30, 30},
    green = {40, 160, 70}, blue = {40, 100, 200}, yellow = {245, 200, 40},
    orange = {230, 130, 40}, brown = {120, 75, 40}, purple = {125, 70, 170},
    pink = {240, 130, 180}, cream = {245, 235, 210}, beige = {220, 205, 175},
    tan = {210, 180, 140}, navy = {25, 40, 90}, cyan = {60, 200, 220},
}

local function normalizeColorInput(value)
    if type(value) ~= "string" then return value end
    local text = string.lower(value):match("^%s*(.-)%s*$")
    if NAMED_COLORS[text] then return NAMED_COLORS[text] end
    local r, g, b = text:match("^rgb%s*%(%s*([%d%.]+)%s*,%s*([%d%.]+)%s*,%s*([%d%.]+)%s*%)$")
    if not r then
        r, g, b = text:match("^color3%.fromrgb%s*%(%s*([%d%.]+)%s*,%s*([%d%.]+)%s*,%s*([%d%.]+)%s*%)$")
    end
    if r then return {tonumber(r), tonumber(g), tonumber(b)} end
    local hex = text:gsub("^#", "")
    if #hex == 3 and hex:match("^%x%x%x$") then
        hex = hex:sub(1, 1) .. hex:sub(1, 1) .. hex:sub(2, 2) .. hex:sub(2, 2) .. hex:sub(3, 3) .. hex:sub(3, 3)
    end
    if #hex == 6 and hex:match("^%x+$") then return "#" .. hex end
    return value
end

local function toColor3(value)
    local normalized = normalizeColorInput(value)
    if type(normalized) == "table" then
        local r, g, b
        if #normalized == 3 then
            r, g, b = normalized[1], normalized[2], normalized[3]
        else
            r = normalized.r or normalized.R
            g = normalized.g or normalized.G
            b = normalized.b or normalized.B
        end
        r, g, b = tonumber(r), tonumber(g), tonumber(b)
        if r and g and b then
            -- Accept 0-1 or 0-255 channel values.
            if math.max(r, g, b) > 1 then
                r, g, b = r / 255, g / 255, b / 255
            end
            return Color3.new(math.clamp(r, 0, 1), math.clamp(g, 0, 1), math.clamp(b, 0, 1))
        end
    elseif type(normalized) == "string" then
        local ok, result = pcall(legacyToColor3, normalized)
        if ok then return result end
    end
    error(
        "Expected a colour as [r,g,b] (0-1 or 0-255), {r=,g=,b=}, #RRGGBB, #RGB, rgb(r,g,b), "
        .. "Color3.fromRGB(r,g,b), or a basic colour name. Received "
        .. typeof(value) .. ": " .. tostring(value):sub(1, 60)
    )
end

'''


def main():
    if not TARGET.exists():
        raise SystemExit("roblox_studio/RobloxStudioBridge.plugin.lua not found.")

    raw = TARGET.read_text(encoding="utf-8")
    crlf = "\r\n" in raw
    source = raw.replace("\r\n", "\n")

    if MARKER in source:
        print("Patch already applied. Nothing changed.")
        return

    for anchor in (OLD_HEADER, OLD_ANCHOR):
        count = source.count(anchor)
        if count != 1:
            raise SystemExit(
                "Anchor found " + str(count) + " times, expected 1. "
                "The plugin differs from what this patch expects; nothing was changed."
            )

    patched = source.replace(OLD_HEADER, NEW_HEADER)
    patched = patched.replace(OLD_ANCHOR, NEW_BLOCK + OLD_ANCHOR)

    shutil.copyfile(TARGET, TARGET.with_name(TARGET.name + ".bak"))
    output = patched.replace("\n", "\r\n") if crlf else patched
    TARGET.write_text(output, encoding="utf-8")
    print("Patched the Studio bridge plugin. Backup saved next to it.")
    print("Next: restart Roblox Studio so the updated plugin loads.")


if __name__ == "__main__":
    main()
