; Inno Setup: the Windows installer. Build with  ISCC /DVersion=x.y.z packaging\trunkline.iss
#ifndef Version
  #error Pass /DVersion=x.y.z
#endif
[Setup]
AppId={{6E1C2B0E-7C0B-4E63-9B7B-3C6C1C5A7F11}
AppName=Trunkline
AppVersion={#Version}
AppVerName=Trunkline {#Version}
AppPublisher=Steve Spence (KK4HFJ)
AppPublisherURL=https://github.com/KK4HFJ/trunkline
AppSupportURL=https://github.com/KK4HFJ/trunkline/issues
VersionInfoVersion={#Version}
DefaultDirName={autopf}\Trunkline
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=Trunkline-{#Version}-Windows-Setup
SetupIconFile=..\trunkline\assets\icon.ico
UninstallDisplayIcon={app}\trunkline.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Claude desktop keeps trunkline-mcp.exe running. Setup offers to close it.
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Trunkline\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Trunkline"; Filename: "{app}\trunkline.exe"; AppUserModelID: "KK4HFJ.Trunkline"; Comment: "SSH terminals and file transfer"
Name: "{autodesktop}\Trunkline"; Filename: "{app}\trunkline.exe"; AppUserModelID: "KK4HFJ.Trunkline"; Tasks: desktopicon

[Run]
Filename: "{app}\trunkline.exe"; Description: "{cm:LaunchProgram,Trunkline}"; Flags: nowait postinstall skipifsilent
