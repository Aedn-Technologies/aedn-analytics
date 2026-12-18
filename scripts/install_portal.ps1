# Aedn Analytics - install the Print portal so it starts with Windows.
# Run once in PowerShell "as Administrator":
#     powershell -ExecutionPolicy Bypass -File C:\OperaAnalytics\scripts\install_portal.ps1
# Remove again:
#     powershell -ExecutionPolicy Bypass -File C:\OperaAnalytics\scripts\install_portal.ps1 -Remove

param([switch]$Remove, [int]$Port = 8095)

$ErrorActionPreference = "Stop"
$TaskName = "OPERA Analytics Print Portal"
$RuleName = "OPERA Analytics Print Portal (TCP $Port)"
$Base     = Split-Path $PSScriptRoot -Parent
# v9 uses the Python installed by Setup; a 8.x server keeps its venv
$Python   = @((Join-Path $Base "venv\Scripts\python.exe"), "C:\Program Files\Python312\python.exe") |
            Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Python) { $Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
$Script   = Join-Path $PSScriptRoot "portal.py"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Please run PowerShell as Administrator (right-click > Run as administrator)." -ForegroundColor Red; exit 1
}

if ($Remove) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    Write-Host "Print portal removed." -ForegroundColor Green; exit 0
}

if (-not $Python -or -not (Test-Path $Python)) { Write-Host "Python not found (venv or C:\Program Files\Python312)" -ForegroundColor Red; exit 1 }
if (-not (Get-ChildItem (Join-Path $Base "config") -Filter "report_access*.json" -ErrorAction SilentlyContinue)) {
    Write-Host "Run 'Build the Reports menu' (python build_reports.py) first, then run this again." -ForegroundColor Yellow; exit 1
}

# 1. Start with Windows, in the background, restart if it stops
$action    = New-ScheduledTaskAction -Execute $Python -Argument "`"$Script`"" -WorkingDirectory $PSScriptRoot
$trigger   = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = "PT2M"                                   # give Metabase two minutes to start first
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Staff printing page for OPERA Analytics (port $Port)" -Force | Out-Null

# 2. Let office PCs reach it (domain and private networks only, not public)
Remove-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Protocol TCP -LocalPort $Port `
    -Profile Domain,Private -Action Allow | Out-Null

# 3. Start it now
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName $TaskName
Start-Sleep 8
try {
    $ok = (Invoke-WebRequest "http://localhost:$Port/health" -UseBasicParsing -TimeoutSec 10).Content -eq "ok"
} catch { $ok = $false }

if ($ok) {
    Write-Host "`nPrint portal is running." -ForegroundColor Green
    Write-Host "Staff open:  http://$($env:COMPUTERNAME):$Port"
    Write-Host "Who sees which report is set in Metabase: Admin > Permissions."
} else {
    Write-Host "`nThe portal did not answer yet. Check C:\OperaAnalytics\logs (portal log) or run:" -ForegroundColor Yellow
    Write-Host "    $Python `"$Script`""
}
