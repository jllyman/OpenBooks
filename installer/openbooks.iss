; Inno Setup script for OpenBooks. Built by build_installer.bat, which passes
; /DAppVersion=... ; output: dist\OpenBooks-Setup-<version>.exe
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6F1B7C1E-3E52-4B8A-9C7D-0B5E2A7D4F31}
AppName=OpenBooks
AppVersion={#AppVersion}
AppVerName=OpenBooks {#AppVersion}
AppPublisher=DJR
DefaultDirName={autopf}\OpenBooks
DefaultGroupName=OpenBooks
DisableProgramGroupPage=yes
; Installs for the current user without an admin prompt; the first page lets
; you choose "all users" instead.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=OpenBooks-Setup-{#AppVersion}
SetupIconFile=openbooks.ico
UninstallDisplayIcon={app}\OpenBooks.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Ask to close OpenBooks if it is open during an upgrade or uninstall.
AppMutex=Local\OpenBooksDesktopApp
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\OpenBooks\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
; The app's data folder. Never removed on uninstall: it holds the company file.
Name: "{localappdata}\OpenBooks"; Flags: uninsneveruninstall

[Icons]
Name: "{group}\OpenBooks"; Filename: "{app}\OpenBooks.exe"
Name: "{group}\OpenBooks Password Reset"; Filename: "{app}\OpenBooks Password Reset.exe"
Name: "{group}\OpenBooks Data Folder"; Filename: "{win}\explorer.exe"; Parameters: """{localappdata}\OpenBooks"""
Name: "{autodesktop}\OpenBooks"; Filename: "{app}\OpenBooks.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenBooks.exe"; Description: "{cm:LaunchProgram,OpenBooks}"; Flags: nowait postinstall skipifsilent
; In-app updates run Setup silently with /UPDATE=1: reopen OpenBooks afterwards.
Filename: "{app}\OpenBooks.exe"; Flags: nowait runasoriginaluser; Check: IsInAppUpdate

[Code]
function IsInAppUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

[Messages]
FinishedLabel=OpenBooks is installed.%n%nYour company data is kept in your user folder (AppData\Local\OpenBooks), so it stays put when you update or uninstall OpenBooks.
