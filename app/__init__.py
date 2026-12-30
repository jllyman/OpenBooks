import os
import sys
from pathlib import Path
from secrets import token_hex

from flask import Flask, send_from_directory

from .database import init_db
from .version import __version__
from .routes import register_routes


def is_installed_app() -> bool:
    """True when running from the packaged (PyInstaller) build."""
    return bool(getattr(sys, "frozen", False))


def get_data_dir(app_root: Path) -> Path:
    """Folder that holds the database, secret key and uploads.

    - OPENBOOKS_DATA_DIR overrides everything.
    - The installed app keeps data in %LOCALAPPDATA%\\OpenBooks, because the
      install folder under Program Files is read-only.
    - Running from source keeps data next to the code, as before.
    """
    override = os.environ.get("OPENBOOKS_DATA_DIR")
    if override:
        return Path(override)
    if is_installed_app():
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "OpenBooks"
    return app_root.parent


def get_uploads_dir(app_root: Path, data_dir: Path) -> Path:
    if is_installed_app() or os.environ.get("OPENBOOKS_DATA_DIR"):
        return data_dir / "uploads"
    return app_root / "static" / "uploads"


def get_secret_key(data_dir: Path) -> str:
    secret_path = data_dir / ".openbooks_secret"
    if not secret_path.exists():
        secret_path.write_text(token_hex(32), encoding="utf-8")
    return secret_path.read_text(encoding="utf-8").strip()


def create_app() -> Flask:
    app = Flask(__name__)
    app_root = Path(app.root_path)
    data_dir = get_data_dir(app_root)
    data_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir = get_uploads_dir(app_root, data_dir)
    uploads_dir.mkdir(parents=True, exist_ok=True)

    app.config["DATA_DIR"] = data_dir
    app.config["UPLOADS_DIR"] = uploads_dir
    app.config["SECRET_KEY"] = get_secret_key(data_dir)
    from .accounts import active_database, backup_folder_for

    app.config["DATABASE_PATH"] = active_database(data_dir)  # the company file last opened
    app.config["BACKUP_DIR"] = backup_folder_for(data_dir, app.config["DATABASE_PATH"])
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.jinja_env.globals["installed_app"] = is_installed_app()
    app.jinja_env.globals["app_version"] = __version__
    app.config["APP_VERSION"] = __version__

    # Uploaded files are referenced as "uploads/..." under the static URL.
    # Serve them from the uploads folder, which may live outside the app.
    # The "static_" endpoint name keeps them reachable without sign-in, as before.
    @app.route("/static/uploads/<path:filename>", endpoint="static_uploads")
    def uploaded_file(filename: str):
        return send_from_directory(app.config["UPLOADS_DIR"], filename)

    try:
        from .records import auto_backup

        auto_backup(data_dir, app.config["DATABASE_PATH"], folder=app.config["BACKUP_DIR"])
    except Exception as exc:  # never block startup over a backup
        app.logger.warning("Automatic backup failed: %s", exc)
    init_db(app.config["DATABASE_PATH"], app_version=__version__, backup_dir=app.config["BACKUP_DIR"])
    register_routes(app)

    from .updater import start_background_check

    start_background_check()  # installed app only; never blocks startup

    from .web_intake import start_background_fetch

    start_background_fetch(app)  # installed app only: collects website quote requests

    from .web_intake import refresh_site_folder

    refresh_site_folder(app)  # after an update, the website folder gets the new add-on

    from .phone_sync import start_background_sync

    start_background_sync(app)  # installed app only, and only when the phone app is on
    return app
