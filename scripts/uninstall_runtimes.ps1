# Aedn Analytics - remove the runtimes Setup installed (only those ticked in the uninstaller).
#   uninstall_runtimes.ps1 [-PostgreSQL] [-Python] [-Java]
# Each is removed with its own uninstaller, silently. Run from a temporary copy (the uninstaller does this),
# because Python is removed too. The log is appended to %TEMP%\OperaAnalytics_uninstall_runtimes.log.
param([switch]$PostgreSQL, [switch]$Python, [switch]$Java)
$Log = Join-Path $env:TEMP "OperaAnalytics_uninstall_runtimes.log"
function Say($m) { $l = "$(Get-Date -Format 'HH:mm:ss')  $m"; Write-Host $l; Add-Content -Path $Log -Value $l }

function Get-Installed($pattern) {
    $keys = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
            "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    Get-ItemProperty $keys -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like $pattern -and $_.SystemComponent -ne 1 }   # the product, not its hidden parts
}

function Remove-App($pattern, $label) {
    $apps = @(Get-Installed $pattern)
    if (-not $apps) { Say "not found: $label"; return }
    foreach ($a in $apps) {
        $cmd = if ($a.QuietUninstallString) { $a.QuietUninstallString } else { $a.UninstallString }
        if ($cmd -match "msiexec") {
            $code = [regex]::Match($cmd, "\{[0-9A-Fa-f\-]+\}").Value
            $p = Start-Process msiexec.exe -ArgumentList "/x $code /qn /norestart" -Wait -PassThru
        } elseif ($a.DisplayName -like "PostgreSQL*") {
            $exe = [regex]::Match($cmd, '"([^"]+)"').Groups[1].Value
            if (-not $exe) { $exe = $cmd }
            $p = Start-Process $exe -ArgumentList "--mode unattended" -Wait -PassThru
        } else {
            $exe = [regex]::Match($cmd, '^"([^"]+)"').Groups[1].Value
            $rest = $cmd.Substring([Math]::Min($cmd.Length, $exe.Length + 2)).Trim()
            if ($rest -notmatch "/quiet") { $rest = "$rest /quiet" }
            $p = Start-Process $exe -ArgumentList $rest -Wait -PassThru
        }
        Say "$(if ($p.ExitCode -in 0, 3010) { 'removed' } else { "exit $($p.ExitCode)" }): $($a.DisplayName)"
    }
}

if ($PostgreSQL) {
    Stop-Service postgresql-16, postgresql-x64-16 -Force -ErrorAction SilentlyContinue   # Setup's name, EDB's default
    Remove-App "PostgreSQL 16*" "PostgreSQL 16"
    Say "note: PostgreSQL's data folder (C:\Program Files\PostgreSQL\16\data) is left by its uninstaller - delete it to free the space"
}
if ($Java) { Remove-App "Eclipse Temurin JRE*21*" "Java 21 (Temurin)" }
if ($Python) { Remove-App "Python 3.12*" "Python 3.12" }
Say "runtimes step finished"
