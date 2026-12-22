#define MyAppName "DocuSheet"
#ifndef MyAppVersion
  #define MyAppVersion "0.6.0"
#endif
#define MyAppPublisher "Navin"
#define MyAppURL "https://github.com/PiyushKoli04/Industrial-Data-Processing-Pipeline"
#define MyAppId "{{8E3F0C1A-5D2B-4A7E-9C1F-2B6D4E8A1F30}"
#ifndef PayloadDir
  #define PayloadDir "..\build\installer\payload"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
#ifndef IconFile
  #define IconFile "assets\DocuSheet.ico"
#endif

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} Setup
VersionInfoCompany={#MyAppPublisher}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\DocuSheet
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
OutputDir={#OutputDir}
OutputBaseFilename=DocuSheet-Setup-{#MyAppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\assets\DocuSheet.ico
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\config.env.example"; DestDir: "{localappdata}\DocuSheet"; DestName: "config.env.example"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\DocuSheet.ico"; Comment: "Open DocuSheet (offline)"
Name: "{group}\Stop {#MyAppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\stop.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\DocuSheet.ico"; Comment: "Stop the local DocuSheet server"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\DocuSheet.ico"; Comment: "Open DocuSheet (offline)"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\stop.py"""; Flags: runhidden; RunOnceId: "StopDocuSheet"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  StopScript: String;
  Pythonw: String;
begin
  Result := '';
  Pythonw := ExpandConstant('{app}\runtime\pythonw.exe');
  StopScript := ExpandConstant('{app}\stop.py');
  if FileExists(Pythonw) and FileExists(StopScript) then
  begin
    Exec(Pythonw, '"' + StopScript + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;
