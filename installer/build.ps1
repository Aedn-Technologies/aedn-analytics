# Aedn Analytics - build Setup.exe on a Windows PC with internet access (one command).
#
#   powershell -ExecutionPolicy Bypass -File installer\build.ps1 -MetabaseVersion v0.56.9
#
# -MetabaseVersion  the Metabase version running at the property you are upgrading (Metabase > Settings > Admin > Troubleshooting,
#                   or the "About Metabase" menu), e.g. v0.56.9. Required: the installer must ship the same version.
# Downloads the runtimes into installer\runtimes, the Oracle JDBC driver into Prerequisites, the Python libraries
# into installer\wheels, runs the fresh-install test (a failure stops the build), then compiles
# installer\Output\Aedn_Analytics_Setup_<version>.exe with Inno Setup (version from scripts\version.py) and signs it
# when a code-signing certificate is given (-SignThumbprint, or -SignPfx with -SignPassword).
# Every file is looked for first (installer\runtimes, Prerequisites, installer\wheels, installer\testkit) and its
# VERSION is checked: the right version is used as it is, a wrong one is replaced (or, with -Offline, reported).
# -Offline never downloads: pre-download the files on another PC (README_BUILD.md, "Offline build") and copy them in.
# Nothing is installed on this PC except Inno Setup and Python 3.12 if they are missing (winget; not with -Offline).

param(
    [Parameter(Mandatory = $true)][string]$MetabaseVersion,
    [string]$PostgresVersion = "16.16-1",
    [string]$PythonVersion = "3.12.10",          # last 3.12 release with a Windows installer
    [string]$OjdbcVersion = "19.33.0.0",         # Oracle JDBC 19c from Maven Central
    [string]$SignThumbprint = "",                # code-signing certificate in the Windows certificate store
    [string]$SignPfx = "",                       # ...or a .pfx file
    [string]$SignPassword = "",
    [switch]$SkipTest,                           # emergencies only: builds without the fresh-install test
    [switch]$Offline                             # never download: use only files already in the folders below
)
$ErrorActionPreference = "Stop"
if ($MetabaseVersion -notmatch '^v\d+\.\d+\.\d+(\.\d+)?$') {
    throw "MetabaseVersion '$MetabaseVersion' is not a real version - use the one shown in Metabase > gear icon > About Metabase, e.g. v0.56.9"
}
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $Here
$Rt = Join-Path $Here "runtimes"
$Pre = Join-Path $Root "Prerequisites"
New-Item -ItemType Directory -Force -Path $Rt, $Pre, (Join-Path $Here "wheels") | Out-Null

function Step($t) { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
$Curl = Get-Command curl.exe -ErrorAction SilentlyContinue   # built into Windows 10/11: fast, with a progress bar
Add-Type -AssemblyName System.IO.Compression.FileSystem
$Missing = New-Object System.Collections.Generic.List[string]

# ---- what version is a file? ($null = cannot tell; the file is then accepted with a note)
function Read-ZipText($zip, $entry) {
    try {
        $z = [System.IO.Compression.ZipFile]::OpenRead($zip)
        try {
            $e = $z.Entries | Where-Object { $_.FullName -eq $entry } | Select-Object -First 1
            if (-not $e) { return $null }
            $r = New-Object System.IO.StreamReader($e.Open())
            try { return $r.ReadToEnd() } finally { $r.Close() }
        } finally { $z.Dispose() }
    } catch { return $null }
}
function Get-MsiVersion($path) {
    try {
        $wi = New-Object -ComObject WindowsInstaller.Installer
        $db = $wi.GetType().InvokeMember("OpenDatabase", "InvokeMethod", $null, $wi, @($path, 0))
        $v = $db.GetType().InvokeMember("OpenView", "InvokeMethod", $null, $db,
                                        @("SELECT Value FROM Property WHERE Property = 'ProductVersion'"))
        $v.GetType().InvokeMember("Execute", "InvokeMethod", $null, $v, $null) | Out-Null
        $rec = $v.GetType().InvokeMember("Fetch", "InvokeMethod", $null, $v, $null)
        $out = $rec.GetType().InvokeMember("StringData", "GetProperty", $null, $rec, 1)
        $v.GetType().InvokeMember("Close", "InvokeMethod", $null, $v, $null) | Out-Null
        return $out
    } catch { return $null }
}
function Get-FileVersion($kind, $path) {
    switch ($kind) {
        "metabase" { $t = Read-ZipText $path "version.properties"
                     if ($t -match '(?m)^tag=(\S+)') { return $Matches[1] }; return $null }
        "ojdbc"    { $t = Read-ZipText $path "META-INF/MANIFEST.MF"
                     if ($t -match '(?m)^Implementation-Version:\s*(\S+)') { return $Matches[1] }; return $null }
        "msi"      { return Get-MsiVersion $path }
        "caddy"    { try { $o = (& $path version 2>$null | Select-Object -First 1); if ($o -match '(v\d+\.\d+\.\d+)') { return $Matches[1] } } catch { }
                     return $null }
        "pgzip"    { try { $z = [System.IO.Compression.ZipFile]::OpenRead($path)
                           try { $ok = $z.Entries | Where-Object { $_.FullName -eq "pgsql/bin/initdb.exe" } | Select-Object -First 1 }
                           finally { $z.Dispose() } } catch { $ok = $null }
                     if (-not $ok) { return "not a PostgreSQL binaries zip" }
                     return "PostgreSQL tools" }
        default    { $vi = (Get-Item $path).VersionInfo
                     $v = @($vi.ProductVersion, $vi.FileVersion) | Where-Object { $_ } | Select-Object -First 1
                     if ($v) { return "$v".Trim() }; return $null }
    }
}

# ---- use the file if it is there and the right version; else download it (or, -Offline, list it as missing)
#      $want: a regex the version must match, e.g. '^3\.12\.'; $kind: how to read the version (see above)
function Get-File($url, $dest, $want = $null, $kind = "exe", $label = $null) {
    $name = Split-Path -Leaf $dest
    $label = if ($label) { $label } else { $name }
    if (Test-Path $dest) {
        $ver = $null
        if ($want) { $ver = Get-FileVersion $kind $dest }
        if (-not $want -or ($ver -and $ver -match $want)) {
            Write-Host ("  found    {0}  ({1:N0} MB{2}) - used as it is" -f $name, ((Get-Item $dest).Length / 1MB),
                        $(if ($ver) { ", version $ver" } else { "" })) -ForegroundColor Green
            return
        }
        if (-not $ver) {
            Write-Host ("  found    {0}  ({1:N0} MB) - version not readable from the file; used as it is (check it is {2})" -f `
                        $name, ((Get-Item $dest).Length / 1MB), $label) -ForegroundColor Yellow
            return
        }
        if ($Offline) {
            $Missing.Add("$name  - found version $ver, need $label  ($url)")
            return
        }
        Write-Host "  replace  $name  - version $ver is not $label" -ForegroundColor Yellow
        Move-Item $dest "$dest.old" -Force
    } elseif ($Offline) {
        $Missing.Add("$name  - not found; need $label  ($url)")
        return
    }
    Write-Host "  download $name" -ForegroundColor White
    $ok = $false
    $ErrorActionPreference = "Continue"    # curl draws its bar on the error stream; do not treat it as a failure
    if ($Curl) {
        & $Curl.Source -L --fail --retry 3 --progress-bar -o "$dest.part" $url
        $ok = ($LASTEXITCODE -eq 0)
    } else {
        $ProgressPreference = "Continue"
        try { Invoke-WebRequest -Uri $url -OutFile "$dest.part" -UseBasicParsing; $ok = $true } catch { $ok = $false }
    }
    $ErrorActionPreference = "Stop"
    if (-not $ok) {
        Remove-Item "$dest.part" -ErrorAction SilentlyContinue
        if (Test-Path "$dest.old") { Move-Item "$dest.old" $dest -Force }
        throw "Could not download $url - no internet? Download it on another PC, save it as $dest and run again (or use -Offline; README_BUILD.md, Offline build)."
    }
    Move-Item "$dest.part" $dest -Force
    Remove-Item "$dest.old" -ErrorAction SilentlyContinue
    $ver = if ($want) { Get-FileVersion $kind $dest } else { $null }
    Write-Host ("           done  ({0:N0} MB{1})" -f ((Get-Item $dest).Length / 1MB), $(if ($ver) { ", version $ver" } else { "" })) -ForegroundColor Green
    if ($want -and $ver -and $ver -notmatch $want) { throw "$name downloaded but it is version $ver, not $label - check the download address" }
}
function Stop-IfMissing($what) {
    if ($Missing.Count -eq 0) { return }
    Write-Host ""
    Write-Host "  Offline build: these files are missing or the wrong version ($what):" -ForegroundColor Red
    $Missing | ForEach-Object { Write-Host "    - $_" -ForegroundColor Red }
    throw "Copy the files listed above into place (exact names), then run build.ps1 -Offline again."
}

Step "1. Tools (Inno Setup, Python 3.12)"
$Iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc -and $Offline) { throw "Inno Setup 6 is not installed - offline: install it from a downloaded innosetup-6.x.exe (https://jrsoftware.org/isdl.php), then run again" }
if (-not $Iscc) {
    winget install --id JRSoftware.InnoSetup -e --accept-source-agreements --accept-package-agreements
    $Iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Iscc) { throw "Inno Setup not found - install it from https://jrsoftware.org/isdl.php and run again" }
}
Write-Host "  Inno Setup: $Iscc"
# any Python 3.9+ can download the 3.12 wheels (pip --python-version 3.12); find one without stopping on errors
function Find-Python {
    $ErrorActionPreference = "Continue"
    foreach ($cmd in @("py|-3.12", "py|-3", "python|", "python3|")) {
        $name, $opt = $cmd.Split("|")
        $extra = @()
        if ($opt) { $extra = @($opt) }
        try {
            $exe = & $name @extra -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path "$exe".Trim())) { return "$exe".Trim() }
        } catch { }
    }
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:ProgramFiles\Python312\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:ProgramFiles\Python313\python.exe")) {
        if (Test-Path $p) { return $p }
    }
    return $null
}
$Py = Find-Python
if (-not $Py -and $Offline) { throw "Python 3.9+ not found - offline: run installer\runtimes\python-3.12-amd64.exe on this PC (tick 'Add to PATH'), then run again" }
if (-not $Py) {
    Write-Host "  installing Python 3.12 with winget..."
    winget install --id Python.Python.3.12 -e --scope machine --accept-source-agreements --accept-package-agreements
    $Py = Find-Python
    if (-not $Py) { throw "Python not found - install Python 3.12 from https://www.python.org/downloads/windows/ (tick 'Add to PATH'), open a new PowerShell and run again" }
}
Write-Host "  Python: $Py"

Step "2. Runtimes"
Get-File "https://get.enterprisedb.com/postgresql/postgresql-$PostgresVersion-windows-x64.exe" (Join-Path $Rt "postgresql-16-windows-x64.exe") `
    '^16(\D|$)' "exe" "PostgreSQL 16.x"
Get-File "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe" (Join-Path $Rt "python-3.12-amd64.exe") `
    '^3\.12(\D|$)' "exe" "Python 3.12.x (64-bit)"
Get-File "https://api.adoptium.net/v3/installer/latest/21/ga/windows/x64/jre/hotspot/normal/eclipse?project=jdk" (Join-Path $Rt "temurin-21-jre-x64.msi") `
    '^21(\D|$)' "msi" "Temurin JRE 21 x64 (.msi)"
Get-File "https://downloads.metabase.com/$MetabaseVersion/metabase.jar" (Join-Path $Rt "metabase.jar") `
    ('^' + [regex]::Escape($MetabaseVersion) + '$') "metabase" "Metabase $MetabaseVersion"
Get-File "https://caddyserver.com/api/download?os=windows&arch=amd64" (Join-Path $Rt "caddy.exe") '^v2(\D|$)' "caddy" "Caddy v2 (Windows amd64)"

Step "3. Oracle files (Prerequisites)"
Get-File "https://repo1.maven.org/maven2/com/oracle/database/jdbc/ojdbc8/$OjdbcVersion/ojdbc8-$OjdbcVersion.jar" (Join-Path $Pre "ojdbc8.jar") `
    '^(19|2[0-9])(\D|$)' "ojdbc" "Oracle JDBC ojdbc8 19.x or later"
Stop-IfMissing "runtimes and Oracle driver"
if (-not (Get-ChildItem $Pre -Directory -Filter "instantclient*" -ErrorAction SilentlyContinue)) {
    Write-Host "  note     no Instant Client folder - only needed for OPERA on Oracle 11.2 (see Prerequisites\README.txt)" -ForegroundColor Yellow
}

Step "4. Python libraries (offline wheels)"
$Wh = Join-Path $Here "wheels"
# first: are all wheels already there (right versions for Python 3.12, 64-bit)? pip answers without the internet.
# pip writes "not found" on the error stream; Windows PowerShell 5.1 would stop the build on that, so it is relaxed here.
New-Item -ItemType Directory -Force -Path $Wh | Out-Null
$ErrorActionPreference = "Continue"
& $Py -m pip download -r (Join-Path $Here "requirements.txt") -d $Wh --only-binary=:all: --platform win_amd64 `
    --python-version 3.12 --no-index --find-links $Wh --quiet --disable-pip-version-check 2>&1 | Out-Null
$haveAll = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"
if ($haveAll) {
    Write-Host "  found    every library in installer\wheels - used as they are" -ForegroundColor Green
} elseif ($Offline) {
    throw "Offline build: installer\wheels is missing libraries. On a PC with internet run:  python -m pip download -r installer\requirements.txt -d wheels --only-binary=:all: --platform win_amd64 --python-version 3.12  and copy the wheels folder in."
} else {
    $ErrorActionPreference = "Continue"    # pip's warnings go to the error stream; only its exit code counts
    & $Py -m pip download -r (Join-Path $Here "requirements.txt") -d $Wh --only-binary=:all: `
        --platform win_amd64 --python-version 3.12 --progress-bar on 2>&1 | ForEach-Object { "$_" }
    $dl = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($dl -ne 0) { throw "pip download failed - check this PC's internet access (proxy?), or copy a wheels folder from an earlier build into installer\wheels" }
}
Write-Host "  $((Get-ChildItem (Join-Path $Here 'wheels') -Filter *.whl).Count) wheels"

Step "5. Licence texts"
$lic = Get-ChildItem (Join-Path $Root "Licences") -File
Write-Host "  $($lic.Count) file(s) in Licences: $($lic.Name -join ', ')"
if ($lic.Count -lt 2) { Write-Host "  note     add each component's licence text before a public release (README_BUILD step 5)" -ForegroundColor Yellow }

Step "6. Fresh-install test (fake OPERA, throw-away PostgreSQL)"
if ($SkipTest) {
    Write-Host "  SKIPPED (-SkipTest) - do not give this build to a hotel" -ForegroundColor Red
} else {
    $Kit = Join-Path $Here "testkit"
    New-Item -ItemType Directory -Force -Path $Kit | Out-Null
    $PgZip = Join-Path $Kit "postgresql-binaries.zip"
    Get-File "https://get.enterprisedb.com/postgresql/postgresql-$PostgresVersion-windows-x64-binaries.zip" $PgZip `
        '^PostgreSQL tools$' "pgzip" "PostgreSQL 16 binaries zip (Windows x64)"
    Stop-IfMissing "fresh-install test tools - or build with -SkipTest"
    $PgBin = Join-Path $Kit "pgsql\bin"
    if (-not (Test-Path (Join-Path $PgBin "initdb.exe"))) {
        Write-Host "  unpacking PostgreSQL tools for the test (not installed, not shipped)"
        Expand-Archive -Path $PgZip -DestinationPath $Kit -Force
    }
    $Venv = Join-Path $Kit "venv"
    $VPy = Join-Path $Venv "Scripts\python.exe"
    if (-not (Test-Path $VPy)) { & $Py -m venv $Venv; if ($LASTEXITCODE -ne 0) { throw "could not create the test environment" } }
    # the test's own libraries: from installer\wheels first (no internet needed when this PC has Python 3.12),
    # else from the internet; sqlglot is optional (without it the live-report SQL parse is skipped)
    $ErrorActionPreference = "Continue"    # pip messages on the error stream must not stop the build (PowerShell 5.1)
    & $VPy -m pip install --quiet --disable-pip-version-check --no-index --find-links $Wh -r (Join-Path $Here "requirements.txt") 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        if ($Offline) { throw "Offline build: the test needs Python 3.12 on this PC to use installer\wheels - install it from installer\runtimes\python-3.12-amd64.exe, or build with -SkipTest" }
        & $VPy -m pip install --quiet --disable-pip-version-check -r (Join-Path $Here "requirements.txt")
        if ($LASTEXITCODE -ne 0) { throw "could not install the Python libraries for the test" }
    }
    & $VPy -m pip install --quiet --disable-pip-version-check --find-links $Wh sqlglot 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host "  note     sqlglot not available - live report SQL parse skipped in the test" -ForegroundColor Yellow }
    $ErrorActionPreference = "Stop"
    # initdb drops administrator rights (restricted token): give this user full rights on the test folder explicitly
    & icacls $Kit /grant "${env:USERDOMAIN}\${env:USERNAME}:(OI)(CI)F" /Q | Out-Null
    & $VPy (Join-Path $Root "tests\fresh_install_test.py") --pg-bin $PgBin --work-dir $Kit
    if ($LASTEXITCODE -eq 0) {      # second pass: an April fiscal year named by its end year (FY2027)
        & $VPy (Join-Path $Root "tests\fresh_install_test.py") --pg-bin $PgBin --work-dir $Kit --fiscal 4:end
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Fresh-install test FAILED - Setup.exe was NOT built. Details: tests\last_result.txt and tests\last_failure.log"
    }
    Write-Host "  passed - result saved in tests\last_result.txt" -ForegroundColor Green
}

Step "7. Compile"
$Ver = (Select-String -Path (Join-Path $Root "scripts\version.py") -Pattern '^VERSION = "(.+)"').Matches[0].Groups[1].Value
Write-Host "  version $Ver (scripts\version.py)"
# the bundled versions, so Setup can compare them with what the server already has (it never replaces a newer one)
$B = @{ PgVer = Get-FileVersion "exe" (Join-Path $Rt "postgresql-16-windows-x64.exe")
        PyVer = Get-FileVersion "exe" (Join-Path $Rt "python-3.12-amd64.exe")
        JavaVer = Get-FileVersion "msi" (Join-Path $Rt "temurin-21-jre-x64.msi")
        MbVer = Get-FileVersion "metabase" (Join-Path $Rt "metabase.jar")
        CaddyVer = Get-FileVersion "caddy" (Join-Path $Rt "caddy.exe") }
# Python's installer reports 3.12.10150.0 for 3.12.10: back to the release number
if ($B.PyVer -match '^(\d+)\.(\d+)\.(\d+)') { $m = [int]$Matches[3]; if ($m -ge 1000) { $m = [math]::Floor($m / 1000) }
                                              $B.PyVer = "$($Matches[1]).$($Matches[2]).$m" }
# Java and PostgreSQL are only shown (never compared: any Java 21+ / any PostgreSQL counts), so a label is enough
if (-not $B.JavaVer) { $B.JavaVer = "21" }
if (-not $B.PgVer) { $B.PgVer = "16" }
foreach ($k in @($B.Keys)) {
    if (-not $B[$k]) { throw "Could not read the version of the bundled file for $k - Setup needs it to compare with the server" }
    Write-Host "  bundled $k = $($B[$k])"
}
& $Iscc "/DAppVersion=$Ver" "/DPgVer=$($B.PgVer)" "/DPyVer=$($B.PyVer)" "/DJavaVer=$($B.JavaVer)" "/DMbVer=$($B.MbVer)" `
    "/DCaddyVer=$($B.CaddyVer)" (Join-Path $Here "setup.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compile failed - see the messages above" }
$exe = Get-ChildItem (Join-Path $Here "Output") -Filter "Aedn_Analytics_Setup_$Ver.exe" | Select-Object -First 1

Step "8. Code signing"
if ($SignThumbprint -or $SignPfx) {
    $SignTool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
                Sort-Object FullName | Select-Object -Last 1
    if (-not $SignTool) { throw "signtool.exe not found - install the Windows SDK (Signing Tools), or build without signing" }
    $how = if ($SignThumbprint) { @("/sha1", $SignThumbprint) } else { @("/f", $SignPfx, "/p", $SignPassword) }
    & $SignTool.FullName sign @how /fd SHA256 /tr "http://timestamp.digicert.com" /td SHA256 `
        /d "Aedn Analytics Setup" $exe.FullName
    if ($LASTEXITCODE -ne 0) { throw "Signing failed - see the messages above" }
    & $SignTool.FullName verify /pa $exe.FullName | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "The signature does not verify" }
    Write-Host "  signed and verified" -ForegroundColor Green
} else {
    Write-Host "  not signed: Windows shows 'Unknown publisher' / SmartScreen on the server. Fine for testing;" -ForegroundColor Yellow
    Write-Host "  for hotels pass -SignThumbprint <cert> (see README_BUILD.md, Code signing)." -ForegroundColor Yellow
}
Write-Host ""
Write-Host "Built: $($exe.FullName)  ($([int]($exe.Length / 1MB)) MB)" -ForegroundColor Green
Write-Host "Copy it to the TEST server and run it as administrator."
