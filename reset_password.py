"""Reset an OpenBooks login password from the computer hosting OpenBooks.

Run reset_password.bat (or: .venv\\Scripts\\python.exe reset_password.py).
It lists the accounts in openbooks.db, backs the database up, and sets a new
password for the account you pick. The account is also re-enabled.
"""

import getpass
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from werkzeug.security import generate_password_hash

from app import get_data_dir, is_installed_app

from app.accounts import active_database  # noqa: E402

# The company file OpenBooks last opened (see the login page's Company files).
DB_PATH = active_database(get_data_dir(Path(__file__).resolve().parent / "app"))
MIN_PASSWORD_LENGTH = 10  # matches the rule in app/routes.py


def main() -> int:
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Start OpenBooks once to create it, then set up the admin account in the browser.")
        return 1

    with sqlite3.connect(DB_PATH) as conn:
        users = conn.execute(
            "SELECT id, username, display_name, is_active FROM app_users ORDER BY id"
        ).fetchall()

    if not users:
        print("There are no accounts yet. Start OpenBooks and open it in a browser to create the admin account.")
        return 1

    print("OpenBooks accounts:\n")
    for index, (_, username, display_name, is_active) in enumerate(users, start=1):
        label = f" ({display_name})" if display_name else ""
        status = "" if is_active else "  [disabled]"
        print(f"  {index}. {username}{label}{status}")
    print()

    choice = input("Number of the account to reset (blank to cancel): ").strip()
    if not choice:
        print("Cancelled. Nothing was changed.")
        return 0
    if not choice.isdigit() or not 1 <= int(choice) <= len(users):
        print("That is not one of the listed numbers. Nothing was changed.")
        return 1
    user_id, username = users[int(choice) - 1][:2]

    while True:
        password = getpass.getpass(f"New password for {username} (at least {MIN_PASSWORD_LENGTH} characters): ")
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
            continue
        if password != getpass.getpass("Type it again: "):
            print("Passwords do not match.")
            continue
        break

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = DB_PATH.with_name(f"openbooks.before-password-reset-{stamp}.db")
    shutil.copy2(DB_PATH, backup_path)

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE app_users SET password_hash = ?, is_active = 1 WHERE id = ?",
            (generate_password_hash(password), user_id),
        )

    print(f"\nPassword updated for {username}. You can sign in now.")
    print(f"Backup of the previous database: {backup_path.name}")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        print("\nCancelled. Nothing was changed.")
        code = 1
    if is_installed_app():
        # Opened from the Start Menu: keep the window open so the result can be read.
        input("\nPress Enter to close this window.")
    sys.exit(code)
