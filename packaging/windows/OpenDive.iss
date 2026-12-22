; Inno Setup script: builds dist\OpenDive-<version>-Windows-Setup.exe from dist\OpenDive\
; Compile with:  iscc /DAppVersion=0.2.0 packaging\windows\OpenDive.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{7E3C1B9A-4F2D-4C61-9B7E-0D5A2C8E1F43}
AppName=OpenDive
AppVersion={#AppVersion}
AppVerName=OpenDive {#AppVersion}
AppPublisher=OpenDive
DefaultDirName={autopf}\OpenDive
DefaultGroupName=OpenDive
DisableProgramGroupPage=yes
; installs for the current user without admin rights; the user can choose all users instead
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist
OutputBaseFilename=OpenDive-{#AppVersion}-Windows-Setup
SetupIconFile=..\assets\OpenDive.ico
UninstallDisplayIcon={app}\OpenDive.exe
UninstallDisplayName=OpenDive
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=force
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "dutch"; MessagesFile: "compiler:Languages\Dutch.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Start OpenDive when I sign in to Windows"; GroupDescription: "Startup:"

[Files]
Source: "..\..\dist\OpenDive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\OpenDive"; Filename: "{app}\OpenDive.exe"
Name: "{group}\Uninstall OpenDive"; Filename: "{uninstallexe}"
Name: "{autodesktop}\OpenDive"; Filename: "{app}\OpenDive.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "OpenDive"; \
  ValueData: """{app}\OpenDive.exe"""; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\OpenDive.exe"; Description: "{cm:LaunchProgram,OpenDive}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM OpenDive.exe /F"; Flags: runhidden; RunOnceId: "KillOpenDive"

[UninstallDelete]
; settings, memory and logs live in %APPDATA%\OpenDive and are kept unless the user removes them
Type: filesandordirs; Name: "{app}"
