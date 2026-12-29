"""Updates from GitHub Releases for the installed app.

How it works:
- At startup (in the background) and when asked, OpenBooks reads the latest
  published release of GITHUB_REPO. Drafts and pre-releases are ignored.
- A release must carry two files: OpenBooks-Setup-X.Y.Z.exe and
  OpenBooks-Setup-X.Y.Z.exe.sha256 (release.ps1 uploads both).
- When the user chooses Install, the installer is downloaded into the data
  folder, its SHA-256 is checked against the .sha256 file, OpenBooks closes,
  and the installer upgrades the program in place and reopens it.
- Company data lives in the data folder, which the installer never touches;
  the database itself is backed up before the new version upgrades it
  (see database.init_db).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from flask import current_app, flash, redirect, render_template, url_for

from .version import GITHUB_REPO, __version__, version_tuple

API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
INSTALLER_NAME = re.compile(r"^OpenBooks-Setup-(\d+\.\d+\.\d+)\.exe$")
USER_AGENT = f"OpenBooks/{__version__} (update check)"

_state = {"checked_at": None, "latest": None, "error": None, "no_releases": False}
_lock = threading.Lock()


def is_installed_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def _get(url: str, timeout: float = 10.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def parse_release(data: dict) -> dict | None:
    """The parts of a GitHub release we need, or None if it has no installer."""
    assets = {asset.get("name"): asset for asset in data.get("assets", [])}
    for name, asset in assets.items():
        match = INSTALLER_NAME.match(name or "")
        checksum = assets.get(f"{name}.sha256")
        if match and checksum:
            return {
                "version": match.group(1),
                "title": data.get("name") or data.get("tag_name") or match.group(1),
                "notes": (data.get("body") or "").strip(),
                "page_url": data.get("html_url"),
                "published": (data.get("published_at") or "")[:10],
                "installer_name": name,
                "installer_url": asset.get("browser_download_url", ""),
                "installer_size": asset.get("size") or 0,
                "checksum_url": checksum.get("browser_download_url", ""),
            }
    return None


def check_now() -> dict | None:
    """Ask GitHub for the latest release. Returns it if it is newer than this copy."""
    latest, error, no_releases = None, None, False
    try:
        latest = parse_release(json.loads(_get(API_URL)))
        no_releases = latest is None  # a release without an installer attached
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            no_releases = True  # GitHub answered: nothing published yet
        elif exc.code in (403, 429):
            error = "GitHub is limiting update checks right now. Try again in an hour."
        else:
            error = f"GitHub answered with an error ({exc.code}). Try again later."
    except (urllib.error.URLError, OSError):
        error = "Could not reach GitHub. Check the internet connection and try again."
    except Exception as exc:
        error = f"The update check failed: {exc}"
    with _lock:
        _state.update(checked_at=time.time(), latest=latest, error=error, no_releases=no_releases)
    return update_available()


def update_available() -> dict | None:
    latest = _state.get("latest")
    if latest and version_tuple(latest["version"]) > version_tuple(__version__):
        return latest
    return None


def start_background_check() -> None:
    if is_installed_app():
        threading.Thread(target=check_now, name="update-check", daemon=True).start()


def download_installer(release: dict, folder: Path) -> Path:
    """Download the installer and verify it against its published SHA-256."""
    for url in (release["installer_url"], release["checksum_url"]):
        if not url.startswith(DOWNLOAD_PREFIX):
            raise RuntimeError(f"Refusing to download from an unexpected address: {url}")
    expected = _get(release["checksum_url"]).decode("ascii", "replace").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("The release's checksum file is not valid.")

    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release["installer_name"]
    partial = target.with_suffix(".part")
    digest = hashlib.sha256()
    request = urllib.request.Request(release["installer_url"], headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as out:
        while chunk := response.read(1024 * 256):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != expected:
        partial.unlink(missing_ok=True)
        raise RuntimeError("The downloaded installer did not match its checksum, so it was deleted. Try again later.")
    partial.replace(target)
    return target


def hand_over_to_installer(installer: Path) -> None:
    """Start a helper that waits for OpenBooks to close, then runs the
    installer silently (/UPDATE=1 makes it reopen OpenBooks afterwards)."""
    pid = os.getpid()
    path = str(installer).replace("'", "''")
    script = (
        f"Wait-Process -Id {pid} -Timeout 120 -ErrorAction SilentlyContinue; "
        f"Start-Process -FilePath '{path}' -ArgumentList '/SILENT','/SUPPRESSMSGBOXES','/NORESTART','/UPDATE=1'"
    )
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


def _close_soon(delay: float = 1.5) -> None:
    def close():
        time.sleep(delay)
        try:
            import webview

            for window in list(webview.windows):
                window.destroy()
        except Exception:
            pass
        time.sleep(4)
        os._exit(0)  # in case the window did not close

    threading.Thread(target=close, name="close-for-update", daemon=True).start()


def register_update_routes(app) -> None:
    @app.context_processor
    def inject_update():
        return {"update_available": update_available(), "app_version": __version__}

    @app.get("/updates")
    def updates():
        return render_template(
            "updates.html",
            installed=is_installed_app(),
            current=__version__,
            available=update_available(),
            latest=_state.get("latest"),
            error=_state.get("error"),
            no_releases=_state.get("no_releases"),
            checked_at=_state.get("checked_at"),
            repo=GITHUB_REPO,
        )

    @app.post("/updates/check")
    def check_updates():
        found = check_now()
        if found:
            flash(f"OpenBooks {found['version']} is available.")
        elif _state.get("error"):
            flash(_state["error"])
        elif _state.get("no_releases"):
            flash(f"No updates have been published yet. You have the newest version ({__version__}).")
        else:
            flash(f"You have the latest version ({__version__}).")
        return redirect(url_for("updates"))

    @app.post("/updates/install")
    def install_update():
        release = update_available()
        if not is_installed_app():
            flash("Updates install only in the installed app. When running from source, use git pull.")
            return redirect(url_for("updates"))
        if release is None:
            flash("There is no newer version to install.")
            return redirect(url_for("updates"))
        try:
            installer = download_installer(release, Path(current_app.config["DATA_DIR"]) / "updates")
            hand_over_to_installer(installer)
        except Exception as exc:
            flash(f"The update could not be installed: {exc}")
            return redirect(url_for("updates"))
        _close_soon()
        return render_template("updating.html", release=release)
