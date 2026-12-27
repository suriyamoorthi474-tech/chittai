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
; admin is needed to add the firewall rule for phone access
PrivilegesRequired=admin
DisableProgramGroupPage=yes
SetupIconFile=app.ico
UninstallDisplayIcon={app}\Chittai.exe

[Files]
Source: "dist\Chittai\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Chittai"; Filename: "{app}\Chittai.exe"
Name: "{autodesktop}\Chittai"; Filename: "{app}\Chittai.exe"

[Run]
; remove older rules for this exe (a "block" rule would win over "allow"), then allow port 5000 from the same
; network only. Any profile, because many home and shop WiFi networks are marked "Public" by Windows.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=all program=""{app}\Chittai.exe"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Chittai"" dir=in action=allow program=""{app}\Chittai.exe"" protocol=TCP localport=5000 remoteip=localsubnet profile=any"; Flags: runhidden
Filename: "{app}\Chittai.exe"; Description: "Open Chittai now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Chittai"" program=""{app}\Chittai.exe"""; Flags: runhidden; RunOnceId: "ChittaiFirewall"
