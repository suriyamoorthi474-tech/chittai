; Build: open this file in Inno Setup and press Compile. Result: Output\ChittaiSetup.exe
; Run  pyinstaller chittai.spec  first, so dist\Chittai exists.
; Uninstalling does NOT delete customer data (it lives in AppData\Roaming\Chittai).
[Setup]
AppName=Chittai
AppVersion=1.0
DefaultDirName={autopf}\Chittai
DefaultGroupName=Chittai
OutputBaseFilename=ChittaiSetup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
DisableProgramGroupPage=yes

[Files]
Source: "dist\Chittai\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Chittai"; Filename: "{app}\Chittai.exe"
Name: "{autodesktop}\Chittai"; Filename: "{app}\Chittai.exe"

[Run]
Filename: "{app}\Chittai.exe"; Description: "Open Chittai now"; Flags: postinstall nowait skipifsilent
