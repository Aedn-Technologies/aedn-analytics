# Creates an "Aedn Analytics" shortcut on the desktop of every user of this server.
# Run once in PowerShell (as administrator):  powershell -ExecutionPolicy Bypass -File C:\OperaAnalytics\scripts\create_shortcut.ps1
$base   = "C:\OperaAnalytics"
$target = @((Join-Path $base "venv\Scripts\pythonw.exe"), "C:\Program Files\Python312\pythonw.exe") |
          Where-Object { Test-Path $_ } | Select-Object -First 1      # 8.x venv, or v9's Python from Setup
$script = Join-Path $base "scripts\control_panel.pyw"
$desk   = [Environment]::GetFolderPath("CommonDesktopDirectory")
# v9.1: the product is now called Aedn Analytics - remove the icons with the old name (same programs behind them)
foreach ($old in @("OPERA Analytics.lnk", "OPERA Analytics Setup.lnk")) {
    $o = Join-Path $desk $old
    if (Test-Path $o) { Remove-Item $o -Force; Write-Host "Old shortcut removed: $o" }
}
$lnk    = Join-Path $desk "Aedn Analytics.lnk"
$ws = New-Object -ComObject WScript.Shell
$s  = $ws.CreateShortcut($lnk)
$s.TargetPath       = $target
$s.Arguments        = "`"$script`""
$s.WorkingDirectory = Join-Path $base "scripts"
$s.Description      = "Aedn Analytics Control Panel"
$s.IconLocation     = "$env:SystemRoot\System32\imageres.dll,144"
$s.Save()
function Set-RunAsAdmin($path) {
    # tick "Run as administrator" on the shortcut: one click shows the Windows prompt (Yes, or an administrator's
    # name and password for a standard user) instead of a second window asking again
    $b = [IO.File]::ReadAllBytes($path); $b[0x15] = $b[0x15] -bor 0x20; [IO.File]::WriteAllBytes($path, $b)
}
Set-RunAsAdmin $lnk
Write-Host "Shortcut created: $lnk"
# v9: the setup wizard too (install, check, repair, Metabase password)
$py = @("C:\Program Files\Python312\python.exe", (Join-Path $base "venv\Scripts\python.exe")) | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($py -and (Test-Path (Join-Path $base "scripts\setup_wizard.py"))) {
    $w = $ws.CreateShortcut((Join-Path $desk "Aedn Analytics Setup.lnk"))
    $w.TargetPath = $py
    $w.Arguments = "`"" + (Join-Path $base "scripts\setup_wizard.py") + "`""
    $w.WorkingDirectory = Join-Path $base "scripts"
    $w.Description = "Aedn Analytics setup wizard (asks for administrator rights)"
    $w.IconLocation = "$env:SystemRoot\System32\imageres.dll,109"
    $w.Save()
    Set-RunAsAdmin (Join-Path $desk "Aedn Analytics Setup.lnk")
    Write-Host "Shortcut created: $(Join-Path $desk 'Aedn Analytics Setup.lnk')"
}
