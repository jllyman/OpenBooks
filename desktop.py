"""OpenBooks desktop launcher.

Starts the OpenBooks server on this computer only and shows it in its own
window. This is the entry point of the installed app (OpenBooks.exe); it also
works from source: .venv\\Scripts\\python.exe desktop.py

Environment variables:
  OPENBOOKS_HOST      address to listen on (default 127.0.0.1, this PC only)
  OPENBOOKS_PORT      port (default: a free port picked at start)
  OPENBOOKS_DATA_DIR  where the database and uploads live
"""

import ctypes
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

APP_NAME = "OpenBooks"
MB_OK, MB_YESNO, MB_ICONINFO, MB_ICONWARN, MB_ICONERROR, IDYES = 0x0, 0x4, 0x40, 0x30, 0x10, 6


def message_box(text: str, flags: int = MB_OK | MB_ICONINFO) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, flags)


def already_running() -> bool:
    """Hold a named mutex so only one copy runs (two would share one database)."""
    global _instance_mutex
    _instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\OpenBooksDesktopApp")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return sock.getsockname()[1]


def offer_import(data_dir: Path) -> None:
    """On first start, offer to bring in data from an existing OpenBooks folder."""
    if (data_dir / "openbooks.db").exists():
        return
    answer = message_box(
        "Welcome to OpenBooks.\n\n"
        "Do you already have OpenBooks data from the older version (a folder that "
        "contains openbooks.db)?\n\n"
        "Yes: pick that folder and copy your data in.\n"
        "No: start with a new, empty company file.",
        MB_YESNO | MB_ICONINFO,
    )
    if answer != IDYES:
        return

    from tkinter import Tk, filedialog

    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(title="Choose your existing OpenBooks folder (it contains openbooks.db)")
    root.destroy()
    if not folder:
        return

    source = Path(folder)
    if not (source / "openbooks.db").exists():
        message_box(f"No openbooks.db was found in:\n{source}\n\nOpenBooks will start with a new company file.", MB_OK | MB_ICONWARN)
        return

    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "openbooks.db", data_dir / "openbooks.db")
    if (source / ".openbooks_secret").exists():
        shutil.copy2(source / ".openbooks_secret", data_dir / ".openbooks_secret")
    # Uploads lived in app\static\uploads in the source version.
    for uploads in (source / "app" / "static" / "uploads", source / "uploads"):
        if uploads.is_dir():
            shutil.copytree(uploads, data_dir / "uploads", dirs_exist_ok=True)
            break
    message_box(
        f"Your data was copied into OpenBooks.\n\nThe original folder was not changed:\n{source}",
        MB_OK | MB_ICONINFO,
    )


def wait_until_up(url: str, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except urllib.error.HTTPError:
            return True  # the server answered, even if with a redirect or error page
        except OSError:
            time.sleep(0.2)
    return False


def main() -> int:
    from app import get_data_dir, is_installed_app

    data_dir = get_data_dir(Path(__file__).resolve().parent / "app")
    data_dir.mkdir(parents=True, exist_ok=True)

    if is_installed_app():
        # A windowed exe has no console: keep a log for troubleshooting.
        log = open(data_dir / "openbooks.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"\n--- OpenBooks started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")

    if already_running():
        message_box("OpenBooks is already open. Look for its window on the taskbar.")
        return 0

    if is_installed_app():
        offer_import(data_dir)

    from waitress import serve
    from app import create_app

    host = os.environ.get("OPENBOOKS_HOST", "127.0.0.1")
    port = int(os.environ.get("OPENBOOKS_PORT") or free_port(host))
    flask_app = create_app()

    server = threading.Thread(
        target=serve, args=(flask_app,), kwargs={"host": host, "port": port, "threads": 8}, daemon=True
    )
    server.start()

    url = f"http://127.0.0.1:{port}/"
    if not wait_until_up(url):
        message_box(f"OpenBooks could not start its server.\n\nDetails are in:\n{data_dir / 'openbooks.log'}", MB_OK | MB_ICONERROR)
        return 1

    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(APP_NAME, url, width=1360, height=880, min_size=(900, 600))
    # storage_path keeps the sign-in cookie and window settings between runs.
    webview.start(private_mode=False, storage_path=str(data_dir / "webview"))
    return 0  # window closed: the server thread is a daemon and stops with us


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # show startup failures instead of exiting silently
        import traceback

        traceback.print_exc()
        message_box(f"OpenBooks hit an error and has to close:\n\n{exc}", MB_OK | MB_ICONERROR)
        sys.exit(1)
