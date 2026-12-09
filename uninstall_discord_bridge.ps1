[CmdletBinding()]
param()
$ErrorActionPreference = "Stop"
$taskName = "Kxko Discord Notification Bridge"
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Removed sign-in startup task."
}
$package = Get-AppxPackage -Name "Kxko.DiscordNotificationBridge" -ErrorAction SilentlyContinue
if ($package) {
    Remove-AppxPackage -Package $package.PackageFullName
    Write-Host "Removed Kxko Discord Notification Bridge."
} else {
    Write-Host "The companion package is not installed."
}
Write-Host "The package-signing certificate is left in the current user's Trusted People store."
Write-Host "Remove it manually only if no other Kxko test package uses the same certificate."
