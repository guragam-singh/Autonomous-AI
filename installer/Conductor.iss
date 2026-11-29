; Conductor Windows Per-User Installer (Inno Setup 6)

#define MyAppName "Conductor"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "Conductor Project"
#define MyAppExeName "launcher\Conductor.cmd"

[Setup]
AppId={{8D6B4F3A-5A9F-4C2B-9E2E-8C2F4C1B9D10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=ConductorSetup
SetupIconFile=conductor.ico
UninstallDisplayIcon={app}\conductor.ico
Compression=lzma
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "conductor.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "bootstrap.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "launcher\Conductor.cmd"; DestDir: "{app}\launcher"; Flags: ignoreversion
Source: "launcher\Repair.cmd"; DestDir: "{app}\launcher"; Flags: ignoreversion
Source: "payload\*"; DestDir: "{app}\payload"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\launcher\Conductor.cmd"; IconFilename: "{app}\conductor.ico"
Name: "{group}\Repair {#MyAppName}"; Filename: "{app}\launcher\Repair.cmd"; IconFilename: "{app}\conductor.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\launcher\Conductor.cmd"; IconFilename: "{app}\conductor.ico"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\bootstrap.ps1"" -InstallDir ""{app}"""; StatusMsg: "Preparing Conductor Python environment..."; Flags: runhidden waituntilterminated
Filename: "{app}\launcher\Conductor.cmd"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\payload"
