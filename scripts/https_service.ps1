# Start, stop or restart the HTTPS server (scheduled task "OPERA Analytics - HTTPS": dashboards on 443, Print portal
# on 8443). Run as administrator.   powershell -ExecutionPolicy Bypass -File https_service.ps1 Start|Stop|Restart|Status
param([ValidateSet("Start", "Stop", "Restart", "Status")] [string]$Action = "Status")
$task = "OPERA Analytics - HTTPS"
$ErrorActionPreference = "Stop"
try {
    if ($Action -in "Stop", "Restart") {
        Stop-ScheduledTask -TaskName $task
        Get-Process caddy -ErrorAction SilentlyContinue | Stop-Process -Force
        Write-Output "HTTPS server stopped."; Start-Sleep -Seconds 2
    }
    if ($Action -in "Start", "Restart") { Start-ScheduledTask -TaskName $task; Write-Output "HTTPS server started."; Start-Sleep -Seconds 8 }
    Write-Output ("HTTPS task: " + (Get-ScheduledTask -TaskName $task).State)
    foreach ($p in 443, 8443) {
        $l = Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue
        if ($l) { Write-Output "Port ${p}: answering" } else { Write-Output "Port ${p}: NOT answering - see logs\https.log" }
    }
} catch {
    Write-Output ("ERROR: " + $_.Exception.Message + " - run the Control Panel as administrator.")
    exit 1
}
