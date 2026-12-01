$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$target = Join-Path $PSScriptRoot "kxko.py"
if (-not (Test-Path $target)) {
    throw "kxko.py was not found. Extract this archive into the Kxko project root."
}

$source = Get-Content $target -Raw
$oldImport = "import blender_tools`r`nfrom phone_bridge"
$newImport = "import blender_tools`r`nimport vision_tools`r`nfrom phone_bridge"

if ($source.Contains("import vision_tools")) {
    Write-Host "vision_tools is already imported; checking action integration."
} elseif ($source.Contains($oldImport)) {
    $source = $source.Replace($oldImport, $newImport)
} elseif ($source.Contains("import blender_tools`nfrom phone_bridge")) {
    $source = $source.Replace("import blender_tools`nfrom phone_bridge", "import blender_tools`nimport vision_tools`nfrom phone_bridge")
} else {
    throw "Could not find the expected import anchor. No changes were written."
}

$oldBlock = @'
        result = blender_tools.create_scene(
            action["scene"],
            WORKSPACE,
            timeout_seconds=min(blender_tools.MAX_SCENE_SECONDS, remaining),
        )
        return json.dumps(result, ensure_ascii=False)
'@
$newBlock = @'
        result = blender_tools.create_scene(
            action["scene"],
            WORKSPACE,
            timeout_seconds=min(blender_tools.MAX_SCENE_SECONDS, remaining),
        )
        result["visual_inspection"] = vision_tools.inspect_render(
            result["render_file"],
            WORKSPACE,
            CONFIG["endpoint"],
            budget=budget,
        )
        return json.dumps(result, ensure_ascii=False)
'@

if ($source.Contains($newBlock)) {
    Write-Host "Blender visual inspection is already integrated."
} elseif ($source.Contains($oldBlock)) {
    $source = $source.Replace($oldBlock, $newBlock)
} else {
    throw "Could not find the exact Blender action block. No changes were written."
}

$backup = "$target.before-vision-$(Get-Date -Format 'yyyyMMdd-HHmmss').bak"
Copy-Item $target $backup
Set-Content -Path $target -Value $source -Encoding UTF8

Write-Host "Backup created: $backup"
Write-Host "Kxko now attaches local visual inspection to Blender scene results."
Write-Host "No existing configuration or autonomy prompts were changed."
