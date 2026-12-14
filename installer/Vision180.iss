; Vision180 Installer (Inno Setup) - optional, fuer eine echte Setup.exe.
; Vorher: powershell -File installer\build_installer.ps1
; Dann:   iscc installer\Vision180.iss   (erzeugt dist\Vision180-Setup.exe)

#define MyAppName "Vision180"
#define MyAppVersion "1.0.0"
#define MyAppExeName "Vision180"

[Setup]
AppId={{A7C9E2B4-5D6F-4A8B-9C1D-2E3F4A5B6C7D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\Vision180
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Vision180-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Files]
Source: "..\dist\Vision180\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "launcher.py"; WorkingDir: "{app}"; IconFilename: "{app}\python\python.exe"
Name: "{group}\{#MyAppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "launcher.py"; WorkingDir: "{app}"; IconFilename: "{app}\python\python.exe"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "launcher.py"; Description: "Vision180 starten"; Flags: nowait postinstall skipifsilent
