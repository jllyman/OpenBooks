"""The phone app: look up customers and work, and make customers, quotes and
invoices on a phone, through the website add-on.

How it stays private:
- Everything that goes to the website is encrypted here or on the phone first
  (AES-256-GCM). The web host only ever stores data it can't read.
- Each phone is paired once by scanning a QR code. The code carries a one-time
  secret in the part of the link browsers never send to a server (after #), so
  the website never sees it. The phone makes its own key; this PC has one too
  (P-256). Together they make a key only that phone and this PC know.
- The phone keeps its key locked with a PIN. A lost phone is cut off here
  (Revoke): it can no longer reach the website, and new data isn't made for it.
- OpenBooks publishes an encrypted copy of what the phone can look up, and
  collects what the phones made. Nothing on the internet connects to this PC.
- Each phone gets blocks of quote and invoice numbers set aside, so it can give
  the customer the real number on the spot. OpenBooks skips those numbers.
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
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import flash, jsonify, redirect, render_template, request, url_for

from .database import (
    CompanySettings,
    Customer,
    Invoice,
    InvoiceLineItem,
    Job,
    NumberBlock,
    PhoneDevice,
    PhoneItem,
    Quote,
    QuoteLineItem,
    Ticket,
    get_company_settings,
    get_session,
    invoice_balance,
    invoice_status,
    line_subtotal,
    money,
    next_invoice_number,
    next_quote_number,
    number_taken,
    sales_tax,
)
from .web_intake import IntakeError, _protect, _unprotect, api, keys_ready

SALT = b"OpenBooks phone v1"
PAIR_MINUTES = 15
BLOCK_SIZE = 10
TOP_UP_BELOW = 5
SYNC_EVERY = 3 * 60  # seconds, while OpenBooks is open
REPUBLISH_AFTER = timedelta(hours=6)
RECENT_DAYS = 365
CLOSED_JOB = {"Done", "Cancelled"}
CLOSED_TICKET = {"Resolved", "Closed", "Cancelled"}
PREFIXES = {"quote": "Q-", "invoice": "INV-"}
HEX16 = re.compile(r"[0-9a-f]{16}")
HEX32 = re.compile(r"[0-9a-f]{32}")

_lock = threading.Lock()


class PhoneError(Exception):
    pass


# ---------------------------------------------------------------- crypto

def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str | None) -> bytes:
    try:
        return base64.b64decode(text or "", validate=True)
    except ValueError as error:
        raise PhoneError("Bad data from the website.") from error


def hkdf(material: bytes, info: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=SALT, info=info.encode("utf-8")).derive(material)


def seal(key: bytes, plain: bytes, aad: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, aad.encode("utf-8"))


def unseal(key: bytes, sealed: bytes, aad: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(sealed) < 29:
        raise PhoneError("Bad data from the website.")
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], aad.encode("utf-8"))
    except InvalidTag as error:
        raise PhoneError("Data from the website didn't pass the lock check.") from error


def ensure_pc_key(company: CompanySettings) -> None:
    if company.phone_secret_key and company.phone_public_key:
        return
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    der = private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    company.phone_secret_key = _protect(b64e(der))
    company.phone_public_key = b64e(private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


def device_key(company: CompanySettings, device: PhoneDevice) -> bytes:
    """The key only this PC and that phone can make (ECDH, then HKDF)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        private = serialization.load_der_private_key(b64d(_unprotect(company.phone_secret_key)), password=None)
        public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64d(device.public_key))
    except IntakeError as error:
        raise PhoneError(str(error)) from error
    except ValueError as error:
        raise PhoneError(f"The key for {device.name} isn't valid. Revoke it and pair the phone again.") from error
    return hkdf(private.exchange(ec.ECDH(), public), "device:" + device.device_id)


def pair_key(secret: bytes, pair_id: str) -> bytes:
    return hkdf(secret, "pair:" + pair_id)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- setup state

def site_ready(company: CompanySettings | None) -> bool:
    return bool(company and keys_ready(company) and company.intake_url)


def phone_url(company: CompanySettings) -> str:
    return (company.intake_url or "") + "phone/"


def active_devices(session) -> list[PhoneDevice]:
    return session.query(PhoneDevice).filter(PhoneDevice.revoked_at.is_(None)).order_by(PhoneDevice.paired_at).all()


def check_addon(company: CompanySettings) -> None:
    try:
        info = api(company, "ping")
    except IntakeError as error:
        raise PhoneError(str(error)) from error
    if info.get("public_key") != company.intake_public_key:
        raise PhoneError("The add-on on your website was made with other keys. Download it again from Settings > Website requests.")
    if not info.get("phone"):
        raise PhoneError("The add-on on your website is an older one without the phone app. Download it again from "
                         "Settings > Website requests and replace the quote-request folder.")


def call(company: CompanySettings, action: str, **kwargs) -> dict:
    try:
        return api(company, action, **kwargs)
    except IntakeError as error:
        raise PhoneError(str(error)) from error


def push_devices(session, company: CompanySettings) -> None:
    devices = [{"id": d.device_id, "token_hash": d.token_hash} for d in active_devices(session)]
    call(company, "phone_devices", method="POST", body={"enabled": bool(company.phone_enabled), "devices": devices})


# ---------------------------------------------------------------- pairing

def start_pairing(session, company: CompanySettings) -> str:
    """Put a one-time, encrypted pairing offer on the website; returns the link to scan."""
    if not site_ready(company):
        raise PhoneError("Connect your website first (Settings > Website requests).")
    check_addon(company)
    ensure_pc_key(company)
    pair_id, device_id = secrets.token_hex(8), secrets.token_hex(8)
    secret, token = secrets.token_bytes(32), secrets.token_urlsafe(32)
    expires = datetime.now() + timedelta(minutes=PAIR_MINUTES)
    offer = {
        "v": 1,
        "device_id": device_id,
        "token": token,
        "pc_key": company.phone_public_key,
        "company": company.company_name or "OpenBooks",
        "expires": expires.isoformat(timespec="seconds"),
    }
    sealed = seal(pair_key(secret, pair_id), json.dumps(offer).encode("utf-8"), "offer:" + pair_id)
    call(company, "pair_offer", method="POST", params={"pair": pair_id},
         body={"offer": b64e(sealed), "minutes": PAIR_MINUTES})
    company.phone_pair_id = pair_id
    company.phone_pair_secret = _protect(base64.urlsafe_b64encode(secret).decode("ascii").rstrip("="))
    company.phone_pair_token = _protect(token)
    company.phone_pair_device = device_id
    company.phone_pair_expires = expires
    return pairing_link(company)


def pairing_link(company: CompanySettings) -> str | None:
    if not company.phone_pair_id or not company.phone_pair_secret:
        return None
    return f"{phone_url(company)}#pair={company.phone_pair_id}.{_unprotect(company.phone_pair_secret)}"


def clear_pairing(company: CompanySettings, tell_site: bool = True) -> None:
    if tell_site and company.phone_pair_id:
        try:
            call(company, "pair_delete", method="POST", params={"pair": company.phone_pair_id})
        except PhoneError:
            pass
    company.phone_pair_id = company.phone_pair_secret = company.phone_pair_token = None
    company.phone_pair_device = company.phone_pair_expires = None


def check_pairing(session, company: CompanySettings) -> dict:
    """Has the phone answered? If so, add it."""
    if not company.phone_pair_id:
        return {"state": "none"}
    if company.phone_pair_expires and company.phone_pair_expires < datetime.now():
        clear_pairing(company)
        return {"state": "expired"}
    answer = call(company, "pair_answer", params={"pair": company.phone_pair_id}).get("answer")
    if not answer:
        return {"state": "waiting"}
    pad = "=" * (-len(_unprotect(company.phone_pair_secret)) % 4)
    secret = base64.urlsafe_b64decode(_unprotect(company.phone_pair_secret) + pad)
    try:
        reply = json.loads(unseal(pair_key(secret, company.phone_pair_id), b64d(answer), "answer:" + company.phone_pair_id))
        public = str(reply["public_key"])
        name = re.sub(r"[\x00-\x1f]", "", str(reply.get("name") or "Phone")).strip()[:80] or "Phone"
        from cryptography.hazmat.primitives.asymmetric import ec

        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64d(public))
    except (PhoneError, KeyError, ValueError, TypeError):
        clear_pairing(company)
        return {"state": "failed"}
    device = PhoneDevice(device_id=company.phone_pair_device, name=name, public_key=public,
                         token_hash=token_hash(_unprotect(company.phone_pair_token)), paired_at=datetime.now())
    session.add(device)
    session.flush()
    ensure_numbers(session, device)
    clear_pairing(company)
    session.flush()
    push_devices(session, company)
    publish_snapshot(session, company, force=True)
    return {"state": "paired", "name": name}


# ---------------------------------------------------------------- reserved numbers

def _number(prefix: str, value: int) -> str:
    return f"{prefix}{value:04d}"


def _used_numbers(session, kind: str) -> set[str]:
    column = Quote.quote_number if kind == "quote" else Invoice.invoice_number
    return {value for (value,) in session.query(column).filter(column.like(PREFIXES[kind] + "%")).all()}


def free_numbers(session, device: PhoneDevice, kind: str, used: set[str] | None = None) -> list[str]:
    used = _used_numbers(session, kind) if used is None else used
    found = []
    for block in device.number_blocks:
        if block.kind != kind:
            continue
        for value in range(block.start, block.end + 1):
            number = _number(block.prefix, value)
            if number not in used:
                found.append(number)
    return found


def ensure_numbers(session, device: PhoneDevice) -> None:
    """Keep each phone at least a few unused numbers ahead."""
    for kind, prefix in PREFIXES.items():
        if len(free_numbers(session, device, kind)) >= TOP_UP_BELOW:
            continue
        upcoming = next_quote_number(session) if kind == "quote" else next_invoice_number(session)
        start = int(upcoming[len(prefix):])
        block = NumberBlock(kind=kind, prefix=prefix, start=start, end=start + BLOCK_SIZE - 1, created_at=datetime.now())
        device.number_blocks.append(block)
        session.flush()


def device_owns_number(device: PhoneDevice, kind: str, number: str) -> bool:
    for block in device.number_blocks:
        if block.kind == kind and number.startswith(block.prefix):
            suffix = number[len(block.prefix):]
            if suffix.isdigit() and len(suffix) >= 4 and block.start <= int(suffix) <= block.end:
                return True
    return False


# ---------------------------------------------------------------- the copy the phones read

def _d(value) -> str | None:
    return value.isoformat() if value else None


def _m(value) -> str:
    return f"{money(value):.2f}"


def _lines(document) -> list:
    return [[item.description, _m(item.quantity), _m(item.unit_price)] for item in document.line_items]


def build_snapshot(session, today: date | None = None) -> dict:
    today = today or date.today()
    since = today - timedelta(days=RECENT_DAYS)
    company = get_company_settings(session)
    customers = session.query(Customer).order_by(Customer.name.asc()).all()

    jobs = [j for j in session.query(Job).order_by(Job.id.desc()).all() if (j.status or "") not in CLOSED_JOB]
    tickets = [t for t in session.query(Ticket).order_by(Ticket.id.desc()).all() if (t.status or "") not in CLOSED_TICKET]

    quotes = []
    for q in session.query(Quote).order_by(Quote.issue_date.desc(), Quote.id.desc()).all():
        if (q.issue_date and q.issue_date >= since) or q.status in {"Draft", "Sent"}:
            subtotal, tax = line_subtotal(q), sales_tax(q)
            quotes.append({"id": q.id, "number": q.quote_number, "customer_id": q.customer_id, "job_id": q.job_id,
                           "date": _d(q.issue_date), "valid_until": _d(q.valid_until), "status": q.status,
                           "tax_rate": f"{Decimal(str(q.tax_rate or 0)):.3f}", "subtotal": _m(subtotal),
                           "tax": _m(tax), "total": _m(subtotal + tax), "notes": q.notes or "", "lines": _lines(q)})

    invoices = []
    for i in session.query(Invoice).order_by(Invoice.issue_date.desc(), Invoice.id.desc()).all():
        balance = invoice_balance(i)
        if (i.issue_date and i.issue_date >= since) or balance > 0 or i.status == "Draft":
            subtotal, tax = line_subtotal(i), sales_tax(i)
            invoices.append({"id": i.id, "number": i.invoice_number, "customer_id": i.customer_id, "job_id": i.job_id,
                             "ticket_id": i.ticket_id, "date": _d(i.issue_date), "due": _d(i.due_date),
                             "status": invoice_status(i, today), "tax_rate": f"{Decimal(str(i.tax_rate or 0)):.3f}",
                             "subtotal": _m(subtotal), "tax": _m(tax), "total": _m(subtotal + tax),
                             "balance": _m(balance), "notes": i.notes or "", "lines": _lines(i)})

    def vehicle(t: Ticket) -> str:
        return " ".join(x for x in (t.vehicle_year, t.vehicle_make, t.vehicle_model) if x)

    def device(t: Ticket) -> str:
        return " ".join(x for x in (t.it_device_type, t.it_system) if x)

    return {
        "v": 1,
        "company": {"name": company.company_name or "OpenBooks", "phone": company.phone or "",
                    "email": company.email or "", "tax_rate": f"{Decimal(str(company.default_tax_rate or 0)):.3f}",
                    "payment_days": company.default_payment_days or 30},
        "customers": [{"id": c.id, "name": c.name, "phone": c.phone or "", "email": c.email or "",
                       "address_line_1": c.address_line_1 or "", "address_line_2": c.address_line_2 or "",
                       "city": c.city or "", "state": c.state or "", "postal_code": c.postal_code or "",
                       "notes": c.notes or ""} for c in customers],
        "jobs": [{"id": j.id, "name": j.name, "customer_id": j.customer_id, "status": j.status,
                  "due": _d(j.due_date)} for j in jobs],
        "tickets": [{"id": t.id, "number": t.ticket_number, "subject": t.subject, "customer_id": t.customer_id,
                     "job_id": t.job_id, "status": t.status, "priority": t.priority, "type": t.ticket_type,
                     "assigned_to": t.assigned_to or "", "opened": _d(t.opened_date), "due": _d(t.due_date),
                     "vehicle": vehicle(t), "vin": t.vehicle_vin or "", "device": device(t),
                     "description": (t.description or "")[:2000]} for t in tickets],
        "quotes": quotes,
        "invoices": invoices,
    }


def device_extras(session, device: PhoneDevice) -> dict:
    recent = (session.query(PhoneItem).filter(PhoneItem.device_id == device.id)
              .order_by(PhoneItem.id.desc()).limit(60).all())
    return {
        "name": device.name,
        "numbers": {kind: free_numbers(session, device, kind) for kind in PREFIXES},
        "received": [{"id": p.item_id, "status": p.status, "message": p.message or "", "number": p.number or "",
                      "kind": p.kind} for p in recent],
    }


def publish_snapshot(session, company: CompanySettings, force: bool = False) -> bool:
    """Encrypt and upload the phones' copy if anything changed. True when uploaded."""
    devices = active_devices(session)
    if not company.phone_enabled or not devices:
        return False
    ensure_pc_key(company)
    for device in devices:
        ensure_numbers(session, device)
    data = build_snapshot(session)
    extras = {d.device_id: device_extras(session, d) for d in devices}
    fingerprint = hashlib.sha256(json.dumps([data, extras], sort_keys=True).encode("utf-8")).hexdigest()
    fresh = company.phone_synced_at and datetime.now() - company.phone_synced_at < REPUBLISH_AFTER
    if not force and fresh and fingerprint == company.phone_snapshot_hash:
        return False

    data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    snapshot_id = secrets.token_hex(16)
    data_key = secrets.token_bytes(32)
    body = seal(data_key, json.dumps(data, separators=(",", ":")).encode("utf-8"), "snapshot:" + snapshot_id)
    keys = {}
    for device in devices:
        wrapped = dict(extras[device.device_id], dk=b64e(data_key))
        keys[device.device_id] = b64e(seal(device_key(company, device), json.dumps(wrapped).encode("utf-8"),
                                           "snapkey:" + snapshot_id))
    call(company, "phone_snapshot", method="POST", timeout=60,
         body={"id": snapshot_id, "created": data["generated_at"], "data": b64e(body), "keys": keys})
    company.phone_snapshot_hash = fingerprint
    company.phone_synced_at = datetime.now()
    return True


# ---------------------------------------------------------------- what the phones made

def _text(value, limit: int) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value or "")).strip()[:limit]


def _line(value, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", _text(value, limit))


def _amount(value, places: str = "0.01") -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal(places))
    except (InvalidOperation, ValueError):
        return Decimal("0").quantize(Decimal(places))


def _date(value, fallback: date) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return fallback


def _made_at(value) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone().replace(tzinfo=None) if stamp.tzinfo else stamp


class Wait(Exception):
    """Not ready yet (for example the new customer it uses hasn't arrived): try later."""


CUSTOMER_FIELDS = {"phone": 40, "email": 120, "address_line_1": 160, "address_line_2": 160, "city": 80,
                   "state": 40, "postal_code": 20}


def import_customer(session, data: dict) -> tuple[Customer, str]:
    name = _line(data.get("name"), 120)
    if not name:
        raise PhoneError("The customer had no name.")
    fields = {key: (_line(data.get(key), limit) or None) for key, limit in CUSTOMER_FIELDS.items()}
    notes = _text(data.get("notes"), 4000) or None
    existing = next((c for c in session.query(Customer).all() if c.name.strip().lower() == name.lower()), None)
    if existing is not None:
        for key, value in fields.items():
            if value and not getattr(existing, key):
                setattr(existing, key, value)
        if notes and not existing.notes:
            existing.notes = notes
        return existing, f"Matched the customer already named {existing.name}; filled in what was missing."
    customer = Customer(name=name, notes=notes, **fields)
    session.add(customer)
    session.flush()
    return customer, ""


def _customer_for(session, device: PhoneDevice, ref: dict) -> Customer:
    if not isinstance(ref, dict):
        raise PhoneError("No customer was chosen.")
    if ref.get("id") is not None:
        customer = session.get(Customer, int(ref["id"])) if str(ref["id"]).isdigit() else None
        if customer is None:
            raise PhoneError("The customer chosen on the phone isn't in OpenBooks any more.")
        return customer
    client_ref = _line(ref.get("ref"), 40)
    made = (session.query(PhoneItem).filter(PhoneItem.device_id == device.id, PhoneItem.client_ref == client_ref,
                                            PhoneItem.kind == "customer").first() if client_ref else None)
    if made is None:
        raise Wait()
    if made.customer_id is None:
        raise PhoneError("The new customer for this couldn't be added, so neither could this.")
    return session.get(Customer, made.customer_id)


def import_document(session, device: PhoneDevice, kind: str, data: dict) -> tuple[Quote | Invoice, str]:
    company = get_company_settings(session)
    customer = _customer_for(session, device, data.get("customer"))
    notes_out = []
    today = date.today()
    issue = _date(data.get("issue_date"), today)
    rate = _amount(data.get("tax_rate", company.default_tax_rate or 0), "0.001")
    rate = min(max(rate, Decimal("0")), Decimal("100"))

    job = session.get(Job, int(data["job_id"])) if str(data.get("job_id") or "").isdigit() else None
    if job is not None and job.customer_id != customer.id:
        notes_out.append("The job chosen was for another customer, so it wasn't linked.")
        job = None
    ticket = None
    if kind == "invoice" and str(data.get("ticket_id") or "").isdigit():
        ticket = session.get(Ticket, int(data["ticket_id"]))
        if ticket is not None and ticket.customer_id not in (None, customer.id):
            notes_out.append("The ticket chosen was for another customer, so it wasn't linked.")
            ticket = None
        if ticket is not None and job is None and ticket.job_id:
            job = ticket.job

    wanted = _line(data.get("number"), 40)
    if kind == "quote":
        taken = wanted and number_taken(session, Quote, Quote.quote_number, wanted)
    else:
        taken = wanted and number_taken(session, Invoice, Invoice.invoice_number, wanted)
    if wanted and not taken and device_owns_number(device, kind, wanted):
        number = wanted
    else:
        number = next_quote_number(session) if kind == "quote" else next_invoice_number(session)
        if wanted:
            notes_out.append(f"{wanted} couldn't be used, so it is {number}. Tell the customer the new number.")

    lines = []
    for row in (data.get("lines") or [])[:100]:
        if not isinstance(row, dict):
            continue
        description = _line(row.get("description"), 200)
        if not description:
            continue
        lines.append((description, _amount(row.get("quantity", 1)), _amount(row.get("unit_price", 0))))
    if not lines:
        raise PhoneError("It had no lines.")
    notes = _text(data.get("notes"), 4000) or None
    sent = bool(data.get("sent"))

    if kind == "quote":
        valid = _date(data.get("valid_until"), issue + timedelta(days=30))
        document = Quote(customer_id=customer.id, job_id=job.id if job else None, quote_number=number,
                         issue_date=issue, valid_until=valid, status="Sent" if sent else "Draft",
                         tax_rate=rate, notes=notes)
        for description, quantity, price in lines:
            document.line_items.append(QuoteLineItem(description=description, quantity=quantity, unit_price=price))
        if job is not None and job.status in {"Planned", "New", "Lead"}:
            job.status = "Quoted"
    else:
        due = _date(data.get("due_date"), issue + timedelta(days=company.default_payment_days or 30))
        quote = session.get(Quote, int(data["quote_id"])) if str(data.get("quote_id") or "").isdigit() else None
        document = Invoice(customer_id=customer.id, job_id=job.id if job else None,
                           ticket_id=ticket.id if ticket else None, invoice_number=number, issue_date=issue,
                           due_date=max(due, issue), status="Sent" if sent else "Draft", tax_rate=rate, notes=notes,
                           quote_id=quote.id if quote is not None and quote.customer_id == customer.id else None)
        for description, quantity, price in lines:
            document.line_items.append(InvoiceLineItem(description=description, quantity=quantity, unit_price=price))
    session.add(document)
    session.flush()
    return document, " ".join(notes_out)


def import_item(session, device: PhoneDevice, item_id: str, payload: dict) -> PhoneItem:
    kind = payload.get("kind")
    if kind not in {"customer", "quote", "invoice"} or payload.get("id") != item_id:
        raise PhoneError("Not something OpenBooks knows how to add.")
    record = PhoneItem(item_id=item_id, device_id=device.id, kind=kind, made_at=_made_at(payload.get("made_at")),
                       received_at=datetime.now(), client_ref=_line(payload.get("client_ref"), 40) or None,
                       status="Imported")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    # Every check that can fail runs before anything is added, so a failure leaves nothing half-made.
    try:
        if kind == "customer":
            customer, message = import_customer(session, data)
            record.customer_id, record.message = customer.id, message or None
        else:
            document, message = import_document(session, device, kind, data)
            record.customer_id = document.customer_id
            record.number = document.quote_number if kind == "quote" else document.invoice_number
            record.message = message or None
            if kind == "quote":
                record.quote_id = document.id
            else:
                record.invoice_id = document.id
    except PhoneError as error:
        record.status, record.message = "Failed", str(error)[:300]
        record.customer_id = record.quote_id = record.invoice_id = record.number = None
    session.add(record)
    device.last_item_at = datetime.now()
    session.flush()
    return record


def fetch_items(session, company: CompanySettings) -> list[PhoneItem]:
    """Collect, open and add what the phones made, then remove it from the website."""
    devices = {d.device_id: d for d in session.query(PhoneDevice).all()}
    listing = call(company, "phone_outbox").get("items") or []
    opened = []
    for entry in listing:
        device = devices.get(str(entry.get("device")))
        item_id = str(entry.get("id") or "")
        if device is None or not HEX32.fullmatch(item_id) or not HEX16.fullmatch(device.device_id):
            continue
        params = {"device": device.device_id, "item": item_id}
        if device.revoked_at is not None or session.query(PhoneItem).filter(PhoneItem.item_id == item_id).first():
            call(company, "phone_item_delete", method="POST", params=params)  # revoked, or already added
            continue
        box = call(company, "phone_item", params=params).get("box")
        try:
            payload = json.loads(unseal(device_key(company, device), b64d(box), "item:" + item_id))
        except (PhoneError, ValueError):
            continue  # can't be opened with this phone's key; leave it
        opened.append((_made_at(payload.get("made_at")) or datetime.max, device, item_id, payload))

    added = []
    for _, device, item_id, payload in sorted(opened, key=lambda row: row[0]):
        try:
            added.append(import_item(session, device, item_id, payload))
        except Wait:
            made = _made_at(payload.get("made_at"))
            if made is None or datetime.now() - made < timedelta(days=2):
                continue
            # the new customer it needed never arrived: give up with a reason the phone can show
            added.append(PhoneItem(item_id=item_id, device_id=device.id, kind=str(payload.get("kind"))[:20], made_at=made,
                                   received_at=datetime.now(), status="Failed",
                                   message="The new customer it was for never reached OpenBooks. Make it again."))
            session.add(added[-1])
        session.commit()  # safely stored here before it is removed from the website
        call(company, "phone_item_delete", method="POST", params={"device": device.device_id, "item": item_id})
    return added


# ---------------------------------------------------------------- sync, on and off

def sync(session, company: CompanySettings, force: bool = False) -> tuple[int, bool]:
    """Collect from the phones, then refresh their copy. Returns (items added, copy uploaded)."""
    if not _lock.acquire(timeout=60):
        raise PhoneError("Another sync is still running. Try again in a minute.")
    try:
        if not company.phone_enabled:
            raise PhoneError("The phone app is off.")
        if not site_ready(company):
            raise PhoneError("Connect your website first (Settings > Website requests).")
        push_devices(session, company)  # so a revoked phone is always shut out
        added = fetch_items(session, company)
        uploaded = publish_snapshot(session, company, force=force or bool(added))
        company.phone_error = None
        return len(added), uploaded
    except PhoneError as error:
        company.phone_error = str(error)[:300]
        raise
    finally:
        _lock.release()


def turn_on(session, company: CompanySettings) -> None:
    if not site_ready(company):
        raise PhoneError("Connect your website first (Settings > Website requests).")
    check_addon(company)
    ensure_pc_key(company)
    company.phone_enabled = True
    push_devices(session, company)
    if active_devices(session):
        sync(session, company, force=True)


def turn_off(session, company: CompanySettings) -> int:
    """Collect anything waiting, then remove the phones' copy and shut the door on the website."""
    added = 0
    if site_ready(company):
        try:
            added = len(fetch_items(session, company))
        except PhoneError:
            pass
    company.phone_enabled = False
    clear_pairing(company, tell_site=site_ready(company))
    if site_ready(company):
        call(company, "phone_off", method="POST")
    company.phone_snapshot_hash = None
    return added


def revoke(session, company: CompanySettings, device: PhoneDevice) -> None:
    device.revoked_at = datetime.now()
    session.flush()
    if site_ready(company):
        push_devices(session, company)  # its token stops working on the website now
        if company.phone_enabled:
            publish_snapshot(session, company, force=True)  # new data key, not made for that phone


# ---------------------------------------------------------------- background sync

_started = {"thread": False}


def start_background_sync(app) -> None:
    from .updater import is_installed_app

    if _started["thread"] or not is_installed_app():
        return
    _started["thread"] = True

    def loop():
        time.sleep(60)
        while True:
            try:
                with app.app_context():
                    with get_session() as session:
                        company = session.get(CompanySettings, 1)
                        if company and company.phone_enabled and site_ready(company) and active_devices(session):
                            try:
                                sync(session, company)
                            except PhoneError:
                                pass  # kept in company.phone_error for Settings
            except Exception:  # never let a bad sync stop the app
                pass
            time.sleep(SYNC_EVERY)

    threading.Thread(target=loop, name="phone-sync", daemon=True).start()


# ---------------------------------------------------------------- routes

def qr_svg(link: str) -> str:
    import segno

    buffer = io.BytesIO()
    segno.make(link, error="m").save(buffer, kind="svg", scale=6, border=3, xmldecl=False, svgns=True,
                                     dark="#111827", light="#ffffff")
    return buffer.getvalue().decode("utf-8")


def register_phone_routes(app) -> None:
    @app.get("/settings/phone")
    def phone_settings():
        with get_session() as session:
            company = get_company_settings(session)
            devices = session.query(PhoneDevice).order_by(PhoneDevice.revoked_at.isnot(None), PhoneDevice.paired_at).all()
            items = session.query(PhoneItem).order_by(PhoneItem.id.desc()).limit(40).all()
            used = {kind: _used_numbers(session, kind) for kind in PREFIXES}
            free = {d.id: {k: free_numbers(session, d, k, used[k]) for k in PREFIXES} for d in devices}
            pairing = None
            if company.phone_pair_id and company.phone_pair_expires and company.phone_pair_expires > datetime.now():
                try:
                    link = pairing_link(company)
                    pairing = {"link": link, "qr": qr_svg(link), "expires": company.phone_pair_expires}
                except IntakeError:
                    pairing = None
            return render_template("phone_settings.html", company=company, devices=devices, items=items, free=free,
                                   site_ready=site_ready(company), pairing=pairing,
                                   phone_link=phone_url(company) if company.intake_url else None,
                                   active_section="phone")

    @app.post("/settings/phone/toggle")
    def phone_toggle():
        with get_session() as session:
            company = get_company_settings(session)
            try:
                if request.form.get("enabled") == "yes":
                    turn_on(session, company)
                    flash("The phone app is on." + (" Your phones' copy is up to date." if active_devices(session)
                                                    else " Next, add a phone."))
                else:
                    added = turn_off(session, company)
                    flash("The phone app is off. Its copy of your data was removed from the website, and phones "
                          "can't send anything." + (f" {added} item(s) waiting were collected first." if added else ""))
            except PhoneError as error:
                company.phone_error = str(error)[:300]
                flash(str(error))
        return redirect(url_for("phone_settings"))

    @app.post("/settings/phone/pair")
    def phone_pair():
        with get_session() as session:
            company = get_company_settings(session)
            if not company.phone_enabled:
                flash("Turn the phone app on first.")
                return redirect(url_for("phone_settings"))
            try:
                start_pairing(session, company)
            except (PhoneError, IntakeError) as error:
                flash(str(error))
        return redirect(url_for("phone_settings") + "#pair")

    @app.post("/settings/phone/pair/cancel")
    def phone_pair_cancel():
        with get_session() as session:
            company = get_company_settings(session)
            clear_pairing(company, tell_site=site_ready(company))
        return redirect(url_for("phone_settings"))

    @app.get("/settings/phone/pair/status")
    def phone_pair_status():
        with get_session() as session:
            company = get_company_settings(session)
            try:
                result = check_pairing(session, company)
            except (PhoneError, IntakeError) as error:
                result = {"state": "error", "message": str(error)}
            if result["state"] == "paired":
                flash(f"{result['name']} is paired. It has your data now, and a block of quote and invoice numbers.")
            return jsonify(result)

    @app.post("/settings/phone/sync")
    def phone_sync_now():
        with get_session() as session:
            company = get_company_settings(session)
            try:
                added, uploaded = sync(session, company, force=True)
                flash(f"Synced. {added} new item{'s' if added != 1 else ''} from phones; phones have the latest copy.")
            except PhoneError as error:
                flash(str(error))
        return redirect(url_for("phone_settings"))

    @app.post("/settings/phone/<int:device_id>/revoke")
    def phone_revoke(device_id: int):
        with get_session() as session:
            company = get_company_settings(session)
            device = session.get(PhoneDevice, device_id)
            if device is None or device.revoked_at is not None:
                return redirect(url_for("phone_settings"))
            if request.form.get("confirm") != "yes":
                flash("Tick the box to confirm.")
                return redirect(url_for("phone_settings"))
            try:
                revoke(session, company, device)
                flash(f"{device.name} is cut off. It can't reach your website or open new data.")
            except PhoneError as error:
                flash(f"{device.name} is marked revoked here, but the website wasn't told yet: {error} "
                      "It will be told on the next sync.")
        return redirect(url_for("phone_settings"))
