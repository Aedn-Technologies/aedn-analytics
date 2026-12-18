# Aedn Analytics - run Metabase in the background, from Windows startup, without a window.
#
# Run in PowerShell "as Administrator":
#   powershell -ExecutionPolicy Bypass -File C:\OperaAnalytics\scripts\metabase_service.ps1 install
#   ... metabase_service.ps1 status | start | stop | restart | uninstall
#
# How it works: a scheduled task "OPERA Analytics Metabase" starts C:\Metabase\start-metabase.bat as SYSTEM
# when Windows starts (and restarts it if it stops). There is no window to close, and signing out of the
# server does not stop it. The settings stay in start-metabase.bat (PostgreSQL app database, port 3000).
# "stop" keeps it stopped (also after a reboot) until "start". "uninstall" removes the task;
# start-metabase.bat can then be used by hand again, as before.

param([Parameter(Position = 0)][ValidateSet("install", "uninstall", "start", "stop", "restart", "status")]
      [string]$Action = "status",
      [string]$MetabaseDir = "C:\Metabase",
      [int]$Port = 3000)

$ErrorActionPreference = "Stop"
$TaskName = "OPERA Analytics Metabase"
$Bat      = Join-Path $MetabaseDir "start-metabase.bat"
$Log      = Join-Path $MetabaseDir "metabase.log"

function Test-Admin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-MetabaseProcess {
    Get-CimInstance Win32_Process -Filter "Name = 'java.exe' OR Name = 'javaw.exe'" |
        Where-Object { $_.CommandLine -like "*metabase.jar*" }
}

function Test-PortOpen {
    try { $c = New-Object Net.Sockets.TcpClient; $c.Connect("localhost", $Port); $c.Close(); return $true }
    catch { return $false }
}

function Show-Status {
    $p = Get-MetabaseProcess
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Write-Host ""
    if ($t) { Write-Host "Background task : installed ($($t.State))" } else { Write-Host "Background task : not installed" }
    if ($p) {
        foreach ($x in $p) {
            $proc = Get-Process -Id $x.ProcessId -ErrorAction SilentlyContinue
            $mb = if ($proc) { [int]($proc.WorkingSet64 / 1MB) } else { "?" }
            $since = if ($proc) { $proc.StartTime } else { "?" }
            Write-Host "Metabase        : running (process $($x.ProcessId), since $since, $mb MB memory)"
        }
    } else { Write-Host "Metabase        : NOT running" }
    if (Test-PortOpen) { Write-Host "Web page        : answering on port $Port" -ForegroundColor Green }
    else { Write-Host "Web page        : not answering on port $Port" -ForegroundColor Yellow }
    if (Test-Path $Log) {
        $l = Select-String -Path $Log -Pattern "Initialization COMPLETE|Initialization FAILED" | Select-Object -Last 1
        if ($l) { Write-Host "Last start      : $($l.Line.Substring(0, [Math]::Min(80, $l.Line.Length)))" }
    }
    Write-Host ""
}

function Stop-Metabase {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {   # disabled so it does not restart itself; "start" enables it again
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    }
    $p = Get-MetabaseProcess
    if (-not $p) { Write-Host "Metabase is not running."; return }
    Write-Host "Stopping Metabase..."
    foreach ($x in $p) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 30 -and ((Get-MetabaseProcess) -or (Test-PortOpen)); $i++) { Start-Sleep 1 }
    if (Get-MetabaseProcess) { Write-Host "Metabase did not stop - try again, or restart the server." -ForegroundColor Red; exit 1 }
    Write-Host "Metabase stopped." -ForegroundColor Green
}

function Start-Metabase {
    if (Get-MetabaseProcess) { Write-Host "Metabase is already running."; Show-Status; return }
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
        Write-Host "The background task is not installed - run:  metabase_service.ps1 install" -ForegroundColor Red; exit 1
    }
    # keep the log small: the previous run's log becomes metabase_<date>.log; copies older than 90 days go
    if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 0) {
        try { Rename-Item $Log ("metabase_{0:yyyyMMdd_HHmm}.log" -f (Get-Date)) -ErrorAction Stop } catch { }
    }
    Get-ChildItem $MetabaseDir -Filter "metabase_*.log" -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-90) } | Remove-Item -ErrorAction SilentlyContinue
    $since = Get-Date
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Starting Metabase (this takes 1-3 minutes)..."
    for ($i = 0; $i -lt 300; $i += 5) {
        Start-Sleep 5
        $l = $null
        if (Test-Path $Log) {
            $l = Select-String -Path $Log -Pattern "Initialization COMPLETE|Initialization FAILED" -ErrorAction SilentlyContinue |
                 Select-Object -Last 1
        }
        if ($l -and $l.Line -match "^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)") {
            if ([datetime]::ParseExact($Matches[1], "yyyy-MM-dd HH:mm:ss", $null) -ge $since.AddSeconds(-5)) {
                if ($l.Line -match "COMPLETE") { Write-Host "Metabase is up." -ForegroundColor Green }
                else { Write-Host "Metabase could not start - the last lines of the log:" -ForegroundColor Red
                       if (Test-Path $Log) { Get-Content $Log -Tail 15 } }
                Show-Status; return
            }
        }
        if ($i -gt 20 -and -not (Get-MetabaseProcess)) {
            Write-Host "Metabase stopped while starting - the last lines of the log:" -ForegroundColor Red
            $Launch = Join-Path $MetabaseDir "launcher.log"
            if (Test-Path $Launch) { Get-Content $Launch -Tail 15 }
            if (Test-Path $Log) { Get-Content $Log -Tail 15 }
            if (-not (Test-Path $Launch) -and -not (Test-Path $Log)) {
                Write-Host "No log was written: start-metabase.bat did not run - check the task 'OPERA Analytics Metabase' in Task Scheduler (Last Run Result)."
            }
            exit 1
        }
    }
    Write-Host "Still starting after 5 minutes - check with:  metabase_service.ps1 status" -ForegroundColor Yellow
}

if ($Action -ne "status" -and -not (Test-Admin)) {
    Write-Host "Please run PowerShell as Administrator (right-click > Run as administrator)." -ForegroundColor Red; exit 1
}

switch ($Action) {
    "install" {
        if (-not (Test-Path $Bat)) { Write-Host "Not found: $Bat" -ForegroundColor Red; exit 1 }
        $taskAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$Bat`"" -WorkingDirectory $MetabaseDir
        $trigger   = New-ScheduledTaskTrigger -AtStartup
        $trigger.Delay = "PT30S"                          # let PostgreSQL start first
        $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                     -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
                     -MultipleInstances IgnoreNew
        $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Settings $settings `
            -Principal $principal -Description "Metabase for OPERA Analytics (port $Port), no window" -Force | Out-Null
        # the settings file holds the app-database password: only Administrators and SYSTEM may read it
        try {
            icacls $Bat /inheritance:r /grant:r "*S-1-5-32-544:(F)" "*S-1-5-18:(F)" | Out-Null
        } catch { Write-Host "(note) could not tighten permissions on $Bat" }
        Write-Host "Background task installed." -ForegroundColor Green
        Write-Host "Moving Metabase into the background (the page is down for 1-3 minutes)..."
        Stop-Metabase
        Start-Metabase
        Write-Host "From now on: no black window. Use this script (or the Control Panel) to start, stop or restart."
    }
    "uninstall" {
        Stop-Metabase
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Background task removed. Start Metabase by hand with $Bat (keep its window open)." -ForegroundColor Green
    }
    "start"   { Start-Metabase }
    "stop"    { Stop-Metabase }
    "restart" { Stop-Metabase; Start-Metabase }
    "status"  { Show-Status }
}
