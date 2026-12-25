; PicLock setup file (Inno Setup 6). Per user, no administrator rights, so the in-app updater can
; replace PicLock.exe. Build with:
;   ISCC /DWin=11 /DAppVersion=1.7.2 /DSource=<full path of PicLock.exe> /DOutput=<folder> installer\PicLock.iss
; and again with /DWin=10. Windows 11 25H2+ makes its own MIDI ports; Windows 10 (and older
; Windows 11) uses loopMIDI, which starts its ports itself.
; Add /DTEST for a trial build that installs beside a real PicLock without touching its shortcuts.
#ifdef TEST
  #define AppName "PicLock installer test"
  #define AppId "PicLock-installer-test"
#else
  #define AppName "PicLock"
  #define AppId "{{8F3B6C1E-52A7-4E1B-9C64-2D9A7B1E5F30}"
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#if Win == "11"
MinVersion=10.0.26200
#else
MinVersion=10.0
#endif
OutputDir={#Output}
OutputBaseFilename=PicLock-Setup-{#AppVersion}-Windows{#Win}
InfoBeforeFile=before-win{#Win}.txt
SetupIconFile=..\PicLock.ico
UninstallDisplayIcon={app}\PicLock.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: desktopicon; Description: "Put a PicLock icon on the Desktop"
#if Win == "11"
Name: startup; Description: "At Windows start-up, set up PicLock's connection to Pro Tools (nothing shows on screen)"
#endif

[Files]
Source: "{#Source}"; DestDir: "{app}"; DestName: "PicLock.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; DestName: "README.txt"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; DestName: "THIRD_PARTY_NOTICES.txt"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\PicLock.exe"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\PicLock.exe"; Tasks: desktopicon
#if Win == "11"
Name: "{userstartup}\{#AppName}"; Filename: "{app}\PicLock.exe"; Parameters: "--ports-only"; Tasks: startup
#endif

[InstallDelete]
; unticking the box on a later install removes the start-up entry
Type: files; Name: "{userstartup}\{#AppName}.lnk"

[UninstallDelete]
; left behind by the in-app updater
Type: files; Name: "{app}\PicLock.exe.old"

[Run]
#if Win == "11"
; make the MIDI ports right away, so Pro Tools can be opened next
Filename: "{app}\PicLock.exe"; Parameters: "--ports-only"; Tasks: startup; Flags: nowait
#endif
Filename: "{app}\PicLock.exe"; Description: "Open PicLock"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall)
     and not RegKeyExists(HKLM64, 'SOFTWARE\VideoLAN\VLC') then
    SuppressibleMsgBox('VLC (64-bit) is not installed. PicLock needs it to play videos that are not DNxHD.'
      + #13#10 + 'Get it free from videolan.org.', mbInformation, MB_OK, IDOK);
end;
