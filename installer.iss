#define AppName "Iodine Tunnel"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{3B7A9147-A18D-48C4-9EED-997275DC6068}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\Iodine Tunnel
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\Iodine Tunnel.exe
OutputDir=installer-output
OutputBaseFilename=IodineTunnel-Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern

[Files]
Source: "dist\Iodine Tunnel\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Iodine Tunnel"; Filename: "{app}\Iodine Tunnel.exe"

[Run]
Filename: "{app}\Iodine Tunnel.exe"; Description: "Launch Iodine Tunnel"; Flags: nowait postinstall skipifsilent runasoriginaluser
