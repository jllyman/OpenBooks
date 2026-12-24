# OpenBooks

OpenBooks is a local-first Windows accounting and job tracking app for a fabrication and woodworking business. It runs entirely on your machine using Flask and SQLite.

There is also a native C++ version in [`native_cpp`](./native_cpp) for a compiled local workflow.

## Features

- Dashboard with AR, AP, invoice, bill, and active job totals
- Customer management
- Job tracking with due dates, status, estimates, and actual costs
- Invoicing with line items
- Vendor bills for accounts payable
- Payment tracking for money received and money paid

## Quick start

1. Open PowerShell in this folder.
2. Run `.\start_openbooks.bat`
3. Open `http://127.0.0.1:5000`

By default OpenBooks listens on all network interfaces, so other computers on the network can reach it at `http://<this-computer's-IP>:5000`. These environment variables change that:

- `OPENBOOKS_HOST` – address to listen on (default `0.0.0.0`; use `127.0.0.1` for this computer only)
- `OPENBOOKS_PORT` – port (default `5000`)
- `OPENBOOKS_DEBUG` – set to `1` to turn on Flask debug mode (leave off when others can reach it)

## Installed desktop app

OpenBooks can be installed like any Windows program. It opens in its own window and only this PC can reach it.

- Build the installer: run `build_installer.bat` (or `build_installer.bat 1.1.0` to set the version). It needs Inno Setup 6 (`winget install JRSoftware.InnoSetup`) and writes `dist\OpenBooks-Setup-<version>.exe`.
- Install: run that file. It adds OpenBooks, OpenBooks Password Reset and OpenBooks Data Folder to the Start menu, plus an optional desktop shortcut. No admin rights needed.
- Data: the installed app keeps the database, uploads and sign-in key in `%LOCALAPPDATA%\OpenBooks`. Updating or uninstalling leaves that folder alone. Set `OPENBOOKS_DATA_DIR` to use another folder.
- Moving over: the first time it opens with no data, it asks whether to copy in an existing OpenBooks folder (one that contains `openbooks.db`). The original folder is not changed.
- Troubleshooting: the installed app writes `openbooks.log` in its data folder.
- From source, `.venv\Scripts\python.exe desktop.py` opens the same window without installing.

## Sign-in and password reset

- The first time OpenBooks opens with no accounts, it asks you to create the admin account.
- Forgot a username or password? On the computer hosting OpenBooks, run `reset_password.bat` in this folder. It lists the accounts, lets you pick one and set a new password (at least 10 characters), and re-enables the account.
- Before changing anything it saves a copy of the database as `openbooks.before-password-reset-<date-time>.db`.

## Data

- The SQLite database is created automatically as `openbooks.db`.
- This is an MVP foundation, so it is intended to be extended with estimates, inventory, reports, tax handling, and double-entry bookkeeping later.

## Native C++ Version

- Source: `native_cpp`
- Storage: local CSV files in `native_cpp\data`
- Build helper: `native_cpp\build_native.bat`
