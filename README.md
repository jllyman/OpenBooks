# OpenBooks

OpenBooks is a local-first Windows accounting and job tracking app for a fabrication and woodworking business. It runs entirely on your machine using Flask and SQLite.

## Features

- **Technician workflow, one page per job.** Start a job (customer, job and ticket in one form), then from the job page: make a quote in one click, log the real work (labor hours, parts and notes, each with a photo), and build the invoice from accepted quotes and unbilled work. Billed work is marked so it is never charged twice; deleting a draft invoice frees it again. A printable job summary pulls it all together.
- **Scheduling.** A Work calendar (appointments, technician time off, job and ticket due dates; double-bookings flagged) and a Billing calendar (invoices due to you, bills to pay, quotes expiring; overdue listed at the top), each with week and month views. Book a visit from a job, ticket, customer or the dashboard, which shows today's schedule. A Reminders page has a ready-to-send message for each of tomorrow's customers.
- **Email from your business address.** Settings > Email connects your mail server (SMTP; the password is encrypted for your Windows account). Quotes and invoices are sent with a PDF of their print page, appointment reminders as plain messages, each from an editable draft. Everything sent is logged.
- **Sign-in.** Pick your name from a list; "Forgot password?" resets it with a one-time recovery code or a 6-digit code emailed to you. Settings > Users and sign-in adds people; My account changes your password and makes a new recovery code.
- **A dashboard in three tabs.** The Work (opens first): this week's work calendar at the top, jobs in progress with their next step, work ready to bill, open tickets. The Money: this week's billing calendar at the top, what's owed to you and overdue, bills to pay, quotes waiting on customers. The Reports: profit this month, last month, this quarter and this year, plus reports, spreadsheet exports and backups.
- **Several company files.** The login page lists every company file in the OpenBooks folder; click one to switch. From there you can also start a new company file, or open (copy in) a file from elsewhere without changing the original.
- **Website quote requests.** Settings > Website requests makes a key pair and hands out a PHP add-on (`app/web_addon`) for a cPanel host such as Bluehost: a phone-friendly "Request a quote" form with an estimate from a price list you publish from OpenBooks. Each request is sealed with the public key (libsodium) the moment it arrives, so the web host only holds data it cannot read; OpenBooks collects them over HTTPS with a secret token (every 10 minutes while open, or Check now), opens them with the private key kept on this PC, and deletes them from the site. Nothing connects in to this computer. Import makes or matches the customer, a job with a ticket carrying the vehicle or device, and a draft quote with the customer's photos.
- **Phone app (on/off in Settings > Phone app).** Part of the same website add-on, at /quote-request/phone/. Phones look up customers, open tickets and jobs, and the last year of quotes and invoices, and make customers, quotes and invoices. Each phone is paired by scanning a one-time QR code (the secret sits after `#`, which browsers never send to the site), makes its own P-256 key, and is locked with a PIN; everything on the site and on the phone is AES-256-GCM encrypted so the host can't read it. OpenBooks publishes the encrypted copy and collects what phones made every 3 minutes while open. Each phone gets blocks of real quote and invoice numbers that OpenBooks skips. Revoke cuts a lost phone off at once; turning the app off removes the copy from the site.
- **Tickets show where they stand.** Each ticket page opens with Customer > Job > Quote > Work > Invoice > Paid, what is done, and the button for the next step: make a new job, add the ticket to one of the customer's open jobs, move it or take it off, make a quote, build the invoice, book a visit. Job pages can add existing tickets; ticket and customer lists show each ticket's job. Work already invoiced never moves with a ticket. **Bill this ticket** makes an invoice straight from a ticket (with or without a job); the invoice names its ticket on screen, in the invoice list and on the printout (with the vehicle or device), and the ticket lists its invoices.
- Work logs on tickets too; "Make this a job" turns a ticket into a job and brings its work along
- Photos on individual quote and invoice line items, carried from quote to invoice and shown on prints
- Job defaults in Settings > Company: labor rate, sales tax rate and payment terms
- Dashboard with money owed to you (AR), money you owe (AP), revenue and active jobs
- Customers with billing addresses and a page per customer
- Jobs with estimates, linked bills and expenses, and cost and profit per job
- Quotes and invoices with line items and sales tax; convert a quote to an invoice
- Modern look with quick color themes in Settings > Appearance
- Status that follows payments and due dates (Paid, Partially Paid, Overdue)
- Bills, payments and direct income and expenses, all editable
- Tickets for service work
- Reports by date range, receivables aging, tax report (cash or accrual), CSV export
- Daily automatic backups, plus Back up now and a full .zip download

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

## Updates

Installed copies check GitHub Releases for this repository (`jllyman/OpenBooks`, set in `app/version.py`) when they start. If a newer version is published, a banner offers it. **Settings > Updates** shows the release notes and an **Install update** button. OpenBooks downloads the installer, checks its SHA-256 against the published checksum, closes, upgrades itself in place and reopens. Nothing installs without the user clicking.

How company data is protected:

- The installer only replaces program files. The data folder is never touched.
- The first time a new version opens a company file, it saves a full copy as `backups\openbooks-before-update-<old>-to-<new>.db`.
- If any upgrade step fails, that copy is put back and the error is shown, so a half-upgraded file is never left behind.
- Each file remembers which version last opened it. An older OpenBooks refuses to open a file from a newer one and leaves it unchanged.
- Rules for code changes: database upgrades only **add** tables, columns and defaults. Never drop or rename a column, and never rewrite existing values unless that change is listed in `tools/upgrade_check.py`.

### Publishing a release

1. Merge your changes into `main` and switch to it.
2. Run `.\release.ps1 1.3.0`. Use the next version number; notes can be given with `-Notes "..."`, otherwise Notepad opens for them.
3. The script runs `tools\upgrade_check.py`, which upgrades a **copy** of your company file and fails if any row, column or value was lost. It then builds the installer and checksum, shows a summary, and publishes only after you type `yes`.

It needs the GitHub CLI signed in once: `gh auth login`.

## Sign-in and password reset

- The first time OpenBooks opens with no accounts, it asks you to create the admin account.
- Forgot a username or password? In the installed app, close OpenBooks and open **OpenBooks Password Reset** from the Start menu. When running from this folder, run `reset_password.bat` instead. It lists the accounts, lets you pick one and set a new password (at least 10 characters), and re-enables the account.
- Before changing anything it saves a copy of the database as `openbooks.before-password-reset-<date-time>.db`.

## Data

- The SQLite database is created automatically as `openbooks.db`: in this folder when run with `start_openbooks.bat`, or in `%LOCALAPPDATA%\OpenBooks` for the installed app. These are separate copies.
- Backups are kept in a `backups` folder next to the database (Settings > Backups).

## Archive

Old material, such as the unfinished C++ version, is in [`archive`](./archive). It is not used by the app.
