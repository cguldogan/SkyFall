# Setup a Tier 1 Windows node on Tailscale (cua-spacesd in interactive logon session).
# Run from an interactive desktop PowerShell (not Session 0 / SSH).
param(
    [string]$NodeName = $env:COMPUTERNAME
)

$ErrorActionPreference = "Stop"

Write-Host "==> Installing Cua CLI & Spacesd on Windows ($NodeName)..."
if (-not (Get-Command cua -ErrorAction SilentlyContinue)) {
    irm https://cua.ai/install.ps1 | iex
}

$tsIp = (tailscale ip -4).Trim()
Write-Host "==> Tailscale IPv4: $tsIp"

Write-Host "==> Configuring cua-spacesd on Tailscale (no cloud relay)..."
cua host setup --tailnet --share desktop --name $NodeName

Write-Host "==> Ensuring Windows Firewall allows TCP 3211 & UDP 3212 from Tailscale (100.64.0.0/10) only..."
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if ($isAdmin) {
    if (-not (Get-NetFirewallRule -DisplayName "cua-spacesd Tailscale TCP 3211" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "cua-spacesd Tailscale TCP 3211" `
            -Direction Inbound -Protocol TCP -LocalPort 3211 -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null
    }
    if (-not (Get-NetFirewallRule -DisplayName "cua-spacesd Tailscale UDP 3212" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "cua-spacesd Tailscale UDP 3212" `
            -Direction Inbound -Protocol UDP -LocalPort 3212 -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null
    }
} else {
    Write-Warning "Not elevated — run in an Administrator PowerShell to add the Windows Firewall rule for Tailscale (100.64.0.0/10) port 3211."
}

Write-Host ""
Write-Host "==> IMPORTANT WINDOWS REMINDERS:"
Write-Host "  1. Keep this user signed in & unlocked (Windows blocks UI capture on the lock screen)."
Write-Host "  2. If configuring via RDP, disconnect with: tscon %sessionname% /dest:console"
Write-Host "  3. Verify from your controller Mac: curl -i http://${tsIp}:3211/health"
