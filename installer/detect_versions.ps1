# Aedn Analytics - what is already installed on this server (run by Setup.exe before it changes anything).
# Writes KEY=VALUE lines (empty value = not found) to the file given. Reads only: changes nothing.
#   PG      highest PostgreSQL found (registry, else Program Files\PostgreSQL\*\bin\postgres.exe)
#   PY      Python in C:\Program Files\Python312 (the one Aedn Analytics runs on)
#   JAVA    highest 64-bit Java 21 or later (Eclipse Adoptium, Java, Microsoft) - Metabase needs 21+
#   MB      Metabase in C:\Metabase\metabase.jar (tag in version.properties)
#   CADDY   the HTTPS server in <app>\Prerequisites\caddy.exe
# (PowerShell names ignore case: $py and $PY would be the same variable, so the lists have other names)
param([Parameter(Mandatory = $true)][string]$Out, [string]$App = "C:\OperaAnalytics")
$ErrorActionPreference = "SilentlyContinue"
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Num($v) {   # "16.4-1" / "v0.65.7.2" / "21.0.5+11" -> comparable [version]-like string
    if ("$v" -match '(\d+(\.\d+){0,3})') { return $Matches[1] }; return ""
}
function Highest($list) {
    $best = ""; $bestV = $null
    foreach ($v in $list) {
        $n = Num $v; if (-not $n) { continue }
        $p = ($n.Split('.') + @('0', '0', '0'))[0..3] -join '.'
        $pv = [version]$p
        if (-not $bestV -or $pv -gt $bestV) { $bestV = $pv; $best = $n }
    }
    return $best
}

# PostgreSQL
$pgList = @()
Get-ChildItem "HKLM:\SOFTWARE\PostgreSQL\Installations" | ForEach-Object { $pgList += (Get-ItemProperty $_.PSPath).Version }
if (-not $pgList) {
    Get-ChildItem "$env:ProgramFiles\PostgreSQL\*\bin\postgres.exe" | ForEach-Object { $pgList += $_.VersionInfo.ProductVersion }
}
$PG = Highest $pgList

# Python 3.12 (the program's own path)
$PY = ""
$pyExe = "C:\Program Files\Python312\python.exe"
if (Test-Path $pyExe) { $o = (& $pyExe --version 2>&1 | Select-Object -First 1); if ("$o" -match '(\d+\.\d+\.\d+)') { $PY = $Matches[1] } else { $PY = "unknown" } }

# Java 21 or later, 64-bit
$jv = @()
foreach ($base in "$env:ProgramFiles\Eclipse Adoptium", "$env:ProgramFiles\Java", "$env:ProgramFiles\Microsoft") {
    Get-ChildItem "$base\*\bin\java.exe" | ForEach-Object {
        $rel = Join-Path (Split-Path (Split-Path $_.FullName)) "release"
        $v = $null
        if (Test-Path $rel) { $t = Get-Content $rel -Raw; if ($t -match 'JAVA_VERSION="([^"]+)"') { $v = $Matches[1] } }
        if (-not $v) { $v = $_.VersionInfo.ProductVersion }
        if ((Num $v) -and [int]((Num $v).Split('.')[0]) -ge 21) { $jv += $v }
    }
}
$JAVA = Highest $jv

# Metabase
$MB = ""
$jar = "C:\Metabase\metabase.jar"
if (Test-Path $jar) {
    try {
        $z = [System.IO.Compression.ZipFile]::OpenRead($jar)
        try {
            $e = $z.Entries | Where-Object { $_.FullName -eq "version.properties" } | Select-Object -First 1
            if ($e) { $r = New-Object System.IO.StreamReader($e.Open()); $t = $r.ReadToEnd(); $r.Close()
                      if ($t -match '(?m)^tag=(\S+)') { $MB = $Matches[1] } }
        } finally { $z.Dispose() }
    } catch { }
    if (-not $MB) { $MB = "unknown" }
}

# Caddy
$CADDY = ""
$caddyExe = Join-Path $App "Prerequisites\caddy.exe"
if (Test-Path $caddyExe) {
    $o = (& $caddyExe version 2>$null | Select-Object -First 1)
    if ($o -match '(v\d+\.\d+\.\d+)') { $CADDY = $Matches[1] } else { $CADDY = "unknown" }
}

@("PG=$PG", "PY=$PY", "JAVA=$JAVA", "MB=$MB", "CADDY=$CADDY") | Set-Content -Path $Out -Encoding ASCII
