; Inno Setup script for AI Notify Hook. Built by build.py, which passes /DAppVersion=x.y.z.
; Per-user install (no admin): %LOCALAPPDATA%\Programs\AINotifyHook. No spaces in the path, so
; the hook commands written into the agents' configs need no quoting in any shell.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{4C248478-B594-43B7-BD60-9246B4CCBBC4}
AppName=AI Notify Hook
AppVersion={#AppVersion}
AppPublisher=BuCiuPie
DefaultDirName={localappdata}\Programs\AINotifyHook
UsePreviousAppDir=no
DefaultGroupName=AI Notify Hook
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=AINotifyHook-Setup-{#AppVersion}
SetupIconFile=build\icon.ico
UninstallDisplayIcon={app}\AINotifyHook.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "dist\AINotifyHook\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\AI Notify Hook"; Filename: "{app}\AINotifyHook.exe"

[Run]
; Point the agents' hooks at the installed exe, then start it.
Filename: "{app}\AINotifyHook.exe"; Parameters: "--install"; StatusMsg: "Adding the agent hooks (Claude Code, Codex, Antigravity)..."; Flags: runhidden waituntilterminated
Filename: "{app}\AINotifyHook.exe"; Description: "Start AI Notify Hook now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im AINotifyHook.exe"; Flags: runhidden; RunOnceId: "StopApp"
Filename: "{app}\AINotifyHook.exe"; Parameters: "--uninstall"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveHooks"

[Code]
// A running copy would lock the exe during an upgrade.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /im AINotifyHook.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
