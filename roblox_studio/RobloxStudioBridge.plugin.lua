-- Kxko Roblox Studio Bridge Plugin
-- Install as a local Studio plugin. The local bridge only listens on 127.0.0.1.
local HttpService = game:GetService("HttpService")
local LogService = game:GetService("LogService")
local RunService = game:GetService("RunService")

local TOOLBAR = plugin:CreateToolbar("Kxko")
local OPEN_BUTTON = TOOLBAR:CreateButton(
    "KxkoBridge",
    "Connect Roblox Studio to your local Kxko agent",
    "rbxassetid://4458901886"
)

local widgetInfo = DockWidgetPluginGuiInfo.new(
    Enum.InitialDockState.Float, true, false, 420, 230, 320, 180
)
local widget = plugin:CreateDockWidgetPluginGui("KxkoRobloxBridge", widgetInfo)
widget.Title = "Kxko Studio Bridge"

local root = Instance.new("Frame")
root.Size = UDim2.fromScale(1, 1)
root.BackgroundColor3 = Color3.fromRGB(28, 30, 35)
root.Parent = widget

local title = Instance.new("TextLabel")
title.Size = UDim2.new(1, -24, 0, 30)
title.Position = UDim2.fromOffset(12, 8)
title.BackgroundTransparency = 1
title.Text = "Kxko · Roblox Studio"
title.TextColor3 = Color3.fromRGB(240, 240, 240)
title.Font = Enum.Font.GothamBold
title.TextSize = 16
title.TextXAlignment = Enum.TextXAlignment.Left
title.Parent = root

local tokenBox = Instance.new("TextBox")
tokenBox.Size = UDim2.new(1, -24, 0, 34)
tokenBox.Position = UDim2.fromOffset(12, 48)
tokenBox.PlaceholderText = "Paste the local bridge token from Kxko's console"
tokenBox.Text = tostring(plugin:GetSetting("KxkoBridgeToken") or "")
tokenBox.ClearTextOnFocus = false
tokenBox.TextTruncate = Enum.TextTruncate.AtEnd
tokenBox.BackgroundColor3 = Color3.fromRGB(48, 51, 58)
tokenBox.TextColor3 = Color3.fromRGB(245, 245, 245)
tokenBox.PlaceholderColor3 = Color3.fromRGB(165, 165, 165)
tokenBox.Font = Enum.Font.Code
tokenBox.TextSize = 12
tokenBox.Parent = root

local connectButton = Instance.new("TextButton")
connectButton.Size = UDim2.new(0, 110, 0, 32)
connectButton.Position = UDim2.fromOffset(12, 92)
connectButton.Text = "Connect"
connectButton.Font = Enum.Font.GothamBold
connectButton.TextSize = 13
connectButton.TextColor3 = Color3.new(1, 1, 1)
connectButton.BackgroundColor3 = Color3.fromRGB(183, 91, 43)
connectButton.Parent = root

local statusLabel = Instance.new("TextLabel")
statusLabel.Size = UDim2.new(1, -140, 0, 34)
statusLabel.Position = UDim2.fromOffset(132, 92)
statusLabel.BackgroundTransparency = 1
statusLabel.Text = "Not connected"
statusLabel.TextColor3 = Color3.fromRGB(210, 210, 210)
statusLabel.Font = Enum.Font.Gotham
statusLabel.TextSize = 12
statusLabel.TextWrapped = true
statusLabel.TextXAlignment = Enum.TextXAlignment.Left
statusLabel.Parent = root

local help = Instance.new("TextLabel")
help.Size = UDim2.new(1, -24, 0, 70)
help.Position = UDim2.fromOffset(12, 136)
help.BackgroundTransparency = 1
help.Text = "Keep Roblox Studio open. The plugin communicates only with the local Kxko bridge at 127.0.0.1:8766. Kxko can create and edit game objects and scripts in the active place."
help.TextColor3 = Color3.fromRGB(170, 175, 185)
help.Font = Enum.Font.Gotham
help.TextSize = 11
help.TextWrapped = true
help.TextXAlignment = Enum.TextXAlignment.Left
help.TextYAlignment = Enum.TextYAlignment.Top
help.Parent = root

local BASE_URL = "http://127.0.0.1:8766"
local PLUGIN_PROTOCOL_VERSION = "2026.12.06.2"
local EXPECTED_PLACE_ID = 109680537693500
local connected = false
local outputBuffer = {}
local MAX_OUTPUT = 100

LogService.MessageOut:Connect(function(message, messageType)
    table.insert(outputBuffer, {
        message = tostring(message):sub(1, 1200),
        severity = tostring(messageType),
        timestamp = os.time(),
    })
    while #outputBuffer > MAX_OUTPUT do
        table.remove(outputBuffer, 1)
    end
end)

local function request(method, path, token, body)
    local options = {
        Url = BASE_URL .. path,
        Method = method,
        Headers = {
            ["X-Kxko-Token"] = token,
            ["X-Kxko-Plugin-Version"] = PLUGIN_PROTOCOL_VERSION,
            ["Content-Type"] = "application/json",
        },
    }
    if body ~= nil then
        options.Body = HttpService:JSONEncode(body)
    end
    return HttpService:RequestAsync(options)
end

local function resolvePath(path)
    if type(path) ~= "string" or path == "" then
        return nil
    end
    local current = game
    for segment in string.gmatch(path, "[^%.]+") do
        if segment ~= "game" then
            current = current:FindFirstChild(segment)
            if not current then return nil end
        end
    end
    return current
end

local function explorerNode(instance, depth, maxDepth, budget)
    budget.count += 1
    local node = {
        name = instance.Name,
        class_name = instance.ClassName,
        path = instance:GetFullName(),
        children = {},
    }
    if depth < maxDepth and budget.count < 250 then
        for _, child in ipairs(instance:GetChildren()) do
            if budget.count >= 250 then break end
            table.insert(node.children, explorerNode(child, depth + 1, maxDepth, budget))
        end
    end
    return node
end

local function toVector3(value)
    if type(value) == "table" then
        local x, y, z
        if #value == 3 then
            x, y, z = value[1], value[2], value[3]
        else
            x = value.x or value.X
            y = value.y or value.Y
            z = value.z or value.Z
        end
        if x ~= nil and y ~= nil and z ~= nil then
            x, y, z = tonumber(x), tonumber(y), tonumber(z)
            if x and y and z then
                return Vector3.new(x, y, z)
            end
        end
    end
    error("Expected Vector3 as [x,y,z] or {x=...,y=...,z=...}")
end

local function toColor3(value)
    if type(value) == "string" then
        local hex = value:gsub("^#", "")
        if #hex == 6 and hex:match("^[%x]+$") then
            local r = tonumber(hex:sub(1, 2), 16) / 255
            local g = tonumber(hex:sub(3, 4), 16) / 255
            local b = tonumber(hex:sub(5, 6), 16) / 255
            return Color3.new(r, g, b)
        end
    elseif type(value) == "table" then
        local r, g, b
        if #value == 3 then
            r, g, b = value[1], value[2], value[3]
        else
            r, g, b = value.r or value.R, value.g or value.G, value.b or value.B
        end
        if r ~= nil and g ~= nil and b ~= nil then
            r, g, b = tonumber(r), tonumber(g), tonumber(b)
            if r and g and b then
                return Color3.new(
                    math.clamp(r, 0, 1),
                    math.clamp(g, 0, 1),
                    math.clamp(b, 0, 1)
                )
            end
        end
    end
    error("Expected Color3 as [r,g,b], {r=...,g=...,b=...}, or #RRGGBB")
end

local ALLOWED_CLASSES = {
    -- Geometry and model containers
    Part = true, MeshPart = true, WedgePart = true, CornerWedgePart = true,
    TrussPart = true, Seat = true, VehicleSeat = true, SpawnLocation = true,
    Model = true, Folder = true, Configuration = true,
    -- Scripts, values and interaction
    Script = true, LocalScript = true, ModuleScript = true, StringValue = true,
    BoolValue = true, IntValue = true, NumberValue = true, Vector3Value = true,
    Vector2Value = true, CFrameValue = true, Color3Value = true, ObjectValue = true,
    ProximityPrompt = true, ClickDetector = true, RemoteEvent = true, RemoteFunction = true,
    -- Appearance and effects
    Decal = true, Texture = true, SurfaceAppearance = true, SpecialMesh = true,
    PointLight = true, SpotLight = true, SurfaceLight = true, ParticleEmitter = true,
    Beam = true, Trail = true, Sound = true, Animation = true,
    -- Joints and physics
    Attachment = true, WeldConstraint = true, Motor6D = true, HingeConstraint = true,
    BallSocketConstraint = true, SpringConstraint = true, RopeConstraint = true,
    RodConstraint = true, PrismaticConstraint = true, CylindricalConstraint = true,
    UniversalConstraint = true, NoCollisionConstraint = true, AlignPosition = true,
    AlignOrientation = true, VectorForce = true, LinearVelocity = true,
    AngularVelocity = true, Torque = true,
    -- UI
    BillboardGui = true, SurfaceGui = true, ScreenGui = true, Frame = true,
    ScrollingFrame = true, TextLabel = true, TextButton = true, TextBox = true,
    ImageLabel = true, ImageButton = true, UIListLayout = true, UIGridLayout = true,
    UIPageLayout = true, UIPadding = true, UIAspectRatioConstraint = true,
    UIScale = true, UICorner = true, UIStroke = true, UIGradient = true,
}
local ALLOWED_PROPERTIES = {
    Name = true, Anchored = true, CanCollide = true, Transparency = true,
    Material = true, Size = true, Position = true, Color = true,
    Orientation = true, Shape = true, CastShadow = true, Reflectance = true,
    Value = true, Enabled = true, Brightness = true, Range = true,
    MaxActivationDistance = true, ActionText = true, ObjectText = true,
    Texture = true, TextureId = true, MeshId = true, Text = true,
    TextColor3 = true, TextSize = true, TextTransparency = true,
    BackgroundTransparency = true, Image = true, ImageColor3 = true,
    ImageTransparency = true, Volume = true, PlaybackSpeed = true,
    Looped = true, SoundId = true, AnimationId = true,
    RollOffMinDistance = true, RollOffMaxDistance = true, EmitterSize = true,
    RollOffMode = true,
    StudsPerTileU = true, StudsPerTileV = true, LightEmission = true,
    ZIndex = true, Visible = true, Active = true, Rotation = true,
    Face = true, ColorMap = true, MetalnessMap = true, NormalMap = true,
    RoughnessMap = true, MaterialVariant = true, Font = true,
    Scale = true, Offset = true, MeshType = true,
    -- Common ScreenGui/GuiObject properties for the track-builder interface.
    AnchorPoint = true, AutomaticSize = true, BackgroundColor3 = true,
    BorderColor3 = true, BorderSizePixel = true, CanvasPosition = true,
    CanvasSize = true, ClipsDescendants = true, DisplayOrder = true,
    IgnoreGuiInset = true, LayoutOrder = true, ResetOnSpawn = true,
    ScrollBarThickness = true, ScrollingDirection = true,
    ScrollingEnabled = true, TextXAlignment = true, TextYAlignment = true,
    TextWrapped = true, TextScaled = true, RichText = true, TextTruncate = true,
    TextStrokeColor3 = true, TextStrokeTransparency = true,
    ZIndexBehavior = true, SizeConstraint = true, Thickness = true,
}

local function toVector2(value)
    if type(value) == "table" then
        local x, y
        if #value == 2 then
            x, y = value[1], value[2]
        else
            x = value.x or value.X
            y = value.y or value.Y
        end
        x, y = tonumber(x), tonumber(y)
        if x and y then return Vector2.new(x, y) end
    end
    error("Expected Vector2 as [x,y] or {x=...,y=...}")
end

local function toUDim2(value)
    if type(value) == "table" then
        local xs, xo, ys, yo
        if #value == 4 then
            xs, xo, ys, yo = value[1], value[2], value[3], value[4]
        else
            xs = value.xScale or value.XScale or value.scaleX or 0
            xo = value.xOffset or value.XOffset or value.offsetX or 0
            ys = value.yScale or value.YScale or value.scaleY or 0
            yo = value.yOffset or value.YOffset or value.offsetY or 0
        end
        xs, xo, ys, yo = tonumber(xs), tonumber(xo), tonumber(ys), tonumber(yo)
        if xs and xo and ys and yo then
            return UDim2.new(xs, xo, ys, yo)
        end
    end
    error("Expected UDim2 as [xScale,xOffset,yScale,yOffset] or named xScale/xOffset/yScale/yOffset values")
end

local function applyProperties(instance, properties)
    if type(properties) ~= "table" then error("properties must be an object") end
    for key, value in pairs(properties) do
        if not ALLOWED_PROPERTIES[key] then
            error("Property is not allowlisted: " .. tostring(key))
        end
        if (key == "Size" or key == "Position") and instance:IsA("GuiObject") then
            value = toUDim2(value)
        elseif key == "CanvasSize" then
            value = toUDim2(value)
        elseif key == "Size" or key == "Position" or key == "Orientation" then
            value = toVector3(value)
        elseif key == "AnchorPoint" or key == "CanvasPosition" then
            value = toVector2(value)
        elseif key == "Color" or key == "TextColor3" or key == "ImageColor3"
            or key == "BackgroundColor3" or key == "BorderColor3" or key == "TextStrokeColor3" then
            value = toColor3(value)
        elseif key == "AutomaticSize" and type(value) == "string" then
            value = Enum.AutomaticSize[value]
            if not value then error("Unknown automatic-size mode") end
        elseif key == "TextXAlignment" and type(value) == "string" then
            value = Enum.TextXAlignment[value]
            if not value then error("Unknown text X alignment") end
        elseif key == "TextYAlignment" and type(value) == "string" then
            value = Enum.TextYAlignment[value]
            if not value then error("Unknown text Y alignment") end
        elseif key == "TextTruncate" and type(value) == "string" then
            value = Enum.TextTruncate[value]
            if not value then error("Unknown text truncate mode") end
        elseif key == "ScrollingDirection" and type(value) == "string" then
            value = Enum.ScrollingDirection[value]
            if not value then error("Unknown scrolling direction") end
        elseif key == "ZIndexBehavior" and type(value) == "string" then
            value = Enum.ZIndexBehavior[value]
            if not value then error("Unknown ZIndex behavior") end
        elseif key == "SizeConstraint" and type(value) == "string" then
            value = Enum.SizeConstraint[value]
            if not value then error("Unknown size constraint") end
        elseif key == "Material" and type(value) == "string" then
            value = Enum.Material[value]
            if not value then error("Unknown material") end
        elseif key == "Shape" and type(value) == "string" then
            value = Enum.PartType[value]
            if not value then error("Unknown part shape") end
        elseif key == "Face" and type(value) == "string" then
            value = Enum.NormalId[value]
            if not value then error("Unknown face") end
        elseif key == "RollOffMode" and type(value) == "string" then
            value = Enum.RollOffMode[value]
            if not value then error("Unknown sound roll-off mode") end
        elseif key == "MeshType" and type(value) == "string" then
            value = Enum.MeshType[value]
            if not value then error("Unknown mesh type") end
        elseif key == "Font" and type(value) == "string" then
            value = Enum.Font[value]
            if not value then error("Unknown font") end
        elseif key == "Scale" or key == "Offset" then
            value = toVector3(value)
        end
        instance[key] = value
    end
end

local function execute(command)
    local op = command.operation
    local args = command.arguments or {}

    if game.PlaceId ~= EXPECTED_PLACE_ID then
        error("Kxko is restricted to the owner's existing Place1 (place ID " .. tostring(EXPECTED_PLACE_ID) .. "). Current Studio place ID is " .. tostring(game.PlaceId) .. ".")
    end

    if op == "status" then
        return {
            success = true,
            place_id = game.PlaceId,
            game_id = game.GameId,
            place_name = game.Name,
            is_playing = RunService:IsRunning(),
            studio = true,
        }
    elseif op == "explorer" then
        local path = args.root_path or "game"
        local rootInstance = resolvePath(path)
        if not rootInstance then error("Explorer path not found: " .. tostring(path)) end
        local maxDepth = math.clamp(tonumber(args.max_depth) or 4, 1, 6)
        return {success = true, tree = explorerNode(rootInstance, 0, maxDepth, {count = 0})}
    elseif op == "read_script" then
        local target = resolvePath(args.path)
        if not target or not (target:IsA("Script") or target:IsA("LocalScript") or target:IsA("ModuleScript")) then
            error("Script not found at the requested Explorer path")
        end
        local source = target.Source
        if #source > 50000 then error("Script source exceeds 50 KB") end
        return {success = true, path = target:GetFullName(), class_name = target.ClassName, source = source}
    elseif op == "create_instance" then
        local className = args.class_name
        if type(className) ~= "string" or not ALLOWED_CLASSES[className] then
            error("Instance class " .. tostring(className) .. " is not allowlisted. Use a supported Roblox class name.")
        end
        local parent = resolvePath(args.parent_path or "game.Workspace")
        if not parent then error("Parent path not found") end
        local properties = args.properties or {}
        if className == "Sound" and properties.SoundId ~= nil
            and (type(properties.SoundId) ~= "string"
                or not string.match(properties.SoundId, "^rbxassetid://%d+$")) then
            error("SoundId must use a numeric Roblox asset ID (rbxassetid://<id>).")
        end
        local instance = Instance.new(className)
        instance.Name = tostring(args.name or className):sub(1, 100)
        applyProperties(instance, properties)
        instance.Parent = parent
        if (className == "Script" or className == "LocalScript" or className == "ModuleScript") and type(args.source) == "string" then
            if #args.source > 50000 then error("New script source exceeds 50 KB") end
            instance.Source = args.source
        end
        return {success = true, path = instance:GetFullName(), class_name = instance.ClassName}
    elseif op == "scenery_batch" then
        if args.name ~= "Kxko_Scenery" or args.parent_path ~= "game.Workspace" then
            error("scenery_batch is restricted to Kxko_Scenery under game.Workspace")
        end
        local groups = args.groups
        if type(groups) ~= "table" or #groups < 1 or #groups > 40 then
            error("scenery_batch requires 1 to 40 groups")
        end
        local parent = resolvePath("game.Workspace")
        if not parent then error("Workspace is unavailable") end
        local root = parent:FindFirstChild("Kxko_Scenery")
        local createdRoot = false
        if root and not root:IsA("Model") then
            error("Workspace.Kxko_Scenery exists but is not a Model")
        end
        if not root then
            root = Instance.new("Model")
            root.Name = "Kxko_Scenery"
            createdRoot = true
        end
        local createdGroups = {}
        local replacements = {}
        local totalParts = 0
        local ok, detail = pcall(function()
            local seenGroups = {}
            for _, group in ipairs(groups) do
                if type(group) ~= "table" or type(group.name) ~= "string"
                    or not string.match(group.name, "^[A-Za-z0-9_]+$") then
                    error("Invalid scenery group")
                end
                if seenGroups[group.name] then error("Duplicate scenery group in batch") end
                seenGroups[group.name] = true
                local existing = root:FindFirstChild(group.name)
                if existing and not existing:IsA("Model") then
                    error("Existing scenery group is not a Model: " .. group.name)
                end
                if type(group.parts) ~= "table" or #group.parts < 1 or #group.parts > 250 then
                    error("Invalid part list for scenery group " .. group.name)
                end
                -- Existing group names are intentional replacements, not errors.
                -- Build a complete replacement beside the old group. The old
                -- model is kept intact unless every group in this batch builds.
                local model = Instance.new("Model")
                model.Name = "__KxkoPending_" .. group.name
                model.Parent = root
                table.insert(createdGroups, model)
                table.insert(replacements, {old = existing, new = model, name = group.name})
                for _, item in ipairs(group.parts) do
                    if type(item) ~= "table" or type(item.name) ~= "string"
                        or not string.match(item.name, "^[A-Za-z0-9_]+$")
                        or type(item.properties) ~= "table" then
                        error("Invalid scenery part definition")
                    end
                    local className = item.class_name or "Part"
                    local properties = table.clone(item.properties)
                    -- Defensive recovery for older hosts that have not yet
                    -- normalized a class name mistakenly placed in Material.
                    local materialClass = {
                        WedgePart = "WedgePart",
                        CornerWedgePart = "CornerWedgePart",
                        Wedge = "WedgePart",
                        CornerWedge = "CornerWedgePart",
                    }
                    if materialClass[properties.Material] then
                        if className == "Part" then
                            className = materialClass[properties.Material]
                        end
                        properties.Material = "SmoothPlastic"
                        properties.Shape = nil
                    end
                    if className ~= "Part" and className ~= "WedgePart"
                        and className ~= "CornerWedgePart" then
                        error("Unsupported scenery class: " .. tostring(className))
                    end
                    if className ~= "Part" then
                        properties.Shape = nil
                    elseif properties.Shape == nil then
                        properties.Shape = "Block"
                    end
                    local part = Instance.new(className)
                    part.Name = item.name
                    applyProperties(part, properties)
                    if part.Anchored ~= true then error("Scenery parts must be anchored") end
                    part.Parent = model
                    -- Face textures use Roblox asset IDs. The owner can direct
                    -- Kxko to Creator Store/web-discovered assets; Roblox still
                    -- controls moderation, permissions and asset availability.
                    if item.textures ~= nil then
                        if type(item.textures) ~= "table" or #item.textures > 6 then
                            error("A scenery part may define up to six face textures")
                        end
                        local validFaces = {
                            Front = Enum.NormalId.Front, Back = Enum.NormalId.Back,
                            Top = Enum.NormalId.Top, Bottom = Enum.NormalId.Bottom,
                            Left = Enum.NormalId.Left, Right = Enum.NormalId.Right,
                        }
                        for _, definition in ipairs(item.textures) do
                            if type(definition) ~= "table" or type(definition.texture_id) ~= "string"
                                or not string.match(definition.texture_id, "^rbxassetid://%d+$")
                                or not validFaces[definition.face] then
                                error("Invalid scenery texture; use a numeric rbxassetid and valid face")
                            end
                            local texture = Instance.new("Texture")
                            texture.Name = "KxkoTexture_" .. definition.face
                            texture.Texture = definition.texture_id
                            texture.Face = validFaces[definition.face]
                            texture.StudsPerTileU = definition.studs_per_tile_u or 4
                            texture.StudsPerTileV = definition.studs_per_tile_v or 4
                            texture.Transparency = definition.transparency or 0
                            texture.Parent = part
                        end
                    end
                    -- Decals stretch one uploaded image over a face instead of
                    -- repeating it, which is useful for photo-like house facades.
                    if item.decals ~= nil then
                        if type(item.decals) ~= "table" or #item.decals > 6 then
                            error("A scenery part may define up to six face decals")
                        end
                        local decalFaces = {
                            Front = Enum.NormalId.Front, Back = Enum.NormalId.Back,
                            Top = Enum.NormalId.Top, Bottom = Enum.NormalId.Bottom,
                            Left = Enum.NormalId.Left, Right = Enum.NormalId.Right,
                        }
                        local seenDecalFaces = {}
                        for _, definition in ipairs(item.decals) do
                            if type(definition) ~= "table" or type(definition.image_id) ~= "string"
                                or not string.match(definition.image_id, "^rbxassetid://%d+$")
                                or not decalFaces[definition.face] or seenDecalFaces[definition.face] then
                                error("Invalid scenery decal; use a unique face and numeric rbxassetid")
                            end
                            seenDecalFaces[definition.face] = true
                            local decal = Instance.new("Decal")
                            decal.Name = "KxkoDecal_" .. definition.face
                            decal.Texture = definition.image_id
                            decal.Face = decalFaces[definition.face]
                            decal.Transparency = math.clamp(tonumber(definition.transparency) or 0, 0, 1)
                            decal.Parent = part
                        end
                    end
                    totalParts += 1
                    if totalParts > 350 then error("Scenery batch exceeds 350 parts") end
                end
            end
        end)
        if not ok then
            for _, model in ipairs(createdGroups) do
                if model.Parent then model:Destroy() end
            end
            if createdRoot then root:Destroy() end
            error(tostring(detail))
        end
        for _, replacement in ipairs(replacements) do
            if replacement.old and replacement.old.Parent then
                replacement.old:Destroy()
            end
            replacement.new.Name = replacement.name
        end
        if createdRoot then root.Parent = parent end
        return {
            success = true,
            path = root:GetFullName(),
            created_groups = #createdGroups,
            created_parts = totalParts,
            geometry_only = true,
            textured_materials = true,
        }
    elseif op == "update_instance" then
        local target = resolvePath(args.path)
        if not target or target == game then error("Target instance not found or protected") end
        applyProperties(target, args.properties or {})
        return {success = true, path = target:GetFullName(), class_name = target.ClassName}
    elseif op == "delete_instance" then
        local target = resolvePath(args.path)
        if not target or target == game or target.Parent == game then
            error("Target not found; game root and top-level services are protected")
        end
        local oldPath = target:GetFullName()
        target:Destroy()
        return {success = true, deleted_path = oldPath}
    elseif op == "write_script" then
        local target = resolvePath(args.path)
        if not target or not (target:IsA("Script") or target:IsA("LocalScript") or target:IsA("ModuleScript")) then
            error("Script not found at the requested Explorer path")
        end
        if type(args.source) ~= "string" or #args.source > 50000 then
            error("Script source must be a string no larger than 50 KB")
        end
        target.Source = args.source
        return {success = true, path = target:GetFullName(), bytes = #args.source}
    elseif op == "output" or op == "playtest" then
        local entries = {}
        local errors, warnings = 0, 0
        for _, item in ipairs(outputBuffer) do
            local severity = item.severity
            if string.find(severity, "Error") then errors += 1 end
            if string.find(severity, "Warning") then warnings += 1 end
            table.insert(entries, item)
        end
        return {
            success = true,
            is_playing = RunService:IsRunning(),
            errors = errors,
            warnings = warnings,
            entries = entries,
        }
    end
    error("Unsupported operation")
end

local function pollLoop(token)
    while connected do
        local ok, response = pcall(request, "GET", "/v1/plugin/poll", token)
        if not ok then
            connected = false
            statusLabel.Text = "Bridge connection lost · " .. tostring(response):sub(1, 100)
            statusLabel.TextColor3 = Color3.fromRGB(235, 120, 100)
            return
        end
        if not response.Success then
            connected = false
            statusLabel.Text = "Bridge rejected connection · HTTP " .. tostring(response.StatusCode)
            statusLabel.TextColor3 = Color3.fromRGB(235, 120, 100)
            return
        end

        if response.StatusCode == 200 and response.Body and #response.Body > 0 then
            local decodedOk, command = pcall(function()
                return HttpService:JSONDecode(response.Body)
            end)
            if not decodedOk or type(command) ~= "table" or type(command.id) ~= "string" then
                statusLabel.Text = "Received an invalid command from Kxko"
                statusLabel.TextColor3 = Color3.fromRGB(235, 170, 100)
            else
                local result
                local ran, value = pcall(execute, command)
                if ran and type(value) == "table" then
                    result = value
                else
                    result = {success = false, error = tostring(value):sub(1, 1000)}
                end

                local delivered = false
                local lastError = nil
                for attempt = 1, 3 do
                    local posted, postResponse = pcall(
                        request, "POST", "/v1/plugin/result", token,
                        {id = command.id, result = result}
                    )
                    if posted and postResponse.Success then
                        delivered = true
                        break
                    end
                    lastError = posted
                        and ("HTTP " .. tostring(postResponse.StatusCode))
                        or tostring(postResponse)
                    if attempt < 3 then task.wait(attempt) end
                end
                if not delivered then
                    connected = false
                    statusLabel.Text = "Could not return command result · " .. tostring(lastError):sub(1, 90)
                    statusLabel.TextColor3 = Color3.fromRGB(235, 120, 100)
                    return
                end
            end
        end
        task.wait(0.25)
    end
end

local pollRunning = false
local reconnectRunning = false
local startReconnectLoop

local function connectWithToken(token)
    token = tostring(token or ""):gsub("%s+", "")
    if #token < 40 then
        statusLabel.Text = "Token is missing or invalid"
        statusLabel.TextColor3 = Color3.fromRGB(235, 120, 100)
        return false
    end

    plugin:SetSetting("KxkoBridgeToken", token)
    -- This authenticated handshake verifies both the local server and token.
    -- A public /health response alone cannot prove that the plugin is paired.
    local ok, response = pcall(request, "GET", "/v1/plugin/hello", token)
    if not ok or not response.Success then
        local detail = ok
            and ("HTTP " .. tostring(response.StatusCode))
            or tostring(response)
        statusLabel.Text = "Bridge handshake failed · " .. detail:sub(1, 90)
        statusLabel.TextColor3 = Color3.fromRGB(235, 170, 100)
        return false
    end

    connected = true
    statusLabel.Text = "Authenticated · plugin " .. PLUGIN_PROTOCOL_VERSION
    statusLabel.TextColor3 = Color3.fromRGB(130, 220, 150)
    if not pollRunning then
        pollRunning = true
        task.spawn(function()
            pollLoop(token)
            pollRunning = false
            if not connected then
                startReconnectLoop(token)
            end
        end)
    end
    return true
end

startReconnectLoop = function(token)
    if reconnectRunning or connected then return end
    reconnectRunning = true
    task.spawn(function()
        -- Retry quietly while Studio and Kxko start in either order, and after
        -- a bridge restart or temporary localhost/HTTP permission failure.
        while not connected do
            if connectWithToken(token) then break end
            task.wait(5)
        end
        reconnectRunning = false
        -- A disconnect can happen just as the first successful handshake is
        -- finishing. Re-arm the retry loop rather than leaving Studio offline.
        if not connected then
            startReconnectLoop(token)
        end
    end)
end

connectButton.MouseButton1Click:Connect(function()
    local token = tokenBox.Text:gsub("%s+", "")
    if not connectWithToken(token) then
        startReconnectLoop(token)
    end
end)

OPEN_BUTTON.Click:Connect(function()
    widget.Enabled = not widget.Enabled
end)

-- Once the owner has paired this plugin once, reconnect automatically on
-- every future Studio launch and retry if the local bridge starts a little later.
local savedToken = plugin:GetSetting("KxkoBridgeToken")
if type(savedToken) == "string" and #savedToken >= 40 then
    tokenBox.Text = savedToken
    statusLabel.Text = "Saved token found · connecting to local Kxko bridge"
    startReconnectLoop(savedToken)
end
