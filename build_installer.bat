@echo off
rem Builds the OpenBooks Windows installer: dist\OpenBooks-Setup-<version>.exe
rem Needs: the .venv (start_openbooks.bat makes it) and Inno Setup 6
rem   (winget install JRSoftware.InnoSetup)
rem Usage: build_installer.bat [version]     e.g. build_installer.bat 1.1.0
rem   (normally leave it out: release.ps1 sets app\version.py)
setlocal
cd /d %~dp0
set VERSION=%~1
rem With no version given, use the one in app\version.py
if "%VERSION%"=="" for /f "usebackq delims=" %%v in (`.venv\Scripts\python.exe -c "from app.version import __version__; print(__version__)"`) do set VERSION=%%v
if "%VERSION%"=="" set VERSION=0.0.0

if not exist .venv\Scripts\python.exe (
    py -m venv .venv || goto :fail
)
.venv\Scripts\python.exe -m pip install -q -r requirements.txt -r requirements-desktop.txt || goto :fail

if not exist installer\openbooks.ico (
    powershell -NoProfile -ExecutionPolicy Bypass -File installer\make_icon.ps1 || goto :fail
)

echo Building the app...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --log-level WARN --distpath dist --workpath build installer\openbooks.spec || goto :fail

set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (
    echo Inno Setup 6 was not found. Install it with: winget install JRSoftware.InnoSetup
    goto :fail
)
echo Building the installer...
"%ISCC%" /Q /DAppVersion=%VERSION% installer\openbooks.iss || goto :fail

echo.
echo Done: dist\OpenBooks-Setup-%VERSION%.exe
exit /b 0

:fail
echo.
echo Build failed.
exit /b 1
