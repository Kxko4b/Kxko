[CmdletBinding()]
param([string]$KxkoHome,[int]$Port = 8765)
$ErrorActionPreference = "Stop"
# Resolve the repository path independently of PowerShell's parameter-default timing.
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = $PSScriptRoot }
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = Split-Path -Parent $MyInvocation.MyCommand.Path }
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = (Get-Location).Path }
$KxkoHome = (Resolve-Path -LiteralPath $KxkoHome).Path
$Server = Join-Path $KxkoHome "phone_control_server.py"
if (-not (Test-Path -LiteralPath $Server)) { throw "phone_control_server.py was not found in $KxkoHome" }

# Prefer the Python launcher. 'python.exe' can resolve to the Microsoft Store
# execution alias even when real Python installations are present.
$Python = $null
$Launcher = Get-Command py.exe -ErrorAction SilentlyContinue
if ($Launcher) {
    $LauncherOutput = & $Launcher.Source -0p 2>$null
    $PythonLines = @($LauncherOutput | Where-Object { $_ -match '^\s*-V:\S+\s+' })
    $PreferredLine = $PythonLines | Where-Object { $_ -match '^\s*-V:\S+\s+\*' } | Select-Object -First 1
    if (-not $PreferredLine) { $PreferredLine = $PythonLines | Select-Object -First 1 }
    if ($PreferredLine -and $PreferredLine -match '(?<path>[A-Za-z]:\\.*?python\.exe)\s*$') {
        $Candidate = $Matches.path.Trim()
        if (Test-Path -LiteralPath $Candidate) { $Python = $Candidate }
    }
}
if (-not $Python) {
    $PythonCommands = @(Get-Command python.exe -All -ErrorAction SilentlyContinue)
    foreach ($Command in $PythonCommands) {
        $Candidate = $Command.Source
        if ($Candidate -match '\\WindowsApps\\') { continue }
        if (Test-Path -LiteralPath $Candidate) {
            & $Candidate -c "import sys; print(sys.executable)" *> $null
            if ($LASTEXITCODE -eq 0) { $Python = $Candidate; break }
        }
    }
}
if (-not $Python) {
    throw "A working Python installation could not be found. The WindowsApps Store alias is not a real interpreter. Install Python, then verify it with 'py -0p'."
}
$Pythonw = Join-Path (Split-Path $Python) "pythonw.exe"
$PythonForTask = $Python
if (Test-Path -LiteralPath $Pythonw) { $PythonForTask = $Pythonw }
Write-Host "Using Python: $Python"
Write-Host "Installing Windows media-session support..."
& $Python -m pip install --user winrt-Windows.Media.Control
if ($LASTEXITCODE -ne 0) { Write-Warning "Could not install Windows media-session support. Kxko controls will still work, but track metadata and elapsed time will be unavailable until this package is installed." }

$StateDir = Join-Path $env:LOCALAPPDATA "KxkoControlDeck"
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
$Config = Join-Path $StateDir "config.json"
if (-not (Test-Path $Config)) {
    $Bytes = New-Object byte[] 48
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($Bytes)
    $Token = [Convert]::ToBase64String($Bytes).TrimEnd("=").Replace("+","-").Replace("/","_")
    @{pairing_token=$Token;created_at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()} | ConvertTo-Json | Set-Content -Encoding UTF8 $Config
} else { $Token = (Get-Content $Config -Raw | ConvertFrom-Json).pairing_token }
$TaskName = "Kxko Phone Control Server"
$Arguments = '-X utf8 "' + $Server + '"'
$Action = New-ScheduledTaskAction -Execute $PythonForTask -Argument $Arguments -WorkingDirectory $KxkoHome
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$Trigger.Delay = "PT20S"
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Description "Starts the Kxko local Wi-Fi phone control server after this Windows user signs in." -Force | Out-Null
try {
    $Rule = Get-NetFirewallRule -DisplayName "Kxko Phone Control (Private LAN)" -ErrorAction SilentlyContinue
    if (-not $Rule) { New-NetFirewallRule -DisplayName "Kxko Phone Control (Private LAN)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Profile Private | Out-Null }
    Write-Host "Private-network firewall rule installed."
} catch { Write-Warning "Could not create the firewall rule (this may require Administrator rights). The server may still work if Windows Firewall already allows Python." }
Write-Host ""
Write-Host "Kxko Phone Control is installed and will start when you sign in to Windows."
Write-Host "It runs in your user session because Amazon Music and Windows notifications belong to that session."
Write-Host "Pairing token (enter this on your phone):" -ForegroundColor Cyan
Write-Host $Token -ForegroundColor Yellow
Write-Host ""
Write-Host "Phone dashboard: http://<this-PC-local-IP>:$Port"
Write-Host "Do not expose this port to the internet or configure router port forwarding."
Write-Host ""
Write-Host "Starting the server now..."
Start-ScheduledTask -TaskName $TaskName
