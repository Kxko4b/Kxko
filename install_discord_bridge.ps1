[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][string]$CertificatePath
)
$ErrorActionPreference = "Stop"
$PackagePath = (Resolve-Path $PackagePath).Path
$CertificatePath = (Resolve-Path $CertificatePath).Path

Write-Host "Trusting the matching Kxko package certificate for the current Windows user..."
Import-Certificate -FilePath $CertificatePath -CertStoreLocation "Cert:\CurrentUser\TrustedPeople" | Out-Null

Write-Host "Installing Kxko Discord Notification Bridge..."
Add-AppxPackage -Path $PackagePath

$app = $null
for ($attempt = 0; $attempt -lt 10 -and -not $app; $attempt++) {
    $app = Get-StartApps | Where-Object { $_.Name -eq "Kxko Discord Notification Bridge" } | Select-Object -First 1
    if (-not $app) { Start-Sleep -Seconds 1 }
}
if (-not $app) {
    throw "The package installed, but Windows did not register its Start menu app entry."
}

$taskName = "Kxko Discord Notification Bridge"
$action = New-ScheduledTaskAction -Execute (Join-Path $env:WINDIR "explorer.exe") -Argument ("shell:AppsFolder\" + $app.AppID)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trigger.Delay = "PT30S"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description "Starts the Kxko Discord notification companion in the signed-in user session." -Force | Out-Null

Write-Host ""
Write-Host "Installed. The companion will start at sign-in." -ForegroundColor Green
Write-Host "On first launch, select 'Allow access and start' and approve the Windows notification permission prompt."
Write-Host "It forwards only Discord notifications to the local Kxko phone control server."
Start-Process -FilePath (Join-Path $env:WINDIR "explorer.exe") -ArgumentList ("shell:AppsFolder\" + $app.AppID)
