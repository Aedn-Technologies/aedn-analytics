# Start, stop or restart the Print portal (scheduled task "OPERA Analytics Print Portal"). Run as administrator.
#   powershell -ExecutionPolicy Bypass -File portal_service.ps1 Start|Stop|Restart|Status
param([ValidateSet("Start", "Stop", "Restart", "Status")] [string]$Action = "Status")
$task = "OPERA Analytics Print Portal"
$ErrorActionPreference = "Stop"
try {
    if ($Action -in "Stop", "Restart") { Stop-ScheduledTask -TaskName $task; Write-Output "Print portal stopped." ; Start-Sleep -Seconds 3 }
    if ($Action -in "Start", "Restart") { Start-ScheduledTask -TaskName $task; Write-Output "Print portal started."; Start-Sleep -Seconds 3 }
    $state = (Get-ScheduledTask -TaskName $task).State
    Write-Output "Print portal task: $state"
    if ($state -eq "Running") {
        $port = 8095
        $m = Get-Content (Join-Path $PSScriptRoot "..\config\.env") -ErrorAction SilentlyContinue | Select-String '^PORTAL_PORT=(\d+)'
        if ($m) { $port = $m.Matches[0].Groups[1].Value }
        try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "http://localhost:$port/health"
              Write-Output "Answering on port ${port}: $($r.Content)" }
        catch { Write-Output "Starting up - it should answer within a few seconds." }
    }
} catch {
    Write-Output ("ERROR: " + $_.Exception.Message + " - run the Control Panel as administrator.")
    exit 1
}
