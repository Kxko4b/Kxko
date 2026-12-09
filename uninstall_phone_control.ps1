$ErrorActionPreference = "Continue"
$TaskName = "Kxko Phone Control Server"
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Get-NetFirewallRule -DisplayName "Kxko Phone Control (Private LAN)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
Write-Host "Kxko Phone Control auto-start and its firewall rule have been removed."
Write-Host "The local config and pairing token were kept in %LOCALAPPDATA%\KxkoControlDeck."