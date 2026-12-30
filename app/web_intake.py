"""Quote requests from the business website.

How it fits together:
- Settings > Website requests makes a key pair and a secret token, then hands
  out the website add-on (app/web_addon) as a zip with config.php filled in:
  the PUBLIC key and the token's SHA-256 only.
- The add-on's public form seals each request with that public key (libsodium
  sealed box) before saving it, so the web host only ever holds data it can't
  read.
- OpenBooks only ever reaches out: it lists, downloads and opens the sealed
  requests with the private key (kept here, protected by Windows), stores them,
  and then tells the site to delete them. Nothing connects in to this computer.
- Each request lands in the Website requests inbox. Import makes (or matches)
  the customer, a job with a ticket carrying the vehicle or device details,
  and a draft quote from the published price list.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from flask import current_app, flash, redirect, render_template, request, send_file, url_for

from .database import (
    CompanySettings,
    Customer,
    Job,
    Quote,
    QuoteLineItem,
    Ticket,
    TicketType,
    WebRequest,
    WorkImage,
    get_company_settings,
    get_session,
    money,
    next_quote_number,
    next_ticket_number,
)
from .records import optional_int
from .version import __version__

ADDON_DIR = Path(__file__).resolve().parent / "web_addon"
ADDON_FILES = ("index.php", "api.php", "lib.php")
PHONE_FILES = ("index.php", "api.php", "app.js", "app.css", "sw.js", "manifest.json")
ADDON_FOLDER = "quote-request"
CHECK_EVERY = 10 * 60  # seconds, while OpenBooks is open
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
USER_AGENT = f"OpenBooks/{__version__} (website requests)"
STATUSES = ("New", "Imported", "Declined")

FOLDER_HTACCESS = """# OpenBooks website add-on
Options -Indexes
<FilesMatch "^(config|lib)\\.php$">
    Require all denied
</FilesMatch>
<IfModule mod_rewrite.c>
    RewriteEngine On
    RewriteCond %{HTTPS} !=on
    RewriteCond %{HTTP:X-Forwarded-Proto} !=https
    RewriteRule ^ https://%{HTTP_HOST}%{REQUEST_URI} [L,R=301]
</IfModule>
"""
DATA_HTACCESS = "Require all denied\nDeny from all\n"


class IntakeError(Exception):
    pass


# ---------------------------------------------------------------- keys and the add-on

def _protect(secret: str) -> str:
    from .mailer import protect

    return protect(secret)


def _unprotect(stored: str | None) -> str:
    from .mailer import MailError, unprotect

    try:
        return unprotect(stored)
    except MailError as error:
        raise IntakeError(
            "Windows couldn't unlock the website key on this computer. Make new keys in "
            "Settings > Website requests and upload the add-on again."
        ) from error


def keys_ready(company: CompanySettings | None) -> bool:
    return bool(company and company.intake_secret_key and company.intake_token and company.intake_public_key)


def make_keys(company: CompanySettings) -> None:
    from nacl.public import PrivateKey

    private = PrivateKey.generate()
    company.intake_secret_key = _protect(base64.b64encode(bytes(private)).decode("ascii"))
    company.intake_public_key = base64.b64encode(bytes(private.public_key)).decode("ascii")
    company.intake_token = _protect(secrets.token_urlsafe(32))
    company.intake_form_secret = secrets.token_hex(32)
    company.intake_error = None


def php_string(value: str | None) -> str:
    return "'" + (value or "").replace("\\", "\\\\").replace("'", "\\'") + "'"


def addon_config(company: CompanySettings) -> str:
    token = _unprotect(company.intake_token)
    notify = company.email_from or company.email or ""
    lines = [
        "<?php",
        "// Made by OpenBooks for this website. Keep it private: don't share or post it.",
        "// It holds no secrets that can open requests; OpenBooks keeps the private key.",
        "return [",
        f"    'business_name' => {php_string(company.company_name)},",
        f"    'phone' => {php_string(company.phone)},",
        f"    'public_key' => {php_string(company.intake_public_key)},",
        f"    'token_hash' => {php_string(hashlib.sha256(token.encode('utf-8')).hexdigest())},",
        f"    'form_secret' => {php_string(company.intake_form_secret)},",
        f"    'notify_email' => {php_string(notify)},",
        f"    'from_email' => {php_string(company.email_from or company.email)},",
        "    'data_dir' => __DIR__ . '/data',",
        "    'allow_http' => false,",
        "];",
        "",
    ]
    return "\n".join(lines)


ADDON_README = """OpenBooks website add-on: Request a quote
=========================================

Upload this whole "quote-request" folder into public_html on your website
(cPanel > File Manager > public_html > Upload, then Extract). The form is then at

    https://YOUR-DOMAIN/quote-request/

Link to that address from your site ("Request a quote").

- config.php was made by OpenBooks for you. If you make new keys in OpenBooks,
  download the add-on again and replace config.php.
- Requests are encrypted as soon as they arrive. Only your OpenBooks can open
  them, and it deletes them from the website once they are imported.
- The data folder must stay private; the .htaccess files take care of that.
- The phone app is at https://YOUR-DOMAIN/quote-request/phone/ . It does
  nothing until you turn it on and pair a phone in OpenBooks (Settings >
  Phone app). Its data is encrypted too: only your phones and OpenBooks can
  open it.
"""


def addon_files(company: CompanySettings) -> dict[str, bytes]:
    """The add-on's files, by their path inside the quote-request folder."""
    files = {name: (ADDON_DIR / name).read_bytes() for name in ADDON_FILES}
    files.update({f"phone/{name}": (ADDON_DIR / "phone" / name).read_bytes() for name in PHONE_FILES})
    files["config.php"] = addon_config(company).encode("utf-8")
    files[".htaccess"] = FOLDER_HTACCESS.encode("utf-8")
    files["data/.htaccess"] = DATA_HTACCESS.encode("utf-8")
    files["data/index.html"] = b""
    files["README.txt"] = ADDON_README.encode("utf-8")
    return files


def addon_zip(company: CompanySettings) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in addon_files(company).items():
            archive.writestr(f"{ADDON_FOLDER}/{name}", data)
    return buffer.getvalue()


# ---------------------------------------------------------------- the website's folder on this PC

def clean_site_folder(value: str | None) -> Path | None:
    """The folder you upload to your website (it holds the site's index page), or None."""
    value = (value or "").strip().strip('"').strip()
    if not value:
        return None
    folder = Path(value)
    if not folder.is_absolute() or not folder.is_dir():
        raise IntakeError(f"Can't find the folder {value}. Paste its full path, for example C:\\Websites\\MySite\\site.")
    if not any((folder / name).is_file() for name in ("index.html", "index.htm", "index.php")):
        raise IntakeError("That folder has no index.html, so it doesn't look like your website's folder. "
                          "Pick the folder whose files your upload sends to the website.")
    return folder


def copy_addon_to_folder(company: CompanySettings) -> int:
    """Put the current add-on in <website folder>/quote-request; returns how many files changed.
    Only the add-on's own files are written; anything else there is left alone."""
    folder = clean_site_folder(company.intake_site_folder)
    if folder is None:
        return 0
    target = folder / ADDON_FOLDER
    changed = 0
    for name, data in addon_files(company).items():
        path = target / name
        if path.is_file() and path.read_bytes() == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".openbooks-tmp")
        temp.write_bytes(data)
        temp.replace(path)
        changed += 1
    if changed:
        company.intake_folder_copied_at = datetime.now()  # when the add-on there last changed
    return changed


def refresh_site_folder(app) -> None:
    """At start-up (so after every update): keep the website folder's add-on current."""
    try:
        with app.app_context():
            with get_session() as session:
                company = session.get(CompanySettings, 1)
                if company and company.intake_site_folder and keys_ready(company):
                    copy_addon_to_folder(company)
    except Exception:  # a missing drive or folder must never stop OpenBooks starting
        pass


# ---------------------------------------------------------------- talking to the website

def clean_site_url(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if "://" not in value:
        value = "https://" + value
    parts = urllib.parse.urlsplit(value)
    path = parts.path
    if path.endswith(".php"):
        path = path.rsplit("/", 1)[0]
    if not path.rstrip("/"):
        path = "/" + ADDON_FOLDER
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path.rstrip("/") + "/", "", ""))


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost"})


def api(company: CompanySettings, action: str, method: str = "GET", ref: str | None = None,
        body: dict | None = None, timeout: float = 20.0, params: dict | None = None) -> dict:
    if not company.intake_url:
        raise IntakeError("Enter your website's add-on address first.")
    query = {"action": action}
    if ref:
        query["ref"] = ref
    query.update(params or {})
    url = company.intake_url + "api.php?" + urllib.parse.urlencode(query)
    if not _allowed(url):
        raise IntakeError("The website address must start with https://.")
    data = json.dumps(body).encode("utf-8") if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-OpenBooks-Token": _unprotect(company.intake_token),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise IntakeError("The website doesn't recognise this OpenBooks. Download the add-on from this page and upload it again.") from error
        if error.code == 404:
            raise IntakeError("No add-on found at that address. Check the address, and that the quote-request folder is uploaded.") from error
        if error.code == 429:
            raise IntakeError("The website is refusing for a while after too many failed tries. Try again in an hour.") from error
        raise IntakeError(f"The website answered with an error ({error.code}).") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise IntakeError("Couldn't reach the website. Check the internet connection and the address.") from error
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise IntakeError("The website answered, but not like the OpenBooks add-on. Check the address.") from error


def test_connection(company: CompanySettings) -> str:
    info = api(company, "ping")
    if info.get("public_key") != company.intake_public_key:
        raise IntakeError("The add-on on the website was made with different keys. Download it from this page and upload it again.")
    if not info.get("sodium"):
        raise IntakeError("The website's PHP is missing the sodium extension. In cPanel, choose a PHP version of 7.2 or newer.")
    if not info.get("writable"):
        raise IntakeError("The add-on can't save requests. In cPanel File Manager, make the quote-request/data folder writable (755).")
    waiting = info.get("waiting", 0)
    return f"Connected. The add-on is working (PHP {info.get('php')}). {waiting} request{'s' if waiting != 1 else ''} waiting."


def _save_photo(photo: dict) -> dict | None:
    extension = PHOTO_TYPES.get(photo.get("type"))
    try:
        data = base64.b64decode(photo.get("data") or "", validate=True)
    except ValueError:
        return None
    if not extension or not data:
        return None
    signatures = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF")
    if not data.startswith(signatures):
        return None
    folder = Path(current_app.config["UPLOADS_DIR"]) / "web_requests"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex}{extension}"
    (folder / name).write_bytes(data)
    return {"file": f"uploads/web_requests/{name}", "name": str(photo.get("name") or "")[:120]}


def _parse_time(value) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone().replace(tzinfo=None)
    return stamp


def summary_for(payload: dict) -> str:
    services = [s.get("name", "") for s in payload.get("services") or [] if s.get("name")]
    if services:
        return ", ".join(services)[:240]
    first = (payload.get("description") or "").strip().splitlines()
    return (first[0] if first else "Quote request")[:240]


def fetch_requests(session, company: CompanySettings) -> int:
    """Download, open and store waiting requests; returns how many are new."""
    from nacl.exceptions import CryptoError
    from nacl.public import PrivateKey, SealedBox

    if not keys_ready(company):
        raise IntakeError("Set up website requests first.")
    box = SealedBox(PrivateKey(base64.b64decode(_unprotect(company.intake_secret_key))))
    listing = api(company, "list").get("requests") or []
    added, unreadable = 0, 0
    for item in listing:
        ref = str(item.get("ref") or "")
        if not re.fullmatch(r"\d{6}-[0-9A-F]{6}", ref):
            continue
        if session.query(WebRequest).filter(WebRequest.ref == ref).first() is None:
            sealed = api(company, "get", ref=ref).get("sealed") or ""
            try:
                payload = json.loads(box.decrypt(base64.b64decode(sealed)).decode("utf-8"))
            except (CryptoError, ValueError):
                unreadable += 1  # made with other keys; leave it on the site
                continue
            photos = [saved for saved in (_save_photo(p) for p in payload.pop("photos", []) or []) if saved]
            payload["photo_files"] = photos
            session.add(WebRequest(
                ref=ref,
                received_at=_parse_time(payload.get("received_at")),
                fetched_at=datetime.now(),
                status="New",
                name=str(payload.get("name") or "Website visitor")[:160],
                phone=(str(payload.get("phone") or "")[:40] or None),
                email=(str(payload.get("email") or "")[:160] or None),
                summary=summary_for(payload),
                data=json.dumps(payload),
            ))
            session.commit()  # safely stored here before it is removed from the site
            added += 1
        api(company, "delete", method="POST", ref=ref)
    company.intake_checked_at = datetime.now()
    company.intake_error = (
        f"{unreadable} request{'s' if unreadable != 1 else ''} on the website were made for other keys and can't be opened."
        if unreadable else None
    )
    session.commit()
    return added


# ---------------------------------------------------------------- price list

def price_list(company: CompanySettings | None) -> list[dict]:
    try:
        rows = json.loads(company.intake_prices or "[]") if company else []
    except ValueError:
        rows = []
    return [r for r in rows if isinstance(r, dict) and r.get("name")]


def price_types(session) -> list[str]:
    names = [t.name for t in session.query(TicketType).order_by(TicketType.name.asc()).all()]
    return names or ["Automotive", "General", "IT"]


def publish_prices(session, company: CompanySettings) -> int:
    body = {"types": price_types(session), "services": price_list(company), "note": company.intake_price_note or ""}
    result = api(company, "prices", method="POST", body=body)
    company.intake_published_at = datetime.now()
    return int(result.get("saved", 0))


# ---------------------------------------------------------------- import

def payload_of(web_request: WebRequest) -> dict:
    try:
        return json.loads(web_request.data or "{}")
    except ValueError:
        return {}


def _digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")[-10:]


def matching_customers(session, web_request: WebRequest) -> list[Customer]:
    found = []
    email = (web_request.email or "").strip().lower()
    phone = _digits(web_request.phone)
    for customer in session.query(Customer).order_by(Customer.name.asc()).all():
        if (email and (customer.email or "").strip().lower() == email) or (len(phone) >= 7 and _digits(customer.phone) == phone):
            found.append(customer)
        elif web_request.name and customer.name.strip().lower() == web_request.name.strip().lower():
            found.append(customer)
    return found


def _amount(value) -> Decimal:
    try:
        return money(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def request_description(payload: dict) -> str:
    parts = []
    if payload.get("description"):
        parts.append(payload["description"].strip())
    services = payload.get("services") or []
    if services:
        parts.append("Asked about: " + "; ".join(f"{s.get('name')} (from ${_amount(s.get('price')):,.2f})" for s in services))
        parts.append(f"Website estimate: from ${_amount(payload.get('estimate')):,.2f}")
    if payload.get("contact_time"):
        parts.append(f"Best time to reach: {payload['contact_time']}")
    parts.append(f"From website request {payload.get('ref', '')}")
    return "\n\n".join(parts)


def import_request(session, web_request: WebRequest, customer_choice: str, make_quote: bool) -> None:
    payload = payload_of(web_request)
    customer = session.get(Customer, optional_int(customer_choice) or 0) if customer_choice != "new" else None
    fields = {
        "phone": payload.get("phone"), "email": payload.get("email"), "address_line_1": payload.get("address"),
        "city": payload.get("city"), "state": payload.get("state"), "postal_code": payload.get("postal_code"),
    }
    if customer is None:
        customer = Customer(name=web_request.name, **{k: (v or None) for k, v in fields.items()})
        session.add(customer)
        session.flush()
    else:  # only fill what's missing; never overwrite what you already have
        for key, value in fields.items():
            if value and not getattr(customer, key):
                setattr(customer, key, value)

    subject = (web_request.summary or "Quote request")[:140]
    description = request_description(payload)
    estimate = _amount(payload.get("estimate"))
    wanted = (payload.get("type") or "").strip().lower()
    ticket_type = next((t for t in session.query(TicketType).all() if t.name.strip().lower() == wanted), None) if wanted else None

    job = Job(customer_id=customer.id, name=subject, description=description, status="Planned",
              estimated_amount=estimate, actual_cost=0)
    session.add(job)
    session.flush()
    ticket = Ticket(
        ticket_number=next_ticket_number(session, ticket_type),
        ticket_type=ticket_type.name if ticket_type else "General",
        ticket_type_id=ticket_type.id if ticket_type else None,
        status="Open",
        priority="Normal",
        subject=subject[:160],
        customer_id=customer.id,
        job_id=job.id,
        requested_by=customer.name,
        contact_phone=payload.get("phone") or customer.phone,
        opened_date=date.today(),
        description=description,
        vehicle_year=payload.get("vehicle_year") or None,
        vehicle_make=payload.get("vehicle_make") or None,
        vehicle_model=payload.get("vehicle_model") or None,
        vehicle_vin=payload.get("vehicle_vin") or None,
        vehicle_mileage=payload.get("vehicle_mileage") or None,
        it_device_type=payload.get("device_type") or None,
        it_system=payload.get("device_system") or None,
    )
    session.add(ticket)
    session.flush()

    quote = None
    if make_quote:
        company = get_company_settings(session)
        today = date.today()
        quote = Quote(customer_id=customer.id, job_id=job.id, quote_number=next_quote_number(session),
                      issue_date=today, valid_until=today + timedelta(days=30), status="Draft",
                      tax_rate=company.default_tax_rate or 0, notes=f"Based on your website request {web_request.ref}.")
        services = payload.get("services") or []
        for service in services:
            quote.line_items.append(QuoteLineItem(description=str(service.get("name") or "Service")[:200],
                                                  quantity=Decimal("1"), unit_price=_amount(service.get("price"))))
        if not services:
            quote.line_items.append(QuoteLineItem(description=subject[:200], quantity=Decimal("1"), unit_price=Decimal("0.00")))
        for photo in payload.get("photo_files") or []:
            quote.images.append(WorkImage(filename=photo["file"], original_filename=photo.get("name"), caption="From the customer"))
        session.add(quote)
        job.status = "Quoted"
        session.flush()

    web_request.status = "Imported"
    web_request.customer_id = customer.id
    web_request.job_id = job.id
    web_request.ticket_id = ticket.id
    web_request.quote_id = quote.id if quote else None
    web_request.handled_at = datetime.now()


# ---------------------------------------------------------------- background check

_started = {"thread": False}


def start_background_fetch(app) -> None:
    """Every few minutes while the installed app is open, collect new requests."""
    from .updater import is_installed_app

    if _started["thread"] or not is_installed_app():
        return
    _started["thread"] = True

    def loop():
        time.sleep(45)
        while True:
            try:
                with app.app_context():
                    with get_session() as session:
                        company = session.get(CompanySettings, 1)
                        if company and company.intake_auto and keys_ready(company) and company.intake_url:
                            try:
                                fetch_requests(session, company)
                            except IntakeError as error:
                                company.intake_error = str(error)[:300]
                                company.intake_checked_at = datetime.now()
            except Exception:  # never let a bad check stop the app
                pass
            time.sleep(CHECK_EVERY)

    threading.Thread(target=loop, name="website-requests", daemon=True).start()


# ---------------------------------------------------------------- routes

def register_web_intake_routes(app) -> None:
    @app.context_processor
    def inject_web_requests():
        try:
            with get_session() as session:
                return {"web_request_count": session.query(WebRequest).filter(WebRequest.status == "New").count()}
        except Exception:
            return {"web_request_count": 0}

    @app.get("/settings/website")
    def website_settings():
        with get_session() as session:
            company = get_company_settings(session)
            rows = price_list(company)
            return render_template(
                "website_settings.html",
                company=company,
                ready=keys_ready(company),
                prices=rows,
                blank_rows=max(3, 8 - len(rows)) if len(rows) < 8 else 2,
                types=price_types(session),
                active_section="website",
            )

    @app.post("/settings/website/keys")
    def website_keys():
        with get_session() as session:
            company = get_company_settings(session)
            replacing = keys_ready(company)
            if replacing and request.form.get("confirm") != "replace":
                flash("Tick the box to confirm. New keys stop the add-on now on your website until you upload the new one.")
                return redirect(url_for("website_settings"))
            if replacing and company.intake_url:
                try:
                    fetch_requests(session, company)  # collect what the old keys can still open
                except IntakeError:
                    pass
            make_keys(company)
            copied = False
            if company.intake_site_folder:
                try:
                    copy_addon_to_folder(company)
                    copied = True
                except IntakeError:
                    pass
        if copied:
            flash("Keys made, and the add-on is in your website folder. Run your website upload to put it live.")
        else:
            flash("Keys made. Next, download the website add-on and upload it to your site." if not replacing
                  else "New keys made. Download the add-on again and replace the quote-request folder on your website.")
        return redirect(url_for("website_settings"))

    @app.get("/settings/website/addon.zip")
    def website_addon():
        with get_session() as session:
            company = get_company_settings(session)
            if not keys_ready(company):
                flash("Make the keys first.")
                return redirect(url_for("website_settings"))
            try:
                data = addon_zip(company)
            except IntakeError as error:
                flash(str(error))
                return redirect(url_for("website_settings"))
        return send_file(io.BytesIO(data), mimetype="application/zip", as_attachment=True,
                         download_name="openbooks-quote-request.zip")

    @app.post("/settings/website")
    def save_website_settings():
        action = request.form.get("action", "save")
        with get_session() as session:
            company = get_company_settings(session)
            company.intake_url = clean_site_url(request.form.get("intake_url"))
            company.intake_auto = request.form.get("intake_auto") == "yes"
            if company.intake_url and not _allowed(company.intake_url):
                flash("The website address must start with https://.")
                return redirect(url_for("website_settings"))
            if action == "test":
                try:
                    flash(test_connection(company))
                except IntakeError as error:
                    flash(str(error))
            else:
                flash("Website settings saved.")
        return redirect(url_for("website_settings"))

    @app.post("/settings/website/folder")
    def save_website_folder():
        with get_session() as session:
            company = get_company_settings(session)
            value = (request.form.get("intake_site_folder") or "").strip()
            try:
                folder = clean_site_folder(value)
            except IntakeError as error:
                flash(str(error))
                return redirect(url_for("website_settings") + "#folder")
            company.intake_site_folder = str(folder) if folder else None
            if folder is None:
                company.intake_folder_copied_at = None
                flash("OpenBooks won't copy the add-on into a website folder any more.")
            elif not keys_ready(company):
                flash("Folder saved. Make the keys, and OpenBooks will put the add-on in it.")
            else:
                changed = copy_addon_to_folder(company)
                flash((f"The add-on is in {folder / ADDON_FOLDER} ({changed} file{'s' if changed != 1 else ''} updated). "
                       if changed else f"The add-on in {folder / ADDON_FOLDER} is already up to date. ")
                      + "Run your website upload to put it live.")
        return redirect(url_for("website_settings") + "#folder")

    @app.post("/settings/website/prices")
    def save_website_prices():
        names = request.form.getlist("price_name")
        amounts = request.form.getlist("price_amount")
        kinds = request.form.getlist("price_type")
        notes = request.form.getlist("price_note")
        ids = request.form.getlist("price_id")
        with get_session() as session:
            company = get_company_settings(session)
            rows = []
            for i, name in enumerate(names):
                name = name.strip()
                if not name:
                    continue
                amount = _amount(amounts[i] if i < len(amounts) else "0")
                row_id = (ids[i] if i < len(ids) else "") or f"s{secrets.token_hex(4)}"
                rows.append({
                    "id": re.sub(r"[^A-Za-z0-9_-]", "", row_id)[:40] or f"s{secrets.token_hex(4)}",
                    "name": name[:120],
                    "price": f"{max(amount, Decimal('0.00')):.2f}",
                    "type": (kinds[i] if i < len(kinds) else "")[:60],
                    "note": (notes[i] if i < len(notes) else "").strip()[:200],
                })
            company.intake_prices = json.dumps(rows)
            company.intake_price_note = (request.form.get("price_note_all") or "").strip()[:300] or None
            if request.form.get("action") == "publish":
                try:
                    count = publish_prices(session, company)
                    flash(f"Price list saved and published to your website ({count} item{'s' if count != 1 else ''}).")
                except IntakeError as error:
                    flash(f"Price list saved here, but not published: {error}")
            else:
                flash("Price list saved. Publish it to show it on your website.")
        return redirect(url_for("website_settings") + "#prices")

    @app.get("/web-requests")
    def web_requests():
        show = request.args.get("show", "New")
        show = show if show in STATUSES else "New"
        with get_session() as session:
            company = get_company_settings(session)
            rows = (session.query(WebRequest).filter(WebRequest.status == show)
                    .order_by(WebRequest.received_at.desc(), WebRequest.id.desc()).all())
            counts = {s: session.query(WebRequest).filter(WebRequest.status == s).count() for s in STATUSES}
            return render_template("web_requests.html", rows=rows, show=show, counts=counts, company=company,
                                   ready=keys_ready(company) and bool(company.intake_url))

    @app.post("/web-requests/check")
    def check_web_requests():
        with get_session() as session:
            company = get_company_settings(session)
            try:
                added = fetch_requests(session, company)
                flash(f"{added} new request{'s' if added != 1 else ''} from your website." if added else "No new requests on your website.")
                if company.intake_error:
                    flash(company.intake_error)
            except IntakeError as error:
                company.intake_error = str(error)[:300]
                company.intake_checked_at = datetime.now()
                flash(str(error))
        return redirect(url_for("web_requests"))

    @app.get("/web-requests/<int:request_id>")
    def web_request_detail(request_id: int):
        with get_session() as session:
            web_request = session.get(WebRequest, request_id)
            if web_request is None:
                return redirect(url_for("web_requests"))
            return render_template("web_request.html", item=web_request, payload=payload_of(web_request),
                                   matches=matching_customers(session, web_request),
                                   customers=session.query(Customer).order_by(Customer.name.asc()).all(),
                                   amount=_amount)

    @app.post("/web-requests/<int:request_id>/import")
    def import_web_request(request_id: int):
        with get_session() as session:
            web_request = session.get(WebRequest, request_id)
            if web_request is None:
                return redirect(url_for("web_requests"))
            if web_request.status == "Imported":
                flash("This request was already imported.")
                return redirect(url_for("web_request_detail", request_id=request_id))
            choice = request.form.get("customer") or "new"
            if choice == "pick":
                choice = request.form.get("customer_pick") or "new"
            import_request(session, web_request, choice, request.form.get("make_quote") == "yes")
            quote_id, job_id = web_request.quote_id, web_request.job_id
        flash("Imported. The customer, a job with its ticket" + (" and a draft quote are ready. Check the quote, then send it." if quote_id else " are ready."))
        return redirect(url_for("edit_quote", quote_id=quote_id) if quote_id else url_for("edit_job", job_id=job_id))

    @app.post("/web-requests/<int:request_id>/decline")
    def decline_web_request(request_id: int):
        with get_session() as session:
            web_request = session.get(WebRequest, request_id)
            if web_request is not None and web_request.status == "New":
                web_request.status = "Declined"
                web_request.handled_at = datetime.now()
        flash("Request moved to Declined. You can still open it there.")
        return redirect(url_for("web_requests"))

    @app.post("/web-requests/<int:request_id>/reopen")
    def reopen_web_request(request_id: int):
        with get_session() as session:
            web_request = session.get(WebRequest, request_id)
            if web_request is not None and web_request.status == "Declined":
                web_request.status = "New"
                web_request.handled_at = None
        return redirect(url_for("web_request_detail", request_id=request_id))
