; PageFlow web installer (Inno Setup 7).
;
; The setup exe is small: during install it downloads the app from this repo's
; GitHub release and, if chosen, the offline Whisper model from Hugging Face.
; Every download is checked against a SHA-256 hash.
;
; Build:  & .\packaging\build_installer.ps1
; It zips dist\PageFlow, fills in the zip's hash below and compiles this script.

#define AppName "PageFlow"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppZipHash
  #define AppZipHash "0000000000000000000000000000000000000000000000000000000000000000"
#endif
#ifndef AppZipSize
  #define AppZipSize "150000000"
#endif
#define AppZipName "PageFlow-" + AppVersion + "-win64.zip"
#ifndef AppZipUrl
  #define AppZipUrl "https://github.com/wiseman-77/pageflow/releases/download/v" + AppVersion + "/" + AppZipName
#endif

; faster-whisper-small, pinned to one Hugging Face commit so the hashes stay valid.
#ifndef ModelBase
  #define ModelBase "https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/"
#endif

[Setup]
AppId={{AF0BA477-3B25-4BD3-87AC-F51D69CD9BE5}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=wiseman-77
AppPublisherURL=https://github.com/wiseman-77/pageflow
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern dynamic
SetupIconFile=..\src\pageflow\assets\pageflow.ico
UninstallDisplayIcon={app}\PageFlow.exe
UninstallDisplayName={#AppName}
OutputDir=..\release
OutputBaseFilename=PageFlow-Setup
ArchiveExtraction=full
Compression=lzma2
SolidCompression=yes

[Components]
Name: "app"; Description: "PageFlow"; Types: full compact custom; Flags: fixed
Name: "offline"; Description: "Offline voice model (Whisper Small, about 485 MB download). Lets PageFlow work without internet or when the Gemini limit is reached."; Types: full

[Types]
Name: "full"; Description: "Full install (recommended)"
Name: "compact"; Description: "App only (online dictation)"
Name: "custom"; Description: "Custom"; Flags: iscustom

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#AppZipUrl}"; DestName: "{#AppZipName}"; DestDir: "{app}"; \
  Hash: "{#AppZipHash}"; ExternalSize: {#AppZipSize}; Components: app; \
  Flags: external download extractarchive recursesubdirs createallsubdirs ignoreversion
Source: "{#ModelBase}config.json"; DestName: "config.json"; DestDir: "{app}\models\whisper-small"; Check: ModelFileMissing('config.json'); \
  Hash: "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"; ExternalSize: 2370; Components: offline; \
  Flags: external download ignoreversion
Source: "{#ModelBase}tokenizer.json"; DestName: "tokenizer.json"; DestDir: "{app}\models\whisper-small"; Check: ModelFileMissing('tokenizer.json'); \
  Hash: "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"; ExternalSize: 2203239; Components: offline; \
  Flags: external download ignoreversion
Source: "{#ModelBase}vocabulary.txt"; DestName: "vocabulary.txt"; DestDir: "{app}\models\whisper-small"; Check: ModelFileMissing('vocabulary.txt'); \
  Hash: "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"; ExternalSize: 459861; Components: offline; \
  Flags: external download ignoreversion
Source: "{#ModelBase}model.bin"; DestName: "model.bin"; DestDir: "{app}\models\whisper-small"; Check: ModelFileMissing('model.bin'); \
  Hash: "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"; ExternalSize: 483546902; Components: offline; \
  Flags: external download ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\PageFlow.exe"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\PageFlow.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PageFlow.exe"; Description: "Launch PageFlow"; Flags: nowait postinstall skipifsilent
; Silent update started by the app itself (/relaunch=1): reopen it in the tray.
Filename: "{app}\PageFlow.exe"; Parameters: "--background --updated"; Flags: nowait; Check: IsRelaunch

[UninstallDelete]
Type: filesandordirs; Name: "{app}\models"

[Code]
// Updates reinstall over the old copy: keep an offline model that is already there.
function ModelFileMissing(Name: String): Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\models\whisper-small\') + Name);
end;

function IsRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:relaunch|0}') = '1';
end;

// Close the copy running from this install folder: its files are locked while
// it runs. Copies elsewhere (a developer build, say) are left alone.
procedure StopInstalledCopy;
var
  Code: Integer;
begin
  Exec('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command "Get-Process PageFlow -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.Path -like ''' + ExpandConstant('{app}') + '\*'' } | Stop-Process -Force; ' +
    'Start-Sleep -Milliseconds 700"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopInstalledCopy;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunValue: String;
begin
  if CurUninstallStep = usUninstall then
    StopInstalledCopy;
  // Remove the "Start with Windows" entry, but only if it points at this install.
  if (CurUninstallStep = usPostUninstall) and
     RegQueryStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'PageFlow', RunValue) and
     (Pos(Lowercase(ExpandConstant('{app}')), Lowercase(RunValue)) > 0) then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'PageFlow');
end;
