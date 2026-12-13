"""Apply the Kxko Rail Builder v27 quality pass.

Run only when the canonical plugin file is writable (close the Word window that
has KxkoRailBuilder.plugin.lua open). The script edits the canonical file in
place and refuses to write if any anchor is missing, so it cannot silently
half-apply.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "workspace" / "roblox_studio" / "KxkoRailBuilder.plugin.lua"


def replace(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"anchor '{label}' expected once, found {count}")
    return source.replace(old, new, 1)


def main() -> int:
    source = PLUGIN.read_text(encoding="utf-8")

    source = replace(
        source,
        "-- KxkoRailBuilder.plugin.lua  v26\n",
        "-- KxkoRailBuilder.plugin.lua  v27\n"
        "-- v27: undo/redo integration, persistent settings, mode buttons + live status,\n"
        "--      curve settings in the UI, and a snap evaluation that reports real\n"
        "--      reachability (green/yellow/red) instead of mirroring the ramp setting.\n",
        "header",
    )

    source = replace(
        source,
        'local Workspace = game:GetService("Workspace")\n',
        'local Workspace = game:GetService("Workspace")\n'
        'local ChangeHistoryService = game:GetService("ChangeHistoryService")\n',
        "change history service",
    )

    source = replace(
        source,
        "\tsnapRadius = 24,\n}\n",
        "\tsnapRadius = 24,\n"
        "\tCurveSide = \"Right\",\n"
        "\tClearGrass = true,\n"
        "}\n"
        "\n"
        "local SETTINGS_KEY = \"KxkoRailBuilderSettings\"\n"
        "\n"
        "local function saveSettings()\n"
        "\tpcall(function()\n"
        "\t\tplugin:SetSetting(SETTINGS_KEY, settings)\n"
        "\tend)\n"
        "end\n"
        "\n"
        "local function loadSettings()\n"
        "\tlocal saved\n"
        "\tpcall(function()\n"
        "\t\tsaved = plugin:GetSetting(SETTINGS_KEY)\n"
        "\tend)\n"
        "\tif typeof(saved) ~= \"table\" then\n"
        "\t\treturn\n"
        "\tend\n"
        "\tfor key, value in pairs(settings) do\n"
        "\t\tlocal candidate = saved[key]\n"
        "\t\tif typeof(candidate) == typeof(value) then\n"
        "\t\t\tsettings[key] = candidate\n"
        "\t\tend\n"
        "\tend\n"
        "end\n"
        "loadSettings()\n"
        "\n"
        "-- Every placement is one undo step so Studio's Ctrl+Z removes exactly the\n"
        "-- piece just placed (including its terrain clearing), not an unrelated edit.\n"
        "local function recordEdit(name, action)\n"
        "\tlocal label = \"KxkoRailBuilder \" .. tostring(name)\n"
        "\tlocal recording = nil\n"
        "\tif ChangeHistoryService.TryBeginRecording then\n"
        "\t\tlocal okBegin, value = pcall(function()\n"
        "\t\t\treturn ChangeHistoryService:TryBeginRecording(label)\n"
        "\t\tend)\n"
        "\t\tif okBegin then\n"
        "\t\t\trecording = value\n"
        "\t\tend\n"
        "\tend\n"
        "\tif not recording then\n"
        "\t\tpcall(function() ChangeHistoryService:SetWaypoint(label .. \" begin\") end)\n"
        "\tend\n"
        "\tlocal ok, result = pcall(action)\n"
        "\tif recording then\n"
        "\t\tpcall(function()\n"
        "\t\t\tChangeHistoryService:FinishRecording(recording, Enum.FinishRecordingOperation.Commit)\n"
        "\t\tend)\n"
        "\telse\n"
        "\t\tpcall(function() ChangeHistoryService:SetWaypoint(label .. \" end\") end)\n"
        "\tend\n"
        "\tif not ok then\n"
        "\t\terror(result, 0)\n"
        "\tend\n"
        "\treturn result\n"
        "end\n",
        "settings persistence and undo",
    )

    source = replace(
        source,
        "local function evaluateSnap(candidatePos, candidateHeading, targetPos, targetHeading, rise)\n"
        "\tlocal dist = (candidatePos - targetPos).Magnitude\n"
        "\tlocal headingDiff = math.abs((candidateHeading - targetHeading + math.pi) % (2 * math.pi) - math.pi)\n"
        "\tif dist > settings.snapRadius or headingDiff > math.rad(35) then\n"
        "\t\treturn \"red\", SNAP_RED\n"
        "\telseif rise and rise ~= 0 then\n"
        "\t\treturn \"yellow\", SNAP_YELLOW\n"
        "\tend\n"
        "\treturn \"green\", SNAP_GREEN\n"
        "end\n",
        "local function evaluateSnap(candidatePos, candidateHeading, targetPos, targetHeading, rise)\n"
        "\t-- Horizontal reach decides red; a real height gap (or a requested ramp\n"
        "\t-- rise) decides yellow; only a flush, aligned approach is green.\n"
        "\tlocal flat = Vector3.new(candidatePos.X - targetPos.X, 0, candidatePos.Z - targetPos.Z)\n"
        "\tlocal dist = flat.Magnitude\n"
        "\tlocal heightDiff = math.abs((candidatePos.Y or targetPos.Y) - targetPos.Y)\n"
        "\tlocal headingDiff = math.abs((candidateHeading - targetHeading + math.pi) % (2 * math.pi) - math.pi)\n"
        "\tif dist > settings.snapRadius or headingDiff > math.rad(35) then\n"
        "\t\treturn \"red\", SNAP_RED\n"
        "\telseif heightDiff > 0.5 or (rise and math.abs(rise) > 0.01) then\n"
        "\t\treturn \"yellow\", SNAP_YELLOW\n"
        "\tend\n"
        "\treturn \"green\", SNAP_GREEN\n"
        "end\n",
        "snap evaluation",
    )

    source = replace(
        source,
        "local function makePieceModel(kind, points)\n"
        "\tlocal model = Instance.new(\"Model\")\n"
        "\tmodel.Name = kind\n",
        "local KIND_COLORS = {\n"
        "\tStraight = Color3.fromRGB(120, 124, 130),\n"
        "\tCurve = Color3.fromRGB(120, 124, 130),\n"
        "\tPoints = Color3.fromRGB(150, 130, 90),\n"
        "\tSCurve = Color3.fromRGB(120, 124, 130),\n"
        "\tSignal = Color3.fromRGB(60, 60, 64),\n"
        "}\n"
        "\n"
        "local function makePieceModel(kind, points)\n"
        "\tlocal model = Instance.new(\"Model\")\n"
        "\tmodel.Name = kind\n"
        "\tlocal color = KIND_COLORS[kind] or Color3.fromRGB(120, 124, 130)\n",
        "piece colours",
    )
    source = replace(
        source,
        "\t\t\t\tseg.CFrame = CFrame.lookAt((prev.pos + pt.pos) / 2, pt.pos)\n"
        "\t\t\t\tseg.Parent = model\n",
        "\t\t\t\tseg.CFrame = CFrame.lookAt((prev.pos + pt.pos) / 2, pt.pos)\n"
        "\t\t\t\tseg.Color = color\n"
        "\t\t\t\tseg.Material = Enum.Material.SmoothPlastic\n"
        "\t\t\t\tseg.Parent = model\n",
        "segment colour",
    )
    source = replace(
        source,
        "\t\t\tpad.CFrame = CFrame.lookAt(pt.pos, pt.pos + forwardFromHeading(pt.heading or 0))\n"
        "\t\t\tpad.Parent = model\n",
        "\t\t\tpad.CFrame = CFrame.lookAt(pt.pos, pt.pos + forwardFromHeading(pt.heading or 0))\n"
        "\t\t\tpad.Color = color\n"
        "\t\t\tpad.Material = Enum.Material.SmoothPlastic\n"
        "\t\t\tpad.Parent = model\n",
        "pad colour",
    )

    source = replace(
        source,
        "local function clearGrassUnderPiece(piece)\n",
        "local function clearGrassUnderPiece(piece)\n"
        "\tif settings.ClearGrass == false then\n"
        "\t\treturn\n"
        "\tend\n",
        "clear grass toggle",
    )

    source = replace(
        source,
        "\tpanel.BackgroundTransparency = 1\n\tpanel.Parent = widget\n",
        "\tpanel.BackgroundTransparency = 1\n"
        "\tpanel.ScrollBarThickness = 6\n"
        "\tpanel.AutomaticCanvasSize = Enum.AutomaticSize.Y\n"
        "\tpanel.CanvasSize = UDim2.new(0, 0, 0, 0)\n"
        "\tpanel.Parent = widget\n",
        "panel scrolling",
    )

    source = replace(
        source,
        "\t\t\tif isText then\n"
        "\t\t\t\tapply(box.Text)\n"
        "\t\t\telse\n"
        "\t\t\t\tlocal v = tonumber(box.Text)\n"
        "\t\t\t\tif v then\n"
        "\t\t\t\t\tapply(v)\n"
        "\t\t\t\tend\n"
        "\t\t\tend\n"
        "\t\tend\n",
        "\t\t\tif isText then\n"
        "\t\t\t\tapply(box.Text)\n"
        "\t\t\t\tsaveSettings()\n"
        "\t\t\telse\n"
        "\t\t\t\tlocal v = tonumber(box.Text)\n"
        "\t\t\t\tif v then\n"
        "\t\t\t\t\tapply(v)\n"
        "\t\t\t\t\tsaveSettings()\n"
        "\t\t\t\tend\n"
        "\t\t\tend\n"
        "\t\tend\n",
        "save settings on row edit",
    )

    source = replace(
        source,
        "makeRow(panel, \"Points side (Left/Right)\", settings.PointsSide, function(v)\n"
        "\tif v == \"Left\" or v == \"Right\" then settings.PointsSide = v end\n"
        "end, true)\n",
        "makeRow(panel, \"Points side (Left/Right)\", settings.PointsSide, function(v)\n"
        "\tif v == \"Left\" or v == \"Right\" then settings.PointsSide = v end\n"
        "end, true)\n"
        "\n"
        "makeRow(panel, \"Curve radius\", settings.curveRadius, function(v)\n"
        "\tsettings.curveRadius = math.max(1, v)\n"
        "end)\n"
        "\n"
        "makeRow(panel, \"Curve angle\", settings.curveAngle, function(v)\n"
        "\tsettings.curveAngle = math.clamp(v, 1, 180)\n"
        "end)\n"
        "\n"
        "makeRow(panel, \"Curve side (Left/Right)\", settings.CurveSide, function(v)\n"
        "\tif v == \"Left\" or v == \"Right\" then settings.CurveSide = v end\n"
        "end, true)\n"
        "\n"
        "makeRow(panel, \"Clear grass (true/false)\", tostring(settings.ClearGrass), function(v)\n"
        "\tsettings.ClearGrass = (v == \"true\")\n"
        "end, true)\n",
        "curve settings rows",
    )

    source = replace(
        source,
        "local MODES = { \"Straight\", \"Curve\", \"Points\", \"Parallel\", \"Signal\", \"Connect\" }\n"
        "local placeMode = \"Straight\"\n"
        "local pendingEnd = nil\n"
        "\n"
        "local function setMode(mode)\n"
        "\tplaceMode = mode\n"
        "\tpendingEnd = nil\n"
        "\tprint(\"[KxkoRailBuilder] mode: \" .. mode)\n"
        "end\n",
        "local MODES = { \"Straight\", \"Curve\", \"Points\", \"Parallel\", \"Signal\", \"Connect\" }\n"
        "local placeMode = \"Straight\"\n"
        "local pendingEnd = nil\n"
        "local modeButtons = {}\n"
        "local refreshModeButtons = nil\n"
        "\n"
        "local function setMode(mode)\n"
        "\tplaceMode = mode\n"
        "\tpendingEnd = nil\n"
        "\tprint(\"[KxkoRailBuilder] mode: \" .. mode)\n"
        "\tif refreshModeButtons then\n"
        "\t\trefreshModeButtons()\n"
        "\tend\n"
        "end\n"
        "\n"
        "-- Mode buttons make the plugin discoverable instead of requiring the\n"
        "-- user to remember the number keys. The status line always shows the\n"
        "-- active mode and the key/right-click shortcuts.\n"
        "local statusLabel = Instance.new(\"TextLabel\")\n"
        "statusLabel.Name = \"Status\"\n"
        "statusLabel.Size = UDim2.new(1, -8, 0, 34)\n"
        "statusLabel.BackgroundTransparency = 1\n"
        "statusLabel.TextWrapped = true\n"
        "statusLabel.TextXAlignment = Enum.TextXAlignment.Left\n"
        "statusLabel.LayoutOrder = -2\n"
        "statusLabel.Parent = panel\n"
        "\n"
        "local modeGrid = Instance.new(\"Frame\")\n"
        "modeGrid.Name = \"ModeButtons\"\n"
        "modeGrid.Size = UDim2.new(1, -8, 0, 96)\n"
        "modeGrid.BackgroundTransparency = 1\n"
        "modeGrid.LayoutOrder = -1\n"
        "modeGrid.Parent = panel\n"
        "local modeLayout = Instance.new(\"UIGridLayout\")\n"
        "modeLayout.CellSize = UDim2.new(0.31, 0, 0, 27)\n"
        "modeLayout.CellPadding = UDim2.new(0.02, 0, 0, 5)\n"
        "modeLayout.SortOrder = Enum.SortOrder.LayoutOrder\n"
        "modeLayout.Parent = modeGrid\n"
        "\n"
        "for index, name in ipairs(MODES) do\n"
        "\tlocal button = Instance.new(\"TextButton\")\n"
        "\tbutton.Name = name\n"
        "\tbutton.Text = tostring(index) .. \" \" .. name\n"
        "\tbutton.LayoutOrder = index\n"
        "\tbutton.TextColor3 = Color3.fromRGB(255, 255, 255)\n"
        "\tbutton.Parent = modeGrid\n"
        "\tbutton.Activated:Connect(function()\n"
        "\t\tsetMode(name)\n"
        "\tend)\n"
        "\tmodeButtons[name] = button\n"
        "end\n"
        "\n"
        "function refreshModeButtons()\n"
        "\tfor name, button in pairs(modeButtons) do\n"
        "\t\tif name == placeMode then\n"
        "\t\t\tbutton.BackgroundColor3 = Color3.fromRGB(0, 120, 215)\n"
        "\t\telse\n"
        "\t\t\tbutton.BackgroundColor3 = Color3.fromRGB(60, 60, 60)\n"
        "\t\tend\n"
        "\tend\n"
        "\tstatusLabel.Text = \"Mode: \" .. placeMode .. \"  |  keys 1-6 or right-click to cycle\"\n"
        "end\n"
        "refreshModeButtons()\n",
        "mode buttons and status",
    )

    source = replace(
        source,
        "local mouse = plugin:GetMouse()\n"
        "mouse.Move:Connect(function()\n",
        "local mouse = plugin:GetMouse()\n"
        "local lastHover = 0\n"
        "mouse.Move:Connect(function()\n"
        "\t-- Throttle the per-move open-end scan so long layouts stay responsive.\n"
        "\tlocal now = os.clock()\n"
        "\tif now - lastHover < 0.03 then\n"
        "\t\treturn\n"
        "\tend\n"
        "\tlastHover = now\n",
        "hover throttle",
    )
    source = replace(
        source,
        "local _, color = evaluateSnap(cursorPos, e.heading, e.pos, e.heading, settings.RampRise)",
        "local _, color = evaluateSnap(cursorPos, e.heading, e.pos, e.heading, 0)",
        "hover snap evaluation",
    )

    source = replace(
        source,
        "\t\t\tif pendingEnd and e and e.piece ~= pendingEnd.piece then\n"
        "\t\t\t\tconnectEnds(pendingEnd, e)\n"
        "\t\t\t\tpendingEnd = nil\n",
        "\t\t\tif pendingEnd and e and e.piece ~= pendingEnd.piece then\n"
        "\t\t\t\trecordEdit(\"Connect\", function() connectEnds(pendingEnd, e) end)\n"
        "\t\t\t\tpendingEnd = nil\n",
        "connect undo",
    )
    source = replace(
        source,
        "\t\t\tif piece then\n\t\t\t\tplaceParallel(piece)\n\t\t\tend\n",
        "\t\t\tif piece then\n\t\t\t\trecordEdit(\"Parallel\", function() placeParallel(piece) end)\n\t\t\tend\n",
        "parallel undo",
    )
    source = replace(
        source,
        "\t\t\tif piece then\n"
        "\t\t\t\tlocal model = makeSignalModel(cursorPos)\n"
        "\t\t\t\tsnapSignal(model, piece)\n"
        "\t\t\t\tstampPiece(model, \"Signal\", model:GetPivot().Position.X, model:GetPivot().Position.Z,\n"
        "\t\t\t\t\tpiece:GetAttribute(\"H\") or 0, model:GetPivot().Position.Y)\n"
        "\t\t\tend\n",
        "\t\t\tif piece then\n"
        "\t\t\t\trecordEdit(\"Signal\", function()\n"
        "\t\t\t\t\tlocal model = makeSignalModel(cursorPos)\n"
        "\t\t\t\t\tsnapSignal(model, piece)\n"
        "\t\t\t\t\tstampPiece(model, \"Signal\", model:GetPivot().Position.X, model:GetPivot().Position.Z,\n"
        "\t\t\t\t\t\tpiece:GetAttribute(\"H\") or 0, model:GetPivot().Position.Y)\n"
        "\t\t\t\tend)\n"
        "\t\t\tend\n",
        "signal undo",
    )
    source = replace(
        source,
        "\t\telseif placeMode == \"Points\" then\n"
        "\t\t\tplacePoints(fromPos, heading)\n"
        "\t\telseif placeMode == \"Curve\" then\n"
        "\t\t\tlocal side = settings.curveSide or \"Right\"\n"
        "\t\t\tlocal points = arcPoints(fromPos, heading, settings.curveRadius, settings.curveAngle, side)\n"
        "\t\t\tlocal model = makePieceModel(\"Curve\", points)\n"
        "\t\t\tstampPiece(model, \"Curve\", fromPos.X, fromPos.Z, heading, fromPos.Y, {\n"
        "\t\t\t\tRadius = settings.curveRadius,\n"
        "\t\t\t\tAngle = settings.curveAngle,\n"
        "\t\t\t\tSide = side,\n"
        "\t\t\t\tEndX = points[#points].pos.X, EndY = points[#points].pos.Y,\n"
        "\t\t\t\tEndZ = points[#points].pos.Z, EndH = points[#points].heading,\n"
        "\t\t\t})\n"
        "\t\t\tclearGrassUnderPiece(model)\n"
        "\t\telse -- Straight\n"
        "\t\t\tplaceStraight(fromPos, heading, settings.straightLength, settings.RampRise)\n"
        "\t\tend\n",
        "\t\telseif placeMode == \"Points\" then\n"
        "\t\t\trecordEdit(\"Points\", function() placePoints(fromPos, heading) end)\n"
        "\t\telseif placeMode == \"Curve\" then\n"
        "\t\t\trecordEdit(\"Curve\", function()\n"
        "\t\t\t\tlocal side = settings.CurveSide or \"Right\"\n"
        "\t\t\t\tlocal points = arcPoints(fromPos, heading, settings.curveRadius, settings.curveAngle, side)\n"
        "\t\t\t\tlocal model = makePieceModel(\"Curve\", points)\n"
        "\t\t\t\tstampPiece(model, \"Curve\", fromPos.X, fromPos.Z, heading, fromPos.Y, {\n"
        "\t\t\t\t\tRadius = settings.curveRadius,\n"
        "\t\t\t\t\tAngle = settings.curveAngle,\n"
        "\t\t\t\t\tSide = side,\n"
        "\t\t\t\t\tEndX = points[#points].pos.X, EndY = points[#points].pos.Y,\n"
        "\t\t\t\t\tEndZ = points[#points].pos.Z, EndH = points[#points].heading,\n"
        "\t\t\t\t})\n"
        "\t\t\t\tclearGrassUnderPiece(model)\n"
        "\t\t\tend)\n"
        "\t\telse -- Straight\n"
        "\t\t\trecordEdit(\"Straight\", function() placeStraight(fromPos, heading, settings.straightLength, settings.RampRise) end)\n"
        "\t\tend\n",
        "points/curve/straight undo",
    )

    source = replace(
        source,
        'print("Kxko Rail Builder v25 initialized with all features.")\n',
        'print("Kxko Rail Builder v27 initialized with all features.")\n',
        "final print",
    )

    PLUGIN.write_text(source, encoding="utf-8")
    print(f"WROTE {PLUGIN} ({len(source)} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
