"""Sending email from OpenBooks over your own mail server (SMTP).

Settings > Email holds the server details for your business address. The
password is encrypted with Windows (DPAPI) for the Windows account running
OpenBooks, so the company file alone never reveals it.

Quotes and invoices go out with a PDF made from their print page by
Microsoft Edge (or Chrome) running hidden. Appointment reminders and
password-reset codes are plain messages. Every attempt is written to
email_log, and nothing is ever sent without someone pressing Send.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import smtplib
import socket
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from flask import current_app, flash, g, redirect, render_template, request, url_for

from .database import (
    Appointment,
    CompanySettings,
    EmailLog,
    Invoice,
    Quote,
    get_company_settings,
    get_session,
    invoice_balance,
    invoice_paid,
    invoice_total,
    quote_total,
)
from .records import safe_next

EMAIL_PATTERN = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
SECURITY_CHOICES = [
    ("ssl", "SSL/TLS (usually port 465)"),
    ("starttls", "STARTTLS (usually port 587)"),
    ("none", "None (not recommended)"),
]
DEFAULT_PORTS = {"ssl": 465, "starttls": 587, "none": 25}


class MailError(RuntimeError):
    """A problem worth showing the person, in plain words."""


# ---------------------------------------------------------------- password storage

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data: bytes) -> _Blob:
        buffer = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    def _crypt(data: bytes, protect: bool) -> bytes:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        source, out = _blob(data), _Blob()
        entropy = _blob(b"OpenBooks SMTP password")
        call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        ok = call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x01, ctypes.byref(out))
        if not ok:
            raise MailError("Windows couldn't unlock the saved email password. Enter it again in Settings > Email.")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)


def protect(secret: str) -> str:
    if sys.platform == "win32":
        return "dpapi:" + base64.b64encode(_crypt(secret.encode("utf-8"), True)).decode("ascii")
    return "plain:" + base64.b64encode(secret.encode("utf-8")).decode("ascii")


def unprotect(stored: str | None) -> str:
    if not stored:
        return ""
    kind, _, data = stored.partition(":")
    raw = base64.b64decode(data)
    if kind == "dpapi":
        if sys.platform != "win32":
            raise MailError("The saved email password can only be read on the Windows computer that saved it.")
        return _crypt(raw, False).decode("utf-8")
    return raw.decode("utf-8")


# ---------------------------------------------------------------- sending

def email_ready(company: CompanySettings | None) -> bool:
    return bool(company and company.smtp_host and company.email_from)


def valid_address(value: str | None) -> bool:
    return bool(value and EMAIL_PATTERN.match(value.strip()))


def split_addresses(value: str | None) -> list[str]:
    return [part.strip() for part in re.split(r"[,;]", value or "") if part.strip()]


def default_signature(company: CompanySettings) -> str:
    lines = [company.company_name or ""]
    if company.phone:
        lines.append(company.phone)
    if company.email_from or company.email:
        lines.append(company.email_from or company.email)
    if company.website:
        lines.append(company.website)
    return "\n".join(line for line in lines if line)


def signature(company: CompanySettings) -> str:
    return (company.email_signature or "").strip() or default_signature(company)


def connect(company: CompanySettings, password: str | None = None) -> smtplib.SMTP:
    host = (company.smtp_host or "").strip()
    security = company.smtp_security or "ssl"
    port = company.smtp_port or DEFAULT_PORTS.get(security, 465)
    secret = unprotect(company.smtp_password) if password is None else password
    context = ssl.create_default_context()
    try:
        if security == "ssl":
            server = smtplib.SMTP_SSL(host, port, context=context, timeout=30)
        else:
            server = smtplib.SMTP(host, port, timeout=30)
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
        if company.smtp_username:
            server.login(company.smtp_username, secret)
        return server
    except smtplib.SMTPAuthenticationError:
        raise MailError("The email server turned down the username or password. Check them in Settings > Email "
                        "(some hosts need an \"app password\" instead of your normal one).")
    except socket.gaierror:
        raise MailError(f"Couldn't find the email server \"{host}\". Check the server name in Settings > Email, and the internet connection.")
    except ssl.SSLError as exc:
        raise MailError(f"The secure connection to {host} failed ({exc.reason or exc}). Try the other security option or port.")
    except (TimeoutError, socket.timeout):
        raise MailError(f"The email server {host} didn't answer on port {port}. Check the port and security setting.")
    except ConnectionRefusedError:
        raise MailError(f"The email server {host} refused the connection on port {port}. Check the port and security setting.")
    except smtplib.SMTPNotSupportedError:
        raise MailError(f"{host} doesn't support that security option. Try SSL/TLS on 465 or STARTTLS on 587.")
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Couldn't connect to the email server: {exc}")


def send_email(company: CompanySettings, to: list[str], subject: str, body: str,
               attachments: list[tuple[str, bytes, str]] | None = None, cc: list[str] | None = None,
               password: str | None = None) -> None:
    """Send one message. Raises MailError with a readable reason."""
    if not email_ready(company):
        raise MailError("Email isn't set up yet. Add your mail server in Settings > Email.")
    to, cc = [a for a in to if a], [a for a in (cc or []) if a]
    bad = [a for a in to + cc if not valid_address(a)]
    if not to or bad:
        raise MailError(f"Check the email address{'es' if len(bad) > 1 else ''}: {', '.join(bad) or 'none given'}.")
    message = EmailMessage()
    sender = company.email_from.strip()
    message["From"] = formataddr((company.email_from_name or company.company_name or "", sender))
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    message.set_content(body)
    for filename, data, mimetype in attachments or []:
        main, _, sub = mimetype.partition("/")
        message.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    recipients = to + cc + ([sender] if company.email_copy_self else [])
    server = connect(company, password)
    try:
        refused = server.send_message(message, from_addr=sender, to_addrs=recipients)
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError(f"The email server refused {', '.join(exc.recipients)}. Check the address.")
    except smtplib.SMTPSenderRefused:
        raise MailError(f"The email server won't send from {sender}. The From address usually has to match the account you sign in with.")
    except smtplib.SMTPDataError as exc:
        raise MailError(f"The email server rejected the message: {exc.smtp_error.decode(errors='replace') if isinstance(exc.smtp_error, bytes) else exc.smtp_error}")
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Sending failed: {exc}")
    finally:
        try:
            server.quit()
        except Exception:
            pass
    if refused:
        raise MailError(f"Sent, but the server refused: {', '.join(refused)}.")


def log_email(session, kind: str, record_id, to: str, subject: str, error: str | None = None) -> None:
    user = getattr(g, "current_user", None)
    session.add(EmailLog(sent_at=datetime.now(), kind=kind, record_id=record_id, to_address=to[:320], subject=subject[:240],
                         ok=error is None, error=error, sent_by=user["display_name"] if user else None))


def email_history(kind: str, record_id: int) -> list[EmailLog]:
    with get_session() as session:
        rows = (session.query(EmailLog).filter_by(kind=kind, record_id=record_id, ok=True)
                .order_by(EmailLog.sent_at.desc()).limit(5).all())
        session.expunge_all()
        return rows


# ---------------------------------------------------------------- PDFs

def find_browser() -> Path | None:
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("msedge") or shutil.which("chrome")
    return Path(found) if found else None


def html_to_pdf(html: str) -> bytes:
    """Print a page to PDF with a hidden Edge/Chrome. Raises MailError."""
    browser = find_browser()
    if browser is None:
        raise MailError("Making the PDF needs Microsoft Edge or Google Chrome, and neither was found.")
    static_dir = Path(current_app.static_folder)
    uploads_dir = Path(current_app.config["UPLOADS_DIR"])
    page = html.replace('"/static/uploads/', '"' + uploads_dir.as_uri() + "/")
    page = page.replace('"/static/', '"' + static_dir.as_uri() + "/")
    with tempfile.TemporaryDirectory(prefix="openbooks-pdf-") as work:
        work_dir = Path(work)
        source = work_dir / "page.html"
        target = work_dir / "page.pdf"
        source.write_text(page, encoding="utf-8")
        command = [
            str(browser), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--allow-file-access-from-files", f"--user-data-dir={work_dir / 'profile'}",
            "--no-pdf-header-footer", "--print-to-pdf-no-header", f"--print-to-pdf={target}", source.as_uri(),
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.run(command, capture_output=True, timeout=90, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise MailError("Making the PDF took too long. Try again, or send it without the PDF.")
        if not target.exists() or target.stat().st_size < 500:
            raise MailError("The PDF couldn't be made. Try again, or send it without the PDF.")
        return target.read_bytes()


def safe_filename(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "document"


# ---------------------------------------------------------------- message templates

def first_name(name: str | None) -> str:
    return (name or "").split()[0] if name and name.split() else "there"


def quote_message(quote: Quote, company: CompanySettings) -> tuple[str, str]:
    who = company.company_name or "us"
    subject = f"Quote {quote.quote_number} from {who}"
    valid = f", good until {quote.valid_until.strftime('%B')} {quote.valid_until.day}" if quote.valid_until else ""
    body = (f"Hi {first_name(quote.customer.name if quote.customer else None)},\n\n"
            f"Thank you for the opportunity. Your quote {quote.quote_number} for ${quote_total(quote):,.2f} is attached{valid}.\n\n"
            f"Reply to this email with any questions, or to let us know you'd like to go ahead.\n\n"
            f"Thank you,\n{signature(company)}")
    return subject, body


def invoice_message(invoice: Invoice, company: CompanySettings) -> tuple[str, str]:
    who = company.company_name or "us"
    subject = f"Invoice {invoice.invoice_number} from {who}"
    balance = invoice_balance(invoice)
    due = f"{invoice.due_date.strftime('%B')} {invoice.due_date.day}, {invoice.due_date.year}" if invoice.due_date else "on receipt"
    body = (f"Hi {first_name(invoice.customer.name if invoice.customer else None)},\n\n"
            f"Your invoice {invoice.invoice_number} is attached. The amount due is ${balance:,.2f}, due {due}.\n\n"
            f"Thank you for your business. Reply to this email with any questions.\n\n"
            f"{signature(company)}")
    return subject, body


# ---------------------------------------------------------------- routes

def register_email_routes(app) -> None:
    app.jinja_env.globals.update(email_history=email_history)

    @app.context_processor
    def inject_email_ready():
        with get_session() as session:
            return {"email_ready": email_ready(session.get(CompanySettings, 1))}

    # ------------------------------------------------------------ settings
    @app.get("/settings/email")
    def email_settings():
        with get_session() as session:
            company = get_company_settings(session)
            recent = session.query(EmailLog).order_by(EmailLog.sent_at.desc()).limit(10).all()
            return render_template("email_settings.html", company=company, security_choices=SECURITY_CHOICES,
                                   has_password=bool(company.smtp_password), default_signature=default_signature(company),
                                   recent=recent, active_section="email")

    @app.post("/settings/email")
    def save_email_settings():
        action = request.form.get("action", "save")
        with get_session() as session:
            company = get_company_settings(session)
            company.smtp_host = (request.form.get("smtp_host") or "").strip() or None
            security = request.form.get("smtp_security")
            company.smtp_security = security if security in DEFAULT_PORTS else "ssl"
            try:
                company.smtp_port = int(request.form.get("smtp_port") or DEFAULT_PORTS[company.smtp_security])
            except ValueError:
                company.smtp_port = DEFAULT_PORTS[company.smtp_security]
            company.smtp_username = (request.form.get("smtp_username") or "").strip() or None
            new_password = request.form.get("smtp_password") or ""
            if new_password:
                company.smtp_password = protect(new_password)
            elif request.form.get("forget_password"):
                company.smtp_password = None
            company.email_from = (request.form.get("email_from") or "").strip() or None
            company.email_from_name = (request.form.get("email_from_name") or "").strip() or None
            company.email_copy_self = request.form.get("email_copy_self") == "yes"
            company.email_signature = (request.form.get("email_signature") or "").strip() or None
            if company.email_from and not valid_address(company.email_from):
                flash("The From address doesn't look like an email address.")
                return redirect(url_for("email_settings"))

            if action == "test":
                target = (request.form.get("test_to") or "").strip() or company.email_from
                subject = f"OpenBooks test email from {company.company_name or 'OpenBooks'}"
                try:
                    send_email(company, [target], subject,
                               "This is a test from OpenBooks. If you're reading it, sending email works.\n\n" + signature(company))
                    log_email(session, "test", None, target, subject)
                    flash(f"Settings saved and a test email was sent to {target}. Check that inbox (and its spam folder).")
                except MailError as exc:
                    log_email(session, "test", None, target or "", subject, str(exc))
                    flash(f"Settings saved, but the test email failed: {exc}")
            else:
                flash("Email settings saved.")
        return redirect(url_for("email_settings"))

    # ------------------------------------------------------------ compose and send
    def compose(kind: str, record, to: str, subject: str, body: str, attach_label: str | None, back: str, preview: str | None):
        return render_template("email_compose.html", kind=kind, record=record, to=to, subject=subject, body=body,
                               attach_label=attach_label, back=back, preview=preview)

    def read_compose():
        to = split_addresses(request.form.get("to"))
        cc = split_addresses(request.form.get("cc"))
        subject = (request.form.get("subject") or "").strip()
        body = (request.form.get("body") or "").strip()
        return to, cc, subject, body

    def not_ready_redirect(back):
        flash("Set up email first: Settings > Email.")
        return redirect(url_for("email_settings", next=back))

    @app.get("/quotes/<int:quote_id>/email")
    def email_quote(quote_id: int):
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                return redirect(url_for("quotes"))
            company = get_company_settings(session)
            back = url_for("edit_quote", quote_id=quote_id)
            if not email_ready(company):
                return not_ready_redirect(back)
            subject, body = quote_message(quote, company)
            return compose("quote", quote, quote.customer.email if quote.customer and quote.customer.email else "",
                           subject, body, f"Quote-{quote.quote_number}.pdf", back, url_for("print_quote", quote_id=quote_id))

    @app.post("/quotes/<int:quote_id>/email")
    def send_quote(quote_id: int):
        to, cc, subject, body = read_compose()
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                return redirect(url_for("quotes"))
            company = get_company_settings(session)
            try:
                attachments = []
                if request.form.get("attach") == "yes":
                    html = render_template("quote_print.html", quote=quote, company=company, quote_total=quote_total, for_pdf=True)
                    attachments.append((safe_filename(f"Quote-{quote.quote_number}") + ".pdf", html_to_pdf(html), "application/pdf"))
                send_email(company, to, subject, body, attachments, cc)
            except MailError as exc:
                log_email(session, "quote", quote_id, ", ".join(to), subject, str(exc))
                flash(f"Not sent: {exc}")
                return compose("quote", quote, request.form.get("to", ""), subject, body, f"Quote-{quote.quote_number}.pdf",
                               url_for("edit_quote", quote_id=quote_id), url_for("print_quote", quote_id=quote_id))
            log_email(session, "quote", quote_id, ", ".join(to), subject)
            if quote.status == "Draft":
                quote.status = "Sent"
        flash(f"Quote emailed to {', '.join(to)}.")
        return redirect(url_for("edit_quote", quote_id=quote_id))

    @app.get("/invoices/<int:invoice_id>/email")
    def email_invoice(invoice_id: int):
        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                return redirect(url_for("invoices"))
            company = get_company_settings(session)
            back = url_for("edit_invoice", invoice_id=invoice_id)
            if not email_ready(company):
                return not_ready_redirect(back)
            subject, body = invoice_message(invoice, company)
            return compose("invoice", invoice, invoice.customer.email if invoice.customer and invoice.customer.email else "",
                           subject, body, f"Invoice-{invoice.invoice_number}.pdf", back, url_for("print_invoice", invoice_id=invoice_id))

    @app.post("/invoices/<int:invoice_id>/email")
    def send_invoice(invoice_id: int):
        to, cc, subject, body = read_compose()
        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                return redirect(url_for("invoices"))
            company = get_company_settings(session)
            try:
                attachments = []
                if request.form.get("attach") == "yes":
                    html = render_template("invoice_print.html", invoice=invoice, company=company, invoice_total=invoice_total,
                                           invoice_paid=invoice_paid, for_pdf=True)
                    attachments.append((safe_filename(f"Invoice-{invoice.invoice_number}") + ".pdf", html_to_pdf(html), "application/pdf"))
                send_email(company, to, subject, body, attachments, cc)
            except MailError as exc:
                log_email(session, "invoice", invoice_id, ", ".join(to), subject, str(exc))
                flash(f"Not sent: {exc}")
                return compose("invoice", invoice, request.form.get("to", ""), subject, body, f"Invoice-{invoice.invoice_number}.pdf",
                               url_for("edit_invoice", invoice_id=invoice_id), url_for("print_invoice", invoice_id=invoice_id))
            log_email(session, "invoice", invoice_id, ", ".join(to), subject)
            if invoice.status == "Draft":
                invoice.status = "Sent"
        flash(f"Invoice emailed to {', '.join(to)}.")
        return redirect(url_for("edit_invoice", invoice_id=invoice_id))

    @app.get("/appointments/<int:appointment_id>/email")
    def email_reminder(appointment_id: int):
        from .schedule import reminder_message

        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                return redirect(url_for("reminders"))
            company = get_company_settings(session)
            back = safe_next(url_for("reminders", date=appointment.start_at.date().isoformat()))
            if not email_ready(company):
                return not_ready_redirect(back)
            day = appointment.start_at
            subject = f"Appointment reminder: {day.strftime('%A, %B')} {day.day}"
            body = reminder_message(appointment, company) + "\n\n" + signature(company)
            to = appointment.customer.email if appointment.customer and appointment.customer.email else ""
            return compose("reminder", appointment, to, subject, body, None, back, None)

    @app.post("/appointments/<int:appointment_id>/email")
    def send_reminder(appointment_id: int):
        to, cc, subject, body = read_compose()
        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                return redirect(url_for("reminders"))
            company = get_company_settings(session)
            back = safe_next(url_for("reminders", date=appointment.start_at.date().isoformat()))
            try:
                send_email(company, to, subject, body, None, cc)
            except MailError as exc:
                log_email(session, "reminder", appointment_id, ", ".join(to), subject, str(exc))
                flash(f"Not sent: {exc}")
                return compose("reminder", appointment, request.form.get("to", ""), subject, body, None, back, None)
            log_email(session, "reminder", appointment_id, ", ".join(to), subject)
            appointment.reminded = True
        flash(f"Reminder emailed to {', '.join(to)}.")
        return redirect(back)
