# PyInstaller build for the OpenBooks desktop app. Run by build_installer.bat.
# Produces dist\OpenBooks\ with OpenBooks.exe (the app window) and
# OpenBooks Password Reset.exe (console tool), sharing one set of libraries.
from pathlib import Path

ROOT = Path(SPECPATH).parent
ICON = str(ROOT / "installer" / "openbooks.ico")

# Templates and static files, but never the uploads folder (that is user data).
datas = [(str(ROOT / "app" / "templates"), "app/templates"),
         (str(ROOT / "app" / "web_addon"), "app/web_addon")]  # the website add-on OpenBooks hands out
static = ROOT / "app" / "static"
for item in static.iterdir():
    if item.name == "uploads":
        continue
    target = "app/static" if item.is_file() else f"app/static/{item.name}"
    datas.append((str(item), target))

app_a = Analysis(
    [str(ROOT / "desktop.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=["webview.platforms.edgechromium", "webview.platforms.winforms"],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi"],
)
reset_a = Analysis(
    [str(ROOT / "reset_password.py")],
    pathex=[str(ROOT)],
)

app_exe = EXE(
    PYZ(app_a.pure),
    app_a.scripts,
    exclude_binaries=True,
    name="OpenBooks",
    icon=ICON,
    console=False,
)
reset_exe = EXE(
    PYZ(reset_a.pure),
    reset_a.scripts,
    exclude_binaries=True,
    name="OpenBooks Password Reset",
    icon=ICON,
    console=True,
)

COLLECT(
    app_exe, app_a.binaries, app_a.datas,
    reset_exe, reset_a.binaries, reset_a.datas,
    name="OpenBooks",
)
