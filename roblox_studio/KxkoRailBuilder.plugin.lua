-- Kxko Rail Builder - Roblox Studio plugin
-- Builds editable track geometry in Workspace.CustomRailLayout.
-- Install: Studio > Plugins > Create New Plugin, replace the template with this file, save.
-- Uses Workspace.tracks as the alignment/reference model and leaves the original untouched.

local ChangeHistoryService = game:GetService("ChangeHistoryService")
local Selection = game:GetService("Selection")
local Workspace = game:GetService("Workspace")

local toolbar = plugin:CreateToolbar("Kxko Rail Builder")
local openButton = toolbar:CreateButton("Rail Builder", "Open track, point and signal placement tools", "")
openButton.ClickableWhenViewportHidden = true

local widgetInfo = DockWidgetPluginGuiInfo.new(
    Enum.InitialDockState.Right, false, false, 300, 390, 260, 300
)
local widget = plugin:CreateDockWidgetPluginGui("KxkoRailBuilderWidget", widgetInfo)
widget.Title = "Kxko Rail Builder"

local root = Instance.new("Frame")
root.Name = "Root"
root.Size = UDim2.fromScale(1, 1)
root.BackgroundColor3 = Color3.fromRGB(28, 30, 33)
root.BorderSizePixel = 0
root.Parent = widget

local function makeLabel(text, y, height, size)
    local label = Instance.new("TextLabel")
    label.Size = UDim2.new(1, -20, 0, height)
    label.Position = UDim2.new(0, 10, 0, y)
    label.BackgroundTransparency = 1
    label.Text = text
    label.TextColor3 = Color3.fromRGB(235, 238, 242)
    label.TextSize = size or 13
    label.Font = Enum.Font.Gotham
    label.TextXAlignment = Enum.TextXAlignment.Left
    label.TextWrapped = true
    label.Parent = root
    return label
end

makeLabel("TRACK LAYOUT BUILDER", 8, 24, 16)
makeLabel("Choose a tool, then click points in the 3D viewport.", 34, 34, 12)

local layout = Instance.new("Frame")
layout.Position = UDim2.new(0, 10, 0, 75)
layout.Size = UDim2.new(1, -20, 0, 150)
layout.BackgroundTransparency = 1
layout.Parent = root
local grid = Instance.new("UIGridLayout")
grid.CellSize = UDim2.new(0.5, -5, 0, 32)
grid.CellPadding = UDim2.new(0, 8, 0, 7)
grid.Parent = layout

local status = makeLabel("Tool: none", 235, 42, 12)
local help = makeLabel("Straight: 2 clicks. Curve: 3 clicks. Point: 3 clicks (toe, main, diverge). Signal: 1 click.", 278, 54, 11)

local function makeButton(text)
    local b = Instance.new("TextButton")
    b.Text = text
    b.BackgroundColor3 = Color3.fromRGB(54, 59, 65)
    b.TextColor3 = Color3.fromRGB(255, 255, 255)
    b.TextSize = 13
    b.Font = Enum.Font.GothamMedium
    b.BorderSizePixel = 0
    b.Parent = layout
    return b
end

local toolButtons = {
    Straight = makeButton("Straight"),
    Curve = makeButton("Curve"),
    Point = makeButton("Point / Switch"),
    Signal = makeButton("Signal"),
    Cancel = makeButton("Cancel"),
    Clear = makeButton("Select Layout")
}

local function getLayout()
    local folder = Workspace:FindFirstChild("CustomRailLayout")
    if not folder then
        folder = Instance.new("Folder")
        folder.Name = "CustomRailLayout"
        folder.Parent = Workspace
    end
    return folder
end

local activeTool = nil
local clicks = {}
local mouse = plugin:GetMouse()

local function setTool(name)
    activeTool = name
    clicks = {}
    status.Text = name and ("Tool: " .. name .. " — 0 points") or "Tool: none"
end

for name, button in pairs(toolButtons) do
    button.MouseButton1Click:Connect(function()
        if name == "Cancel" then
            setTool(nil)
        elseif name == "Clear" then
            local folder = Workspace:FindFirstChild("CustomRailLayout")
            if folder then Selection:Set({folder}) end
            status.Text = folder and "Selected CustomRailLayout in Explorer." or "No custom layout yet."
        else
            setTool(name)
        end
    end)
end

openButton.Click:Connect(function()
    widget.Enabled = not widget.Enabled
end)

local function flatPoint(p)
    return Vector3.new(p.X, p.Y, p.Z)
end

local function part(parent, name, size, cf, color, material)
    local p = Instance.new("Part")
    p.Name = name
    p.Size = size
    p.CFrame = cf
    p.Anchored = true
    p.CanCollide = true
    p.TopSurface = Enum.SurfaceType.Smooth
    p.BottomSurface = Enum.SurfaceType.Smooth
    p.Color = color
    p.Material = material or Enum.Material.Metal
    p.Parent = parent
    return p
end

local RAIL_GAUGE = 4.7
local RAIL_WIDTH = 0.22
local RAIL_HEIGHT = 0.28
local SLEEPER_SPACING = 2.5
local RAIL_COLOR = Color3.fromRGB(92, 96, 101)
local SLEEPER_COLOR = Color3.fromRGB(76, 59, 45)

local function makeTrackSegment(parent, a, b, prefix, sleepers)
    local delta = b - a
    local length = delta.Magnitude
    if length < 0.1 then return end
    local mid = (a + b) * 0.5
    local cf = CFrame.lookAt(mid, b)
    local right = cf.RightVector
    -- Track local right/left are horizontal; use world-up for the rail cross section.
    for _, side in ipairs({-1, 1}) do
        local offset = Vector3.new(right.X, 0, right.Z) * (RAIL_GAUGE * 0.5 * side)
        part(parent, prefix .. "_Rail_" .. side, Vector3.new(RAIL_WIDTH, RAIL_HEIGHT, length),
            CFrame.lookAt(mid + offset + Vector3.new(0, RAIL_HEIGHT * 0.5, 0), b + offset + Vector3.new(0, RAIL_HEIGHT * 0.5, 0)),
            RAIL_COLOR, Enum.Material.Metal)
    end
    if sleepers then
        local count = math.max(1, math.floor(length / SLEEPER_SPACING))
        for i = 0, count do
            local alpha = i / count
            local pos = a:Lerp(b, alpha)
            local tangent = delta.Unit
            local sleeperCf = CFrame.lookAt(pos + Vector3.new(0, -0.05, 0), pos + tangent)
            part(parent, prefix .. "_Sleeper_" .. i, Vector3.new(RAIL_GAUGE + 1.1, 0.22, 0.42),
                sleeperCf, SLEEPER_COLOR, Enum.Material.Wood)
        end
    end
end

local function drawPolyline(parent, points, prefix, sleepers)
    for i = 1, #points - 1 do
        makeTrackSegment(parent, points[i], points[i + 1], prefix .. "_" .. i, sleepers)
    end
end

local function bezier(a, b, c, steps)
    local points = {}
    for i = 0, steps do
        local t = i / steps
        local u = 1 - t
        points[#points + 1] = a * (u*u) + b * (2*u*t) + c * (t*t)
    end
    return points
end

local function createSignal(parent, pos, index)
    local model = Instance.new("Model")
    model.Name = "Signal_" .. index
    model.Parent = parent
    local base = pos + Vector3.new(0, 0.1, 0)
    part(model, "Post", Vector3.new(0.3, 5, 0.3), CFrame.new(base + Vector3.new(0, 2.5, 0)),
        Color3.fromRGB(40, 42, 44), Enum.Material.Metal)
    part(model, "SignalHead", Vector3.new(1.2, 1.7, 0.45), CFrame.new(base + Vector3.new(0, 4.7, 0)),
        Color3.fromRGB(25, 27, 29), Enum.Material.Metal)
    for i, color in ipairs({
        Color3.fromRGB(220, 48, 48),
        Color3.fromRGB(235, 190, 55),
        Color3.fromRGB(48, 210, 90)
    }) do
        local bulb = part(model, "Aspect_" .. i, Vector3.new(0.42, 0.42, 0.12),
            CFrame.new(base + Vector3.new(0, 5.15 - (i - 1) * 0.48, -0.29)),
            color, Enum.Material.Neon)
        bulb.CanCollide = false
    end
    model:SetAttribute("SignalType", "ThreeAspect")
    model:SetAttribute("Aspect", "Red")
    return model
end

local function createPoint(parent, toe, main, diverge, index)
    local model = Instance.new("Model")
    model.Name = "Point_" .. index
    model:SetAttribute("SwitchState", "MAIN")
    model:SetAttribute("RailwayObjectType", "Point")
    model.Parent = parent
    drawPolyline(model, {toe, main}, "MainRoute", true)
    drawPolyline(model, {toe, diverge}, "DivergingRoute", true)
    local centre = (toe + main + diverge) / 3
    local stand = part(model, "PointStand", Vector3.new(0.7, 1.2, 0.7),
        CFrame.new(centre + Vector3.new(-3.3, 0.7, 0)), Color3.fromRGB(30, 32, 34), Enum.Material.Metal)
    local handle = part(model, "Lever", Vector3.new(0.18, 1.3, 0.18),
        CFrame.new(centre + Vector3.new(-3.3, 1.8, 0)), Color3.fromRGB(220, 180, 65), Enum.Material.Metal)
    stand.CanCollide = false
    handle.CanCollide = false
    model:SetAttribute("MainLength", (main - toe).Magnitude)
    model:SetAttribute("DivergingLength", (diverge - toe).Magnitude)
    return model
end

local function finishAction()
    ChangeHistoryService:SetWaypoint("Kxko Rail Builder placement")
end

local clickConnection
clickConnection = mouse.Button1Down:Connect(function()
    if not widget.Enabled or not activeTool then return end
    local target = mouse.Target
    -- Clicks are made against the world; avoid placing on the plugin's own geometry.
    local hit = mouse.Hit.Position
    if target and target:IsDescendantOf(getLayout()) then return end
    clicks[#clicks + 1] = flatPoint(hit)
    status.Text = activeTool .. " — " .. #clicks .. " point(s)"
    local folder = getLayout()
    if activeTool == "Signal" and #clicks >= 1 then
        createSignal(folder, clicks[1], #folder:GetChildren() + 1)
        finishAction()
        setTool("Signal")
    elseif activeTool == "Straight" and #clicks >= 2 then
        drawPolyline(folder, clicks, "Straight_" .. (#folder:GetChildren() + 1), true)
        finishAction()
        setTool("Straight")
    elseif activeTool == "Curve" and #clicks >= 3 then
        local a, control, c = clicks[1], clicks[2], clicks[3]
        drawPolyline(folder, bezier(a, control, c, 24), "Curve_" .. (#folder:GetChildren() + 1), true)
        finishAction()
        setTool("Curve")
    elseif activeTool == "Point" and #clicks >= 3 then
        createPoint(folder, clicks[1], clicks[2], clicks[3], #folder:GetChildren() + 1)
        finishAction()
        setTool("Point")
    end
end)

widget:GetPropertyChangedSignal("Enabled"):Connect(function()
    if not widget.Enabled then setTool(nil) end
end)