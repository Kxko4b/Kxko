[CmdletBinding()]
param([string]$KxkoHome,[int]$Port = 8765)
$ErrorActionPreference = "Stop"
# PowerShell can evaluate a parameter default before the script-root automatic
# variable is populated. Resolve the script location explicitly instead.
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = $PSScriptRoot }
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = Split-Path -Parent $MyInvocation.MyCommand.Path }
if ([string]::IsNullOrWhiteSpace($KxkoHome)) { $KxkoHome = (Get-Location).Path }
$KxkoHome = (Resolve-Path -LiteralPath $KxkoHome).Path
$Server = Join-Path $KxkoHome "phone_control_server.py"
if (-not (Test-Path $Server)) { throw "phone_control_server.py was not found in $KxkoHome" }
$PythonCommand = Get-Command python.exe -ErrorAction Stop
$Python = $PythonCommand.Source
$Pythonw = Join-Path (Split-Path $Python) "pythonw.exe"
if (Test-Path $Pythonw) { $Python = $Pythonw }
# Install the Windows media-session projection for track metadata and timeline data.
Write-Host "Installing Windows media-session support..."
& $PythonCommand.Source -m pip install --user winrt-Windows.Media.Control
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
$Action = New-ScheduledTaskAction -Execute $Python -Argument $Arguments -WorkingDirectory $KxkoHome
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