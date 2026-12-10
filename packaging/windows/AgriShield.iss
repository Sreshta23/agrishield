; AgriShield AI desktop installer (Inno Setup 6). Built by build.ps1, which passes:
;   /DAppVersion=<x.y.z>  /DStage=<staging folder>  /DOutDir=<output folder>
; Per-user install (no administrator rights), desktop + Start menu shortcut, uninstaller.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Stage
  #define Stage "C:\agrishield-build\staging"
#endif
#ifndef OutDir
  #define OutDir "C:\agrishield-build\dist"
#endif

[Setup]
AppId={{DEB567F5-CB7D-40BC-9640-2E7A4E60E201}
AppName=AgriShield AI
AppVersion={#AppVersion}
AppPublisher=AgriShield AI
AppComments=Satellite crop-damage evidence for insurance claims (runs at http://localhost:5173, needs internet)
DefaultDirName={localappdata}\Programs\AgriShield AI
DefaultGroupName=AgriShield AI
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutDir}
OutputBaseFilename=AgriShield-Setup-{#AppVersion}
SetupIconFile=AgriShield.ico
UninstallDisplayIcon={app}\AgriShield.ico
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
LZMAUseSeparateProcess=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Upgrades: remove the previous version's runtime, website, models and settings first, so no stale package survives.
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\models"
Type: filesandordirs; Name: "{app}\config"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "AgriShield.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\AgriShield AI"; Filename: "{app}\runtime\python.exe"; Parameters: "-I -m agrishield_desktop"; WorkingDir: "{app}"; IconFilename: "{app}\AgriShield.ico"; Comment: "Start AgriShield AI (opens in your browser)"
Name: "{autodesktop}\AgriShield AI"; Filename: "{app}\runtime\python.exe"; Parameters: "-I -m agrishield_desktop"; WorkingDir: "{app}"; IconFilename: "{app}\AgriShield.ico"; Comment: "Start AgriShield AI (opens in your browser)"; Tasks: desktopicon
Name: "{group}\Uninstall AgriShield AI"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\runtime\python.exe"; Parameters: "-I -m agrishield_desktop"; WorkingDir: "{app}"; Description: "Start AgriShield AI now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\models"
Type: filesandordirs; Name: "{app}\config"
