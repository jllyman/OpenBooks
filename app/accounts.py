"""Sign-in extras: users, recovery codes, password resets and company files.

Resetting a forgotten password takes one of two proofs:
  - the user's one-time recovery code (shown once, written down), or
  - a 6-digit code emailed to the address on their account (needs email set
    up). Codes last 15 minutes, allow 5 tries, and at most 3 are sent an hour.
Either way the old password is never needed and nobody else's account can be
taken over from the login page.

Company files: the data folder can hold several company files. The login page
lists them, makes new ones, and copies in a file from elsewhere (the original
is left untouched). Switching signs everyone out of the old file.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .records import optional_int
from .database import (
    AppUser,
    CompanySettings,
    DataNewerThanAppError,
    PasswordResetCode,
    UpgradeFailedError,
    get_company_settings,
    get_session,
    init_db,
    read_data_version,
)

MIN_PASSWORD = 10
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I
CODE_MINUTES = 15
CODE_TRIES = 5
CODES_PER_HOUR = 3
DEFAULT_FILE = "openbooks.db"
REGISTRY = "company_files.json"


# ---------------------------------------------------------------- recovery codes

def new_recovery_code() -> str:
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def normalize_code(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def set_recovery_code(user: AppUser) -> str:
    """Give the user a fresh recovery code and return it (shown once)."""
    code = new_recovery_code()
    user.recovery_hash = generate_password_hash(normalize_code(code))
    user.recovery_created_at = datetime.now()
    return code


def check_recovery_code(user: AppUser, code: str) -> bool:
    return bool(user.recovery_hash) and check_password_hash(user.recovery_hash, normalize_code(code))


def password_problem(password: str, confirm: str) -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"The password must be at least {MIN_PASSWORD} characters."
    if password != confirm:
        return "The two passwords don't match."
    return None


def mask_email(address: str | None) -> str:
    if not address or "@" not in address:
        return ""
    name, domain = address.split("@", 1)
    return (name[0] + "***" if name else "***") + "@" + domain


# ---------------------------------------------------------------- company files

def registry_path(data_dir: Path) -> Path:
    return data_dir / REGISTRY


def read_registry(data_dir: Path) -> dict:
    try:
        data = json.loads(registry_path(data_dir).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"active": DEFAULT_FILE}


def write_registry(data_dir: Path, data: dict) -> None:
    registry_path(data_dir).write_text(json.dumps(data, indent=2), encoding="utf-8")


def resolve(data_dir: Path, rel: str) -> Path | None:
    """A registry entry as a path, only if it stays inside the data folder."""
    path = (data_dir / rel).resolve()
    base = data_dir.resolve()
    if path != base and base in path.parents and path.suffix == ".db":
        return path
    return None


def active_database(data_dir: Path) -> Path:
    rel = read_registry(data_dir).get("active") or DEFAULT_FILE
    path = resolve(data_dir, rel)
    if path is None or not path.exists():
        return data_dir / DEFAULT_FILE
    return path


def backup_folder_for(data_dir: Path, database_path: Path) -> Path:
    """The main file keeps backups/ as before; other files get backups/<name>/."""
    if database_path.resolve() == (data_dir / DEFAULT_FILE).resolve():
        return data_dir / "backups"
    return data_dir / "backups" / database_path.stem


def company_name_in(path: Path) -> str | None:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = connection.execute("SELECT company_name FROM company_settings ORDER BY id LIMIT 1").fetchone()
            return row[0] if row and row[0] else None
        finally:
            connection.close()
    except sqlite3.Error:
        return None


def list_company_files(data_dir: Path, active: Path) -> list[dict]:
    paths = []
    if (data_dir / DEFAULT_FILE).exists():
        paths.append(data_dir / DEFAULT_FILE)
    paths += sorted((data_dir / "companies").glob("*.db")) if (data_dir / "companies").exists() else []
    files = []
    for path in paths:
        rel = path.relative_to(data_dir).as_posix()
        is_active = path.resolve() == active.resolve()
        name = company_name_in(path) or path.stem
        try:
            changed = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            changed = None
        files.append({"rel": rel, "name": name, "active": is_active, "file": path.name, "changed": changed})
    names = [f["name"] for f in files]
    for f in files:
        if names.count(f["name"]) > 1:
            f["name"] = f"{f['name']} ({f['file']})"
    return files


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:40] or "company"


def unique_path(folder: Path, slug: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{slug}.db"
    n = 2
    while path.exists():
        path = folder / f"{slug}-{n}.db"
        n += 1
    return path


def open_company_file(app, path: Path) -> None:
    """Make this file the one OpenBooks works on. Raises on refusal."""
    from .database import engine
    from .records import auto_backup

    data_dir = Path(app.config["DATA_DIR"])
    version = app.config["APP_VERSION"]
    backups = backup_folder_for(data_dir, path)
    old_path = Path(app.config["DATABASE_PATH"])
    if engine is not None:
        engine.dispose()
    try:
        if path.exists():
            auto_backup(data_dir, path, folder=backups)
        init_db(path, app_version=version, backup_dir=backups)
    except Exception:
        init_db(old_path, app_version=version, backup_dir=backup_folder_for(data_dir, old_path))  # put the old file back
        raise
    app.config["DATABASE_PATH"] = path
    app.config["BACKUP_DIR"] = backups
    registry = read_registry(data_dir)
    registry["active"] = path.relative_to(data_dir).as_posix()
    write_registry(data_dir, registry)


def looks_like_openbooks(path: Path) -> str | None:
    """None if this is an OpenBooks company file, otherwise why not."""
    try:
        with path.open("rb") as handle:
            if handle.read(16) != b"SQLite format 3\x00":
                return "That file isn't an OpenBooks company file (it isn't a database)."
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            connection.execute("PRAGMA quick_check").fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return "That file couldn't be read. It may be damaged."
    if not {"app_users", "company_settings", "customers"} <= tables:
        return "That database isn't an OpenBooks company file."
    return None


# ---------------------------------------------------------------- routes

def register_account_routes(app) -> None:
    from .mailer import MailError, email_ready, log_email, send_email, signature
    from .version import version_tuple

    def active_users(db_session):
        return db_session.query(AppUser).filter(AppUser.is_active.is_(True)).order_by(AppUser.display_name, AppUser.username).all()

    def files_context():
        data_dir = Path(app.config["DATA_DIR"])
        return list_company_files(data_dir, Path(app.config["DATABASE_PATH"]))

    app.jinja_env.globals.update(company_files=files_context, mask_email=mask_email,
                                 company_folder=lambda: str(Path(app.config["DATA_DIR"])))

    # ------------------------------------------------------------ login page data
    @app.context_processor
    def inject_login_users():
        if request.endpoint not in {"login", "forgot_password"}:
            return {}
        with get_session() as db_session:
            users = [{"id": u.id, "username": u.username, "label": u.display_name or u.username} for u in active_users(db_session)]
        return {"login_users": users}

    # ------------------------------------------------------------ forgot password
    @app.get("/forgot")
    def forgot_password():
        with get_session() as db_session:
            user = db_session.get(AppUser, optional_int(request.args.get("user")) or 0)
            if user is not None and not user.is_active:
                user = None
            company = get_company_settings(db_session)
            can_email = bool(user and user.email and email_ready(company))
            return render_template(
                "forgot.html", user=user, can_email=can_email, masked=mask_email(user.email) if user else "",
                has_recovery=bool(user and user.recovery_hash), step=request.args.get("step", ""),
            )

    @app.post("/forgot/recovery")
    def reset_with_recovery():
        user_id = optional_int(request.form.get("user_id")) or 0
        password, confirm = request.form.get("password", ""), request.form.get("confirm_password", "")
        with get_session() as db_session:
            user = db_session.get(AppUser, user_id)
            if user is None or not user.is_active or not check_recovery_code(user, request.form.get("code", "")):
                flash("That recovery code isn't right for this user. Check it and try again.")
                return redirect(url_for("forgot_password", user=user_id))
            problem = password_problem(password, confirm)
            if problem:
                flash(problem)
                return redirect(url_for("forgot_password", user=user_id))
            user.password_hash = generate_password_hash(password)
            code = set_recovery_code(user)  # the old code is used up
            db_session.query(PasswordResetCode).filter_by(user_id=user.id, used=False).update({"used": True})
            name = user.display_name or user.username
        session.clear()
        return render_template("recovery_code.html", code=code, name=name, reason="reset")

    @app.post("/forgot/email")
    def send_reset_code():
        user_id = optional_int(request.form.get("user_id")) or 0
        with get_session() as db_session:
            user = db_session.get(AppUser, user_id)
            company = get_company_settings(db_session)
            if user is None or not user.is_active or not user.email or not email_ready(company):
                flash("An email code can't be sent for this user.")
                return redirect(url_for("forgot_password", user=user_id))
            hour_ago = datetime.now() - timedelta(hours=1)
            recent = db_session.query(PasswordResetCode).filter(PasswordResetCode.user_id == user.id,
                                                                PasswordResetCode.created_at >= hour_ago).count()
            if recent >= CODES_PER_HOUR:
                flash("Too many codes were sent in the last hour. Use the newest code you received, or wait and try again.")
                return redirect(url_for("forgot_password", user=user_id, step="code"))
            code = f"{secrets.randbelow(1_000_000):06d}"
            subject = f"Your OpenBooks password reset code: {code}"
            body = (f"Hi {user.display_name or user.username},\n\n"
                    f"Someone (hopefully you) asked to reset the OpenBooks password for \"{user.username}\".\n\n"
                    f"Your code is: {code}\n\n"
                    f"It works for {CODE_MINUTES} minutes. If you didn't ask for this, you can ignore this email; "
                    f"your password hasn't changed.\n\n{signature(company)}")
            try:
                send_email(company, [user.email], subject, body)
            except MailError as exc:
                log_email(db_session, "password-reset", user.id, user.email, "Password reset code", str(exc))
                flash(f"The code couldn't be sent: {exc}")
                return redirect(url_for("forgot_password", user=user_id))
            now = datetime.now()
            db_session.query(PasswordResetCode).filter_by(user_id=user.id, used=False).update({"used": True})
            db_session.add(PasswordResetCode(user_id=user.id, code_hash=generate_password_hash(code), created_at=now,
                                             expires_at=now + timedelta(minutes=CODE_MINUTES)))
            log_email(db_session, "password-reset", user.id, user.email, "Password reset code")
            masked = mask_email(user.email)
        flash(f"A 6-digit code was sent to {masked}. It works for {CODE_MINUTES} minutes.")
        return redirect(url_for("forgot_password", user=user_id, step="code"))

    @app.post("/forgot/email-reset")
    def reset_with_email_code():
        user_id = optional_int(request.form.get("user_id")) or 0
        entered = re.sub(r"\D", "", request.form.get("code", ""))
        password, confirm = request.form.get("password", ""), request.form.get("confirm_password", "")
        with get_session() as db_session:
            user = db_session.get(AppUser, user_id)
            pending = (db_session.query(PasswordResetCode)
                       .filter_by(user_id=user_id, used=False).order_by(PasswordResetCode.created_at.desc()).first())
            if user is None or not user.is_active or pending is None or pending.expires_at < datetime.now():
                flash("That code has expired or was already used. Send a new one.")
                return redirect(url_for("forgot_password", user=user_id))
            if pending.attempts >= CODE_TRIES:
                pending.used = True
                flash("Too many wrong tries. Send a new code.")
                return redirect(url_for("forgot_password", user=user_id))
            if not check_password_hash(pending.code_hash, entered):
                pending.attempts += 1
                left = CODE_TRIES - pending.attempts
                flash(f"That code isn't right. {left} tr{'y' if left == 1 else 'ies'} left." if left else "Too many wrong tries. Send a new code.")
                if not left:
                    pending.used = True
                return redirect(url_for("forgot_password", user=user_id, step="code"))
            problem = password_problem(password, confirm)
            if problem:
                flash(problem)
                return redirect(url_for("forgot_password", user=user_id, step="code"))
            user.password_hash = generate_password_hash(password)
            pending.used = True
        session.clear()
        flash("Password changed. Sign in with your new password.")
        return redirect(url_for("login"))

    # ------------------------------------------------------------ my account
    @app.get("/account")
    def my_account():
        with get_session() as db_session:
            user = db_session.get(AppUser, g.current_user["id"])
            return render_template("account.html", user=user)

    @app.post("/account")
    def update_my_account():
        action = request.form.get("action")
        with get_session() as db_session:
            user = db_session.get(AppUser, g.current_user["id"])
            if action == "profile":
                user.display_name = (request.form.get("display_name") or "").strip() or None
                email = (request.form.get("email") or "").strip() or None
                from .mailer import valid_address
                if email and not valid_address(email):
                    flash("That email address doesn't look right.")
                    return redirect(url_for("my_account"))
                user.email = email
                flash("Saved.")
                return redirect(url_for("my_account"))
            if not check_password_hash(user.password_hash, request.form.get("current_password", "")):
                flash("Your current password isn't right.")
                return redirect(url_for("my_account"))
            if action == "password":
                problem = password_problem(request.form.get("password", ""), request.form.get("confirm_password", ""))
                if problem:
                    flash(problem)
                    return redirect(url_for("my_account"))
                user.password_hash = generate_password_hash(request.form["password"])
                flash("Password changed.")
                return redirect(url_for("my_account"))
            if action == "recovery":
                code = set_recovery_code(user)
                name = user.display_name or user.username
                return render_template("recovery_code.html", code=code, name=name, reason="new")
        return redirect(url_for("my_account"))

    # ------------------------------------------------------------ users
    @app.get("/settings/users")
    def users_settings():
        with get_session() as db_session:
            users = db_session.query(AppUser).order_by(AppUser.is_active.desc(), AppUser.display_name, AppUser.username).all()
            return render_template("users.html", users=users, me=g.current_user["id"])

    @app.post("/settings/users")
    def add_user():
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password", "")
        if len(username) < 3:
            flash("The username must be at least 3 characters.")
            return redirect(url_for("users_settings"))
        problem = password_problem(password, request.form.get("confirm_password", ""))
        if problem:
            flash(problem)
            return redirect(url_for("users_settings"))
        with get_session() as db_session:
            if db_session.query(AppUser).filter(AppUser.username == username).first():
                flash(f"There's already a user called {username}.")
                return redirect(url_for("users_settings"))
            user = AppUser(username=username, password_hash=generate_password_hash(password),
                           display_name=(request.form.get("display_name") or "").strip() or None,
                           email=(request.form.get("email") or "").strip() or None)
            db_session.add(user)
        flash(f"{username} can now sign in. Ask them to make a recovery code under My account.")
        return redirect(url_for("users_settings"))

    @app.post("/settings/users/<int:user_id>")
    def update_user(user_id: int):
        action = request.form.get("action")
        with get_session() as db_session:
            user = db_session.get(AppUser, user_id)
            if user is None:
                return redirect(url_for("users_settings"))
            if action == "deactivate":
                if user.id == g.current_user["id"]:
                    flash("You can't turn off your own sign-in.")
                elif db_session.query(AppUser).filter(AppUser.is_active.is_(True)).count() <= 1:
                    flash("At least one user has to be able to sign in.")
                else:
                    user.is_active = False
                    flash(f"{user.username} can no longer sign in.")
            elif action == "activate":
                user.is_active = True
                flash(f"{user.username} can sign in again.")
            elif action == "email":
                user.email = (request.form.get("email") or "").strip() or None
                flash("Email saved.")
            elif action == "password":
                problem = password_problem(request.form.get("password", ""), request.form.get("confirm_password", ""))
                if problem:
                    flash(problem)
                else:
                    user.password_hash = generate_password_hash(request.form["password"])
                    flash(f"New password set for {user.username}. Let them know it, and ask them to change it.")
        return redirect(url_for("users_settings"))

    # ------------------------------------------------------------ company files
    @app.post("/files/switch")
    def switch_company_file():
        data_dir = Path(app.config["DATA_DIR"])
        target = resolve(data_dir, request.form.get("file", ""))
        if target is None or not target.exists():
            flash("That company file wasn't found.")
            return redirect(url_for("login"))
        if target.resolve() == Path(app.config["DATABASE_PATH"]).resolve():
            return redirect(url_for("login"))
        try:
            open_company_file(app, target)
        except DataNewerThanAppError:
            flash("That company file was saved by a newer OpenBooks. Update OpenBooks first, then open it.")
            return redirect(url_for("login"))
        except UpgradeFailedError as exc:
            flash(str(exc))
            return redirect(url_for("login"))
        session.clear()
        flash(f"Opened {company_name_in(target) or target.stem}.")
        return redirect(url_for("login"))

    @app.get("/files/new")
    def new_company_file():
        return render_template("company_file_new.html")

    @app.post("/files/new")
    def create_company_file():
        name = (request.form.get("company_name") or "").strip()
        if len(name) < 2:
            flash("Give the new company a name.")
            return redirect(url_for("new_company_file"))
        data_dir = Path(app.config["DATA_DIR"])
        path = unique_path(data_dir / "companies", slugify(name))
        try:
            open_company_file(app, path)
        except Exception as exc:
            path.unlink(missing_ok=True)
            flash(f"The company file couldn't be made: {exc}")
            return redirect(url_for("new_company_file"))
        with get_session() as db_session:
            company = get_company_settings(db_session)
            company.company_name = name
        session.clear()
        flash(f"New company file for {name} is ready. Create its first user to sign in.")
        return redirect(url_for("setup_admin"))

    @app.get("/files/open")
    def open_other_file():
        return render_template("company_file_open.html")

    @app.post("/files/open")
    def copy_in_company_file():
        upload = request.files.get("company_file")
        if upload is None or not upload.filename:
            flash("Choose the company file (.db) to open.")
            return redirect(url_for("open_other_file"))
        data_dir = Path(app.config["DATA_DIR"])
        with tempfile.TemporaryDirectory(prefix="openbooks-open-") as work:
            temp = Path(work) / "incoming.db"
            upload.save(temp)
            problem = looks_like_openbooks(temp)
            if problem:
                flash(problem)
                return redirect(url_for("open_other_file"))
            version = read_data_version(temp)
            if version and version_tuple(version) > version_tuple(app.config["APP_VERSION"]):
                flash(f"That file was saved by OpenBooks {version}, which is newer than this one. Update OpenBooks first.")
                return redirect(url_for("open_other_file"))
            name = company_name_in(temp) or Path(upload.filename).stem
            path = unique_path(data_dir / "companies", slugify(name))
            shutil.copyfile(temp, path)
        try:
            open_company_file(app, path)
        except Exception as exc:
            flash(f"That file couldn't be opened: {exc}. Your copy is kept at {path.name}; the original is untouched.")
            return redirect(url_for("open_other_file"))
        session.clear()
        flash(f"Copied in and opened {name}. The original file wasn't changed. Sign in with that file's username and password.")
        return redirect(url_for("login"))
