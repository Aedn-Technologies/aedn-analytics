; Aedn Analytics - Windows installer (Inno Setup 6.3+). Build: see README_BUILD.md
; Setup.exe copies the program, installs the bundled runtimes silently (PostgreSQL, Python, Java, HTTPS server),
; installs the Python libraries offline, then starts the setup wizard (stages 0-13) in the browser.
; It never writes to OPERA and never stores a password: the wizard encrypts passwords in config\secrets.dat (DPAPI).

#define AppName "Aedn Analytics"
; technical names stay as before so upgrades keep working: install folder, AppId, scheduled tasks, databases
; build.ps1 passes the version from scripts\version.py (/DAppVersion=...); this is the fallback
#ifndef AppVersion
  #define AppVersion "9.1.0"
#endif
#define Publisher "Aedn Technologies (Tyrone Whittingham)"
#define PgInstaller "postgresql-16-windows-x64.exe"   ; file names as saved by build.ps1
#define PyInstaller "python-3.12-amd64.exe"
#define JavaMsi "temurin-21-jre-x64.msi"
; bundled versions, passed by build.ps1 (Setup compares them with what the server already has)
#ifndef PgVer
  #define PgVer "16"
#endif
#ifndef PyVer
  #define PyVer "3.12"
#endif
#ifndef JavaVer
  #define JavaVer "21"
#endif
#ifndef MbVer
  #define MbVer "unknown"
#endif
#ifndef CaddyVer
  #define CaddyVer "v2"
#endif

[Setup]
AppId={{CB0F4D80-1FA4-4C08-B9E8-714707D55633}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#Publisher}
DefaultDirName=C:\OperaAnalytics
DisableDirPage=no
DefaultGroupName={#AppName}
UsePreviousGroup=no
AppComments=Aedn Analytics - dashboards and reports for OPERA PMS. Developed by Tyrone Whittingham.
OutputBaseFilename=Aedn_Analytics_Setup_{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
; double-click is enough: Windows shows its administrator prompt (Yes, or an administrator's name and password)
MinVersion=10.0.17763
LicenseFile=..\Licences\LICENCE.txt
InfoBeforeFile=..\docs\BEFORE_YOU_INSTALL.txt
UninstallDisplayName={#AppName} {#AppVersion}
SetupLogging=yes
WizardStyle=modern
; an upgrade keeps config\ (settings, .env) and data: those files are never in the package
UsePreviousAppDir=yes
CloseApplications=yes

[Types]
Name: "full"; Description: "Full install on this server (recommended)"
Name: "custom"; Description: "Custom (PostgreSQL already installed, or on another server)"; Flags: iscustom

[Components]
Name: "app"; Description: "Aedn Analytics program and setup wizard"; Types: full custom; Flags: fixed
Name: "pg"; Description: "PostgreSQL {#PgVer} (analytics database)"; Types: full
Name: "py"; Description: "Python {#PyVer} runtime"; Types: full custom
Name: "java"; Description: "Java {#JavaVer} runtime (for Metabase)"; Types: full custom
Name: "mb"; Description: "Metabase {#MbVer} (dashboards) in C:\Metabase"; Types: full custom
Name: "https"; Description: "HTTPS web server (Caddy {#CaddyVer})"; Types: full custom

[Tasks]
Name: "desktopicon"; Description: "Desktop icons: Aedn Analytics (Control Panel) and Aedn Analytics Setup"; GroupDescription: "Shortcuts:"

[InstallDelete]
; v9.0.x: the v8 Oracle grant scripts moved to sql\legacy_v8 (an upgrade leaves no stray copies at the top)
Type: files; Name: "{app}\sql\02_*.sql"
Type: files; Name: "{app}\sql\03*.sql"
Type: files; Name: "{app}\sql\check_*.sql"
; v9.1: the product is now called Aedn Analytics - the icons and Start menu folder with the old name go
Type: files; Name: "{commondesktop}\OPERA Analytics.lnk"
Type: files; Name: "{commondesktop}\OPERA Analytics Setup.lnk"
Type: filesandordirs; Name: "{commonprograms}\OPERA Analytics"

[Files]
; program - config\ is never packaged, so an upgrade cannot overwrite settings or passwords
Source: "..\scripts\*"; DestDir: "{app}\scripts"; Excludes: "__pycache__,*.pyc"; Components: app; Flags: recursesubdirs ignoreversion
Source: "..\sql\*"; DestDir: "{app}\sql"; Components: app; Flags: recursesubdirs ignoreversion
Source: "..\dba_kit\*"; DestDir: "{app}\dba_kit"; Components: app; Flags: recursesubdirs ignoreversion
Source: "..\docs\*"; DestDir: "{app}\docs"; Components: app; Flags: recursesubdirs ignoreversion
Source: "..\Licences\*"; DestDir: "{app}\Licences"; Components: app; Flags: recursesubdirs ignoreversion
Source: "..\README.txt"; DestDir: "{app}"; Components: app; Flags: ignoreversion
Source: "requirements.txt"; DestDir: "{app}\installer"; Components: app; Flags: ignoreversion
Source: "wheels\*"; DestDir: "{app}\installer\wheels"; Components: app; Flags: recursesubdirs ignoreversion
; Oracle files (see Prerequisites\README.txt for the database versions they cover); kept if the user replaced them
Source: "..\Prerequisites\*"; DestDir: "{app}\Prerequisites"; Components: app; Flags: recursesubdirs onlyifdoesntexist
; runtimes, unpacked to a temporary folder and installed silently
Source: "runtimes\{#PgInstaller}"; DestDir: "{tmp}"; Components: pg; Flags: deleteafterinstall
Source: "runtimes\{#PyInstaller}"; DestDir: "{tmp}"; Components: py; Flags: deleteafterinstall
Source: "runtimes\{#JavaMsi}"; DestDir: "{tmp}"; Components: java; Flags: deleteafterinstall
; Metabase and Caddy are copied only when missing or older than the bundled one (never a newer one replaced)
Source: "runtimes\metabase.jar"; DestDir: "C:\Metabase"; Components: mb; Flags: ignoreversion; Check: NeedMetabase
Source: "runtimes\caddy.exe"; DestDir: "{app}\Prerequisites"; Components: https; Flags: ignoreversion; Check: NeedCaddy
Source: "detect_versions.ps1"; Flags: dontcopy

[Dirs]
Name: "{app}\config"; Permissions: admins-full system-full
Name: "{app}\logs"
Name: "{app}\branding"
Name: "{app}\reports"
Name: "{app}\imports\flash"
Name: "{app}\imports\birthdays"
Name: "C:\Metabase\plugins"; Components: mb

[Run]
Filename: "{tmp}\{#PyInstaller}"; Parameters: "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0 TargetDir=""C:\Program Files\Python312"""; StatusMsg: "Installing Python..."; Components: py; Check: NeedPython
Filename: "{tmp}\{#PgInstaller}"; Parameters: "--mode unattended --unattendedmodeui minimal --superpassword ""{code:PgPass}"" --servicename postgresql-16 --serverport 5432 --disable-components stackbuilder"; StatusMsg: "Installing PostgreSQL (a few minutes)..."; Components: pg; Check: NeedPostgres
Filename: "msiexec.exe"; Parameters: "/i ""{tmp}\{#JavaMsi}"" /qn ADDLOCAL=FeatureMain"; StatusMsg: "Installing Java..."; Components: java; Check: NeedJava
; config\ (settings and the encrypted password store): Administrators and SYSTEM only, nothing inherited
Filename: "icacls.exe"; Parameters: """{app}\config"" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F"; Flags: runhidden waituntilterminated
Filename: "C:\Program Files\Python312\python.exe"; Parameters: "-m pip install --no-index --find-links ""{app}\installer\wheels"" -r ""{app}\installer\requirements.txt"""; StatusMsg: "Installing Python libraries (offline)..."; Flags: runhidden waituntilterminated
; upgrade from passwords move from .env into the encrypted store (the .env keeps the names only)
Filename: "C:\Program Files\Python312\python.exe"; Parameters: """{app}\scripts\secrets_store.py"" --move-from-env"; StatusMsg: "Moving passwords into the encrypted store..."; Flags: runhidden waituntilterminated; Check: IsUpgrade
; Metabase / HTTPS were stopped only to replace an older version: start them again
Filename: "schtasks.exe"; Parameters: "/Run /TN ""OPERA Analytics Metabase"""; Flags: runhidden waituntilterminated; Check: StoppedMetabase
Filename: "schtasks.exe"; Parameters: "/Run /TN ""OPERA Analytics - HTTPS"""; Flags: runhidden waituntilterminated; Check: StoppedCaddy
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\create_shortcut.ps1"""; StatusMsg: "Creating desktop icons..."; Flags: runhidden waituntilterminated; Tasks: desktopicon
Filename: "C:\Program Files\Python312\python.exe"; Parameters: """{app}\scripts\setup_wizard.py"""; Description: "Start the setup wizard now"; Flags: postinstall nowait skipifsilent runascurrentuser

[Registry]
; which runtimes this Setup installed itself: uninstall offers to remove only those, never one that was already there
Root: HKLM; Subkey: "Software\Aedn Analytics\InstalledBySetup"; ValueType: string; ValueName: "PostgreSQL"; ValueData: "{#PgVer}"; Components: pg; Check: NeedPostgres
Root: HKLM; Subkey: "Software\Aedn Analytics\InstalledBySetup"; ValueType: string; ValueName: "Python"; ValueData: "{#PyVer}"; Components: py; Check: NeedPython
Root: HKLM; Subkey: "Software\Aedn Analytics\InstalledBySetup"; ValueType: string; ValueName: "Java"; ValueData: "{#JavaVer}"; Components: java; Check: NeedJava

[Icons]
Name: "{group}\Setup wizard"; Filename: "C:\Program Files\Python312\python.exe"; Parameters: """{app}\scripts\setup_wizard.py"""; WorkingDir: "{app}\scripts"
Name: "{group}\Control Panel"; Filename: "C:\Program Files\Python312\pythonw.exe"; Parameters: """{app}\scripts\control_panel.pyw"""; WorkingDir: "{app}\scripts"; IconFilename: "{sys}\imageres.dll"; IconIndex: 144
Name: "{group}\Manuals"; Filename: "{app}\docs"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{commondesktop}\{#AppName} Setup"; Filename: "C:\Program Files\Python312\python.exe"; Parameters: """{app}\scripts\setup_wizard.py"""; WorkingDir: "{app}\scripts"; Comment: "Setup wizard: install, check, repair (asks for administrator rights)"; Tasks: desktopicon
Name: "{commondesktop}\{#AppName}"; Filename: "C:\Program Files\Python312\pythonw.exe"; Parameters: """{app}\scripts\control_panel.pyw"""; WorkingDir: "{app}\scripts"; Comment: "Aedn Analytics Control Panel"; IconFilename: "{sys}\imageres.dll"; IconIndex: 144; Tasks: desktopicon

[UninstallDelete]
; files created after installation in the program folders (data folders are handled by uninstall.py)
Type: filesandordirs; Name: "{app}\scripts\__pycache__"
Type: filesandordirs; Name: "{app}\installer"
Type: dirifempty; Name: "{app}"

[Code]
var
  LicPage: TInputOptionWizardPage;
  PgPage: TInputQueryWizardPage;

function IsUpgrade(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\config\.env'));
end;

{ ---------------- what the server already has (read once, before any change) ---------------- }
var
  Found: TStringList;
  Detected, MbStopped, CaddyStopped: Boolean;
  PlanPage: TOutputMsgMemoWizardPage;

function NumPart(V: String; Index: Integer): Integer;
var i, n, part: Integer; c: Char; S: String;
begin
  { the Index-th number in a version text: 'v0.65.7.2' -> 0, 65, 7, 2; '16.4-1' -> 16, 4, 1 }
  Result := 0; part := 0; S := ''; n := Length(V);
  for i := 1 to n + 1 do begin
    if i <= n then c := V[i] else c := ' ';
    if (c >= '0') and (c <= '9') then S := S + c
    else if S <> '' then begin
      if part = Index then begin Result := StrToIntDef(S, 0); exit; end;
      part := part + 1; S := '';
    end;
  end;
end;

function CompareVer(A, B: String): Integer;
var i, x, y: Integer;
begin
  Result := 0;
  for i := 0 to 3 do begin
    x := NumPart(A, i); y := NumPart(B, i);
    if x > y then begin Result := 1; exit; end;
    if x < y then begin Result := -1; exit; end;
  end;
end;

procedure Detect();
var Tmp: String; Code: Integer; L: TArrayOfString; i: Integer;
begin
  if Detected then exit;
  Detected := True;
  Found := TStringList.Create;
  ExtractTemporaryFile('detect_versions.ps1');
  Tmp := ExpandConstant('{tmp}\found_versions.txt');
  Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\detect_versions.ps1') +
       '" -Out "' + Tmp + '" -App "' + WizardDirValue + '"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if LoadStringsFromFile(Tmp, L) then
    for i := 0 to GetArrayLength(L) - 1 do Found.Add(L[i]);
  Log('Already on this server: ' + Found.CommaText);
end;

function Have(Key: String): String;
var i: Integer;
begin
  Detect();
  Result := '';
  for i := 0 to Found.Count - 1 do
    if Pos(Key + '=', Found[i]) = 1 then begin
      Result := Trim(Copy(Found[i], Length(Key) + 2, 999)); exit;
    end;
end;

{ install only when missing or older; a newer or equal version is never replaced. PostgreSQL is never changed
  once present (a major upgrade needs a dump and restore): any version counts. }
function NeedPostgres(): Boolean;
begin
  Result := Have('PG') = '';
end;

function NeedPython(): Boolean;
begin
  Result := (Have('PY') = '') or ((Have('PY') <> 'unknown') and (CompareVer(Have('PY'), '{#PyVer}') < 0));
end;

function NeedJava(): Boolean;
begin
  Result := Have('JAVA') = '';    { any 64-bit Java 21 or later runs Metabase }
end;

function NeedMetabase(): Boolean;
begin
  Result := (Have('MB') = '') or ((Have('MB') <> 'unknown') and (CompareVer(Have('MB'), '{#MbVer}') < 0));
end;

function NeedCaddy(): Boolean;
begin
  Result := (Have('CADDY') = '') or ((Have('CADDY') <> 'unknown') and (CompareVer(Have('CADDY'), '{#CaddyVer}') < 0));
end;

function StoppedMetabase(): Boolean; begin Result := MbStopped; end;
function StoppedCaddy(): Boolean; begin Result := CaddyStopped; end;

function PlanLine(Name, Key, Bundled: String; Need: Boolean; Comp: String): String;
begin
  if not WizardIsComponentSelected(Comp) then
    Result := Name + ': not selected - left as it is'
  else if Have(Key) = '' then
    Result := Name + ': not found - install ' + Bundled
  else if Need then
    Result := Name + ': ' + Have(Key) + ' found, older - update to ' + Bundled
  else if Have(Key) = 'unknown' then
    Result := Name + ': found (version not readable) - kept as it is'
  else
    Result := Name + ': ' + Have(Key) + ' found - kept (setup has ' + Bundled + ')';
end;

function PlanText(): String;
begin
  Result := PlanLine('PostgreSQL', 'PG', '{#PgVer}', NeedPostgres(), 'pg') + #13#10 +
            PlanLine('Python', 'PY', '{#PyVer}', NeedPython(), 'py') + #13#10 +
            PlanLine('Java', 'JAVA', '{#JavaVer}', NeedJava(), 'java') + #13#10 +
            PlanLine('Metabase', 'MB', '{#MbVer}', NeedMetabase(), 'mb') + #13#10 +
            PlanLine('HTTPS server (Caddy)', 'CADDY', '{#CaddyVer}', NeedCaddy(), 'https') + #13#10 + #13#10 +
            'Aedn Analytics program: {#AppVersion}. Settings, passwords and data are kept.' + #13#10 +
            'Nothing already installed is replaced unless it is older than the version in this setup. ' +
            'Metabase or the HTTPS server is stopped only while an older copy is replaced, and started again.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  Result := '';
  { only when an older copy will really be replaced: stop what holds the file }
  if WizardIsComponentSelected('mb') and NeedMetabase() and FileExists('C:\Metabase\metabase.jar') then begin
    Exec('schtasks.exe', '/End /TN "OPERA Analytics Metabase"', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Exec('powershell.exe', '-NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -like ''java*.exe'') ' +
         '-and ($_.CommandLine -like ''*metabase.jar*'') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Start-Sleep 3"',
         '', SW_HIDE, ewWaitUntilTerminated, Code);
    MbStopped := True;
  end;
  if WizardIsComponentSelected('https') and NeedCaddy() and FileExists(WizardDirValue + '\Prerequisites\caddy.exe') then begin
    Exec('schtasks.exe', '/End /TN "OPERA Analytics - HTTPS"', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Exec('taskkill.exe', '/F /IM caddy.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
    CaddyStopped := True;
  end;
end;

function PgPass(Param: String): String;
begin
  Result := PgPage.Values[0];
end;

procedure InitializeWizard();
begin
  { the same four licence confirmations as wizard stage 0; Setup cannot continue without them }
  LicPage := CreateInputOptionPage(wpLicense, 'Licence confirmations', 'Tick each box to continue',
    'These confirmations are recorded in the acceptance report.', False, False);
  LicPage.Add('I accept the Aedn Analytics licence (GNU AGPL-3.0: free and open source, provided as is, without warranty).');
  LicPage.Add('My organisation has confirmed that read-only access to the OPERA database is allowed under our OPERA licence and support terms.');
  LicPage.Add('I accept the licences of the bundled components (PostgreSQL, Python, Java, Metabase AGPL-3.0, Caddy).');
  LicPage.Add('I accept Oracle''s licences for the included JDBC driver and Instant Client.');
  PgPage := CreateInputQueryPage(wpSelectComponents, 'PostgreSQL administrator password',
    'Choose the password for the PostgreSQL administrator account (postgres)',
    'Keep it safe: the setup wizard asks for it once and stores it encrypted on this server. At least 12 characters.');
  PgPage.Add('Password:', True);
  PgPage.Add('Type it again:', True);
  PlanPage := CreateOutputMsgMemoPage(PgPage.ID, 'What Setup will do',
    'Found on this server, and what happens to each', 'Click Back to change the components, or Next to continue.', '');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = PlanPage.ID then PlanPage.RichEditViewer.Lines.Text := PlanText();
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = PgPage.ID) and ((not WizardIsComponentSelected('pg')) or (not NeedPostgres()));
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var i: Integer;
begin
  Result := True;
  { an unattended install (/VERYSILENT) must pass /CONFIRMLICENCES=1 to state the four confirmations }
  if (CurPageID = LicPage.ID) and WizardSilent() and (ExpandConstant('{param:CONFIRMLICENCES|0}') = '1') then exit;
  if CurPageID = LicPage.ID then
    for i := 0 to 3 do
      if not LicPage.Values[i] then begin
        MsgBox('Please tick all four confirmations to continue.', mbError, MB_OK);
        Result := False;
        exit;
      end;
  if (CurPageID = PgPage.ID) then begin
    if Length(PgPage.Values[0]) < 12 then begin
      MsgBox('The password needs at least 12 characters.', mbError, MB_OK); Result := False;
    end else if PgPage.Values[0] <> PgPage.Values[1] then begin
      MsgBox('The two passwords are different.', mbError, MB_OK); Result := False;
    end;
  end;
end;

{ ---------------- uninstall: show what is removed, choose what to keep ---------------- }
var
  UKeep, URmPg, URmPy, URmJava: TNewCheckBox;
  KeepData, RmPg, RmPy, RmJava: Boolean;

function OursRt(Name: String): Boolean;
begin
  Result := RegValueExists(HKLM, 'Software\Aedn Analytics\InstalledBySetup', Name);
end;

procedure KeepClick(Sender: TObject);
begin
  URmPg.Enabled := (not UKeep.Checked) and OursRt('PostgreSQL');
  if not URmPg.Enabled then URmPg.Checked := False;
end;

function InitializeUninstall(): Boolean;
var
  F: TSetupForm; T: TNewStaticText; OkB, CancelB: TNewButton; Y: Integer;
begin
  F := CreateCustomForm(ScaleX(560), ScaleY(400), False, False);
  try
    F.Caption := 'Uninstall {#AppName}';
    T := TNewStaticText.Create(F); T.Parent := F; T.Left := ScaleX(16); T.Top := ScaleY(12);
    T.Width := F.ClientWidth - ScaleX(32); T.AutoSize := False; T.WordWrap := True; T.Height := ScaleY(150);
    T.Caption := 'This removes: the program files; the scheduled tasks (loads, backup, Metabase, Print portal, HTTPS); ' +
      'running Metabase, portal and HTTPS processes; the firewall rules; the HTTPS certificate on this server; the ' +
      'C:\Metabase folder; desktop and Start menu icons.' + #13#10#13#10 +
      'OPERA is never touched. Backups in the backup folder are always kept. A removal log is written to the TEMP folder.';
    Y := ScaleY(170);
    UKeep := TNewCheckBox.Create(F); UKeep.Parent := F; UKeep.Left := ScaleX(16); UKeep.Top := Y; UKeep.Width := F.ClientWidth - ScaleX(32);
    UKeep.Caption := 'Keep the data: databases, settings, passwords, reports (recommended - a new install picks them up)';
    UKeep.Checked := True; UKeep.OnClick := @KeepClick;
    URmPg := TNewCheckBox.Create(F); URmPg.Parent := F; URmPg.Left := ScaleX(16); URmPg.Top := Y + ScaleY(32); URmPg.Width := UKeep.Width;
    URmPg.Caption := 'Also remove PostgreSQL 16 (only when the data is not kept)'; URmPg.Enabled := False;
    URmPy := TNewCheckBox.Create(F); URmPy.Parent := F; URmPy.Left := ScaleX(16); URmPy.Top := Y + ScaleY(64); URmPy.Width := UKeep.Width;
    URmPy.Caption := 'Also remove Python 3.12 (leave it if other programs on this server use it)';
    URmJava := TNewCheckBox.Create(F); URmJava.Parent := F; URmJava.Left := ScaleX(16); URmJava.Top := Y + ScaleY(96); URmJava.Width := UKeep.Width;
    URmJava.Caption := 'Also remove Java 21 (leave it if other programs on this server use it)';
    { a runtime that was on the server before Aedn Analytics is never offered for removal }
    if not OursRt('Python') then begin URmPy.Enabled := False; URmPy.Caption := 'Python: was already on this server - left as it is'; end;
    if not OursRt('Java') then begin URmJava.Enabled := False; URmJava.Caption := 'Java: was already on this server - left as it is'; end;
    if not OursRt('PostgreSQL') then URmPg.Caption := 'PostgreSQL: was already on this server - left as it is';
    OkB := TNewButton.Create(F); OkB.Parent := F; OkB.Caption := 'Uninstall'; OkB.ModalResult := mrOk;
    OkB.Width := ScaleX(90); OkB.Height := ScaleY(26); OkB.Top := F.ClientHeight - ScaleY(42); OkB.Left := F.ClientWidth - ScaleX(200);
    CancelB := TNewButton.Create(F); CancelB.Parent := F; CancelB.Caption := 'Cancel'; CancelB.ModalResult := mrCancel;
    CancelB.Width := ScaleX(90); CancelB.Height := ScaleY(26); CancelB.Top := OkB.Top; CancelB.Left := F.ClientWidth - ScaleX(100);
    Result := F.ShowModal() = mrOk;
    if Result and (not UKeep.Checked) then
      Result := MsgBox('The analytics databases, settings and reports will be deleted (a final backup is made first ' +
        'when a backup folder is set). Continue?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
    KeepData := UKeep.Checked; RmPg := URmPg.Checked and OursRt('PostgreSQL'); RmPy := URmPy.Checked and OursRt('Python');
    RmJava := URmJava.Checked and OursRt('Java');
  finally
    F.Free;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var RC: Integer; Py, Args, Ps: String;
begin
  Py := 'C:\Program Files\Python312\python.exe';
  Ps := ExpandConstant('{%TEMP}\OperaAnalytics_uninstall_runtimes.ps1');
  if CurUninstallStep = usUninstall then begin
    { before the program files go: services, tasks, firewall, certificate, Metabase folder, data if chosen }
    if KeepData then Args := '--keep-data' else Args := '--remove-data';
    if FileExists(Py) then
      Exec(Py, '"' + ExpandConstant('{app}\scripts\uninstall.py') + '" ' + Args, ExpandConstant('{app}\scripts'),
           SW_SHOWNORMAL, ewWaitUntilTerminated, RC);
    CopyFile(ExpandConstant('{app}\scripts\uninstall_runtimes.ps1'), Ps, False);
  end;
  if (CurUninstallStep = usPostUninstall) and (RmPg or RmPy or RmJava) and FileExists(Ps) then begin
    Args := '-NoProfile -ExecutionPolicy Bypass -File "' + Ps + '"';
    if RmPg then Args := Args + ' -PostgreSQL';
    if RmPy then Args := Args + ' -Python';
    if RmJava then Args := Args + ' -Java';
    Exec('powershell.exe', Args, '', SW_SHOWNORMAL, ewWaitUntilTerminated, RC);
  end;
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  { quick hardware gate; the wizard's stage 0 repeats these checks in full }
  if not IsWin64 then begin
    MsgBox('Aedn Analytics needs 64-bit Windows 10/11 or Windows Server 2019 or later.', mbError, MB_OK);
    Result := False;
  end;
end;
