"""The technician workflow, kept in one place per job.

  Start a job (customer + job + ticket in one form)
    -> quote it (one click makes a draft quote for the job)
    -> log the real work (labor, parts and notes, with photos, on the job or ticket)
    -> build the invoice (pick accepted quotes and unbilled work; nothing is billed twice)
    -> print the job summary (everything for the job on one page)

Line items on quotes and invoices can each carry a photo.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from flask import current_app, flash, g, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from .database import (
    WORK_ENTRY_KINDS,
    CompanySettings,
    Contractor,
    Customer,
    Department,
    Employee,
    Invoice,
    InvoiceLineItem,
    Job,
    Quote,
    QuoteLineItem,
    Ticket,
    TicketType,
    WorkEntry,
    WorkImage,
    get_company_settings,
    get_session,
    invoice_balance,
    invoice_counts,
    money,
    next_invoice_number,
    next_quote_number,
    next_ticket_number,
)
from .records import delete_upload, form_text, job_costs, optional_int, parse_date, safe_next, upload_in_use

IMAGE_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
BILLABLE_KINDS = {"Labor", "Part"}
OPEN_JOB_STATUSES = {"Planned", "Quoted"}


# ---------------------------------------------------------------- uploads

def save_image(uploaded_file) -> str | None:
    """Save one uploaded photo; returns its "uploads/..." name or None."""
    if not uploaded_file or not uploaded_file.filename:
        return None
    extension = Path(secure_filename(uploaded_file.filename)).suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        return None
    folder = Path(current_app.config["UPLOADS_DIR"]) / "work_images"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex}{extension}"
    uploaded_file.save(folder / name)
    return f"uploads/work_images/{name}"


def discard_upload(session, filename: str | None) -> None:
    """Delete an uploaded file once nothing points at it any more."""
    if filename:
        session.flush()
        delete_upload(filename, still_used=upload_in_use(session, filename))


# ---------------------------------------------------------------- line items

def apply_line_items(session, document, line_class) -> None:
    """Replace a quote's or invoice's lines from the form.

    Each row posts item_description / item_quantity / item_unit_price, a hidden
    item_image (the photo it already has, or empty to remove it) and an
    optional file input item_photo_<row number>.
    """
    descriptions = request.form.getlist("item_description")
    quantities = request.form.getlist("item_quantity")
    prices = request.form.getlist("item_unit_price")
    kept_images = request.form.getlist("item_image")
    old_images = {item.image_filename for item in document.line_items if item.image_filename}

    document.line_items.clear()
    for index, description in enumerate(descriptions):
        image = kept_images[index] if index < len(kept_images) else ""
        if image not in old_images:
            image = ""  # only photos this document already had can be kept
        uploaded = save_image(request.files.get(f"item_photo_{index}"))
        if not description.strip():
            if uploaded:
                delete_upload(uploaded)
            continue
        document.line_items.append(
            line_class(
                description=description.strip(),
                quantity=money(quantities[index] if index < len(quantities) else 1),
                unit_price=money(prices[index] if index < len(prices) else 0),
                image_filename=uploaded or image or None,
            )
        )
    session.flush()
    still_there = {item.image_filename for item in document.line_items}
    for filename in old_images - still_there:
        discard_upload(session, filename)


# ---------------------------------------------------------------- job helpers

def form_billable() -> bool:
    """The form sends billable=no always, plus billable=yes when ticked."""
    values = request.form.getlist("billable")
    return "yes" in values or not values


def to_decimal(value, default="0") -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else default))
    except InvalidOperation:
        return Decimal(default)


def unbilled(entry: WorkEntry) -> bool:
    """Not on an invoice yet (an invoice that was voided frees its work)."""
    return entry.invoice_id is None or (entry.invoice is not None and entry.invoice.status == "Void")


def job_stages(job: Job) -> list[dict]:
    """The steps of a job, for the progress bar at the top of the workspace."""
    quotes = [q for q in job.quotes if q.status not in {"Declined", "Expired"}]
    invoices = [i for i in job.invoices if invoice_counts(i)]
    work = list(job.work_entries)
    paid = bool(invoices) and all(invoice_balance(i) <= 0 for i in invoices)
    stages = [
        {"key": "customer", "label": "Customer", "done": True, "detail": job.customer.name},
        {"key": "quote", "label": "Quote", "done": any(q.status == "Accepted" for q in quotes),
         "detail": f"{len(quotes)} quote{'s' if len(quotes) != 1 else ''}" if quotes else "None yet"},
        {"key": "work", "label": "Work", "done": bool(work) and job.status in {"Done", "Waiting"} or (bool(work) and bool(invoices)),
         "detail": f"{len(work)} entr{'ies' if len(work) != 1 else 'y'}" if work else "Nothing logged"},
        {"key": "invoice", "label": "Invoice", "done": bool(invoices),
         "detail": ", ".join(i.invoice_number for i in invoices) if invoices else "Not billed"},
        {"key": "paid", "label": "Paid", "done": paid,
         "detail": "Paid in full" if paid else (f"${sum((invoice_balance(i) for i in invoices), Decimal('0')):,.2f} open" if invoices else "-")},
    ]
    for stage in stages:
        if not stage["done"]:
            stage["current"] = True
            break
    return stages


def next_step(job: Job) -> dict | None:
    """One suggestion for what to do next on this job."""
    to_bill = [e for e in job.work_entries if unbilled(e) and e.kind in BILLABLE_KINDS and e.billable]
    accepted = [q for q in job.quotes if q.status == "Accepted" and not quote_invoiced(q)]
    invoices = [i for i in job.invoices if invoice_counts(i)]
    owing = [i for i in invoices if invoice_balance(i) > 0]
    drafts = [i for i in job.invoices if i.status == "Draft"]
    if to_bill or accepted:
        amount = sum((e.amount for e in to_bill), Decimal("0.00"))
        parts = []
        if to_bill:
            parts.append(f"{len(to_bill)} unbilled work entr{'ies' if len(to_bill) != 1 else 'y'} (${amount:,.2f})")
        if accepted:
            parts.append(f"{len(accepted)} accepted quote{'s' if len(accepted) != 1 else ''}")
        return {"text": "Ready to bill: " + " and ".join(parts) + ".", "action": "invoice"}
    if drafts:
        return {"text": f"Draft invoice {drafts[0].invoice_number} is waiting. Check it and set it to Sent.", "action": "draft", "invoice": drafts[0]}
    if owing:
        return {"text": f"{owing[0].invoice_number} has ${invoice_balance(owing[0]):,.2f} still open. Record the payment when it comes in.", "action": "payment", "invoice": owing[0]}
    if not job.quotes and not job.work_entries:
        return {"text": "Price the work with a quote, or go straight to logging work.", "action": "quote"}
    if not job.work_entries:
        return {"text": "Log the work as you do it: labor hours, parts used and notes, with photos.", "action": "work"}
    return None


def quote_invoiced(quote: Quote) -> bool:
    return any(i.quote_id == quote.id and i.status != "Void" for i in (quote.job.invoices if quote.job else []))


def technician_names(session) -> list[str]:
    names = [e.name for e in session.query(Employee).filter(Employee.is_active.is_(True)).order_by(Employee.name)]
    names += [c.name for c in session.query(Contractor).filter(Contractor.is_active.is_(True)).order_by(Contractor.name)]
    user = getattr(g, "current_user", None)
    if user and user["display_name"] not in names:
        names.insert(0, user["display_name"])
    return names


def default_technician() -> str:
    user = getattr(g, "current_user", None)
    return user["display_name"] if user else ""


def advance_job(job: Job | None, to_status: str) -> None:
    """Move a job forward automatically, never backwards."""
    if job is None:
        return
    order = ["Planned", "Quoted", "In Progress"]
    if job.status in order and to_status in order and order.index(to_status) > order.index(job.status):
        job.status = to_status


def workspace_context(session, job: Job) -> dict:
    company = get_company_settings(session)
    return {
        "stages": job_stages(job),
        "next_step": next_step(job),
        "entries": list(job.work_entries),
        "unbilled_total": sum((e.amount for e in job.work_entries if unbilled(e)), Decimal("0.00")),
        "technicians": technician_names(session),
        "default_technician": default_technician(),
        "work_kinds": WORK_ENTRY_KINDS,
        "labor_rate": money(company.default_labor_rate),
        "ticket_types": session.query(TicketType).order_by(TicketType.name).all(),
        "attachable_tickets": [
            t for t in session.query(Ticket).filter(Ticket.job_id.is_(None)).order_by(Ticket.opened_date.desc())
            if t.customer_id in (None, job.customer_id) and t.status not in {"Closed", "Cancelled"}
        ],
        "unbilled": unbilled,
    }


def new_draft_invoice(session, job: Job, company: CompanySettings, tax_rate) -> Invoice:
    today = date.today()
    return Invoice(
        customer_id=job.customer_id,
        department_id=job.department_id,
        job_id=job.id,
        invoice_number=next_invoice_number(session),
        issue_date=today,
        due_date=today + timedelta(days=company.default_payment_days or 30),
        status="Draft",
        tax_rate=tax_rate,
    )


def sync_ticket_work(ticket: Ticket) -> None:
    """A ticket's unbilled work belongs to whichever job the ticket is linked to.
    Work already on an invoice stays with the job it was billed on."""
    for entry in ticket.work_entries:
        if entry.invoice_id is None:
            entry.job_id = ticket.job_id


# ---------------------------------------------------------------- routes

def fill_invoice(invoice: Invoice, quotes: list, billed: list, notes: list) -> None:
    """Put quotes' lines and logged work on an invoice, and mark that work billed."""
    on_invoice = {image.filename for image in invoice.images}
    for quote in quotes:
        for item in quote.line_items:
            invoice.line_items.append(
                InvoiceLineItem(description=item.description, quantity=item.quantity,
                                unit_price=item.unit_price, image_filename=item.image_filename)
            )
        for image in quote.images:
            if image.filename not in on_invoice:
                invoice.images.append(WorkImage(filename=image.filename, original_filename=image.original_filename, caption=image.caption))
                on_invoice.add(image.filename)
        if quote.status in {"Draft", "Sent"}:
            quote.status = "Accepted"
        if invoice.quote_id is None:
            invoice.quote_id = quote.id
        if quote.notes and not invoice.notes:
            invoice.notes = quote.notes
    for entry in billed:
        label = "Labor" if entry.kind == "Labor" else "Part"
        description = entry.description if entry.kind == "Part" else f"{label}: {entry.description}"
        invoice.line_items.append(
            InvoiceLineItem(description=description[:200], quantity=entry.quantity,
                            unit_price=entry.unit_price, image_filename=entry.image_filename)
        )
        entry.invoice = invoice
    for entry in notes:
        entry.invoice = invoice  # reported in "Work performed", not billed


def register_workflow_routes(app) -> None:
    from .database import invoice_total, quote_total

    app.jinja_env.globals.update(unbilled=unbilled, quote_invoiced=quote_invoiced, invoice_total=invoice_total, quote_total=quote_total)

    @app.context_processor
    def inject_company_defaults():
        with get_session() as session:
            company = session.get(CompanySettings, 1)
            return {
                "company_defaults": {
                    "tax_rate": (company.default_tax_rate if company else 0) or 0,
                    "labor_rate": money(company.default_labor_rate if company else 0),
                }
            }

    # ------------------------------------------------------------ start a job
    @app.get("/start")
    def start_job():
        with get_session() as session:
            return render_template(
                "start_job.html",
                customers=session.query(Customer).order_by(Customer.name).all(),
                departments=session.query(Department).order_by(Department.name).all(),
                ticket_types=session.query(TicketType).order_by(TicketType.name).all(),
                technicians=technician_names(session),
                default_technician=default_technician(),
                selected_customer_id=optional_int(request.args.get("customer_id")),
            )

    @app.post("/start")
    def create_started_job():
        with get_session() as session:
            customer = None
            if request.form.get("customer_mode") == "existing":
                customer = session.get(Customer, optional_int(request.form.get("customer_id")) or 0)
            else:
                name = (request.form.get("new_customer_name") or "").strip()
                if not name:
                    flash("Enter the customer's name, or choose an existing customer.")
                    return redirect(url_for("start_job"))
                customer = session.query(Customer).filter(Customer.name.ilike(name)).first()
                if customer is None:
                    customer = Customer(
                        name=name,
                        phone=form_text("new_customer_phone"),
                        email=form_text("new_customer_email"),
                        address_line_1=form_text("new_customer_address"),
                        city=form_text("new_customer_city"),
                        state=form_text("new_customer_state"),
                        postal_code=form_text("new_customer_postal_code"),
                    )
                    session.add(customer)
                    session.flush()
            if customer is None:
                flash("Choose a customer.")
                return redirect(url_for("start_job"))

            job_name = (request.form.get("job_name") or "").strip() or f"Work for {customer.name}"
            job = Job(
                customer_id=customer.id,
                department_id=optional_int(request.form.get("department_id")),
                name=job_name,
                description=form_text("job_description"),
                status="Planned",
                due_date=parse_date(request.form.get("due_date")),
                estimated_amount=0,
                actual_cost=0,
            )
            session.add(job)
            session.flush()

            if request.form.get("create_ticket"):
                ticket_type = session.get(TicketType, optional_int(request.form.get("ticket_type_id")) or 0)
                ticket = Ticket(
                    ticket_number=next_ticket_number(session, ticket_type),
                    ticket_type=ticket_type.name if ticket_type else "General",
                    ticket_type_id=ticket_type.id if ticket_type else None,
                    status="Open",
                    priority=request.form.get("priority") if request.form.get("priority") in {"Low", "Normal", "High", "Urgent"} else "Normal",
                    subject=job_name,
                    customer_id=customer.id,
                    department_id=job.department_id,
                    job_id=job.id,
                    requested_by=customer.name,
                    contact_phone=customer.phone,
                    assigned_to=form_text("assigned_to"),
                    opened_date=date.today(),
                    due_date=job.due_date,
                    description=job.description,
                    vehicle_year=form_text("vehicle_year"),
                    vehicle_make=form_text("vehicle_make"),
                    vehicle_model=form_text("vehicle_model"),
                    vehicle_vin=form_text("vehicle_vin"),
                    vehicle_plate=form_text("vehicle_plate"),
                    vehicle_mileage=form_text("vehicle_mileage"),
                    it_asset_tag=form_text("it_asset_tag"),
                    it_device_type=form_text("it_device_type"),
                    it_system=form_text("it_system"),
                    it_location=form_text("it_location"),
                )
                session.add(ticket)
            job_id = job.id
        flash("Job started. Quote it, log the work, then build the invoice, all from this page.")
        return redirect(url_for("edit_job", job_id=job_id))

    # ------------------------------------------------------------ from the job page
    @app.post("/jobs/<int:job_id>/quotes/new")
    def new_job_quote(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            company = get_company_settings(session)
            today = date.today()
            quote = Quote(
                customer_id=job.customer_id,
                department_id=job.department_id,
                job_id=job.id,
                quote_number=next_quote_number(session),
                issue_date=today,
                valid_until=today + timedelta(days=30),
                status="Draft",
                tax_rate=company.default_tax_rate or 0,
            )
            session.add(quote)
            advance_job(job, "Quoted")
            session.flush()
            quote_id = quote.id
        return redirect(url_for("edit_quote", quote_id=quote_id))

    @app.post("/jobs/<int:job_id>/tickets/new")
    def new_job_ticket(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            ticket_type = session.get(TicketType, optional_int(request.form.get("ticket_type_id")) or 0)
            ticket = Ticket(
                ticket_number=next_ticket_number(session, ticket_type),
                ticket_type=ticket_type.name if ticket_type else "General",
                ticket_type_id=ticket_type.id if ticket_type else None,
                status="Open",
                priority="Normal",
                subject=(request.form.get("subject") or "").strip() or job.name,
                customer_id=job.customer_id,
                department_id=job.department_id,
                job_id=job.id,
                requested_by=job.customer.name,
                contact_phone=job.customer.phone,
                assigned_to=form_text("assigned_to"),
                opened_date=date.today(),
            )
            session.add(ticket)
            session.flush()
            ticket_id = ticket.id
        return redirect(url_for("edit_ticket", ticket_id=ticket_id))

    @app.post("/tickets/<int:ticket_id>/make-job")
    def make_job_from_ticket(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                return redirect(url_for("tickets"))
            if ticket.job_id:
                return redirect(url_for("edit_job", job_id=ticket.job_id))
            if not ticket.customer_id:
                flash("Choose the customer on this ticket and save it first, so the job knows who to bill.")
                return redirect(url_for("edit_ticket", ticket_id=ticket_id))
            job = Job(
                customer_id=ticket.customer_id,
                department_id=ticket.department_id,
                name=ticket.subject,
                description=ticket.description,
                status="In Progress" if ticket.work_entries else "Planned",
                due_date=ticket.due_date,
                estimated_amount=0,
                actual_cost=0,
            )
            session.add(job)
            session.flush()
            ticket.job_id = job.id
            sync_ticket_work(ticket)
            job_id = job.id
        flash("Job created from the ticket. Its work log came along.")
        return redirect(url_for("edit_job", job_id=job_id))

    # ------------------------------------------------------------ work log
    @app.post("/work-entries")
    def create_work_entry():
        with get_session() as session:
            ticket = session.get(Ticket, optional_int(request.form.get("ticket_id")) or 0)
            job = session.get(Job, optional_int(request.form.get("job_id")) or 0)
            if ticket is not None:
                job = ticket.job
            if ticket is None and job is None:
                flash("Work must be logged on a job or a ticket.")
                return redirect(safe_next(url_for("jobs")))
            description = (request.form.get("description") or "").strip()
            if not description:
                flash("Describe the work before saving it.")
                return redirect(safe_next(url_for("jobs")))
            kind = request.form.get("kind") if request.form.get("kind") in WORK_ENTRY_KINDS else "Note"
            entry = WorkEntry(
                job_id=job.id if job else None,
                ticket_id=ticket.id if ticket else None,
                entry_date=parse_date(request.form.get("entry_date")) or date.today(),
                technician=form_text("technician"),
                kind=kind,
                description=description,
                quantity=money(to_decimal(request.form.get("quantity"), "1" if kind == "Part" else "0")) if kind != "Note" else 0,
                unit_price=money(to_decimal(request.form.get("unit_price"))) if kind != "Note" else 0,
                billable=kind != "Note" and form_billable(),
                image_filename=save_image(request.files.get("photo")),
            )
            session.add(entry)
            advance_job(job, "In Progress")
            if ticket is not None and ticket.status in {"Open", "Scheduled"}:
                ticket.status = "In Progress"
        flash(f"{kind} logged.")
        return redirect(safe_next(url_for("jobs")))

    @app.get("/work-entries/<int:entry_id>")
    def edit_work_entry(entry_id: int):
        with get_session() as session:
            entry = session.get(WorkEntry, entry_id)
            if entry is None:
                flash("Work entry not found.")
                return redirect(url_for("jobs"))
            return render_template(
                "work_entry_edit.html",
                entry=entry,
                technicians=technician_names(session),
                work_kinds=WORK_ENTRY_KINDS,
                locked=not unbilled(entry),
                back=safe_next(url_for("edit_job", job_id=entry.job_id) if entry.job_id else url_for("edit_ticket", ticket_id=entry.ticket_id)),
            )

    @app.post("/work-entries/<int:entry_id>")
    def update_work_entry(entry_id: int):
        with get_session() as session:
            entry = session.get(WorkEntry, entry_id)
            if entry is None:
                return redirect(url_for("jobs"))
            back = safe_next(url_for("edit_job", job_id=entry.job_id) if entry.job_id else url_for("edit_ticket", ticket_id=entry.ticket_id))
            entry.entry_date = parse_date(request.form.get("entry_date")) or entry.entry_date
            entry.technician = form_text("technician")
            entry.description = (request.form.get("description") or "").strip() or entry.description
            if unbilled(entry):
                # Money fields stay fixed once the entry is on an invoice.
                kind = request.form.get("kind") if request.form.get("kind") in WORK_ENTRY_KINDS else entry.kind
                entry.kind = kind
                entry.quantity = money(to_decimal(request.form.get("quantity"))) if kind != "Note" else 0
                entry.unit_price = money(to_decimal(request.form.get("unit_price"))) if kind != "Note" else 0
                entry.billable = kind != "Note" and form_billable()
            old_image = entry.image_filename
            new_image = save_image(request.files.get("photo"))
            if new_image or request.form.get("remove_photo"):
                entry.image_filename = new_image
                discard_upload(session, old_image)
        flash("Work entry updated.")
        return redirect(back)

    @app.post("/work-entries/<int:entry_id>/delete")
    def delete_work_entry(entry_id: int):
        with get_session() as session:
            entry = session.get(WorkEntry, entry_id)
            if entry is None:
                return redirect(url_for("jobs"))
            back = safe_next(url_for("edit_job", job_id=entry.job_id) if entry.job_id else url_for("edit_ticket", ticket_id=entry.ticket_id))
            if not unbilled(entry) and entry.kind in BILLABLE_KINDS:
                flash(f"This work is billed on invoice {entry.invoice.invoice_number}, so it can't be deleted. Delete or void that invoice first.")
                return redirect(back)
            image = entry.image_filename
            session.delete(entry)
            discard_upload(session, image)
        flash("Work entry deleted.")
        return redirect(back)

    # ------------------------------------------------------------ build the invoice
    @app.get("/jobs/<int:job_id>/invoice")
    def build_job_invoice(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            company = get_company_settings(session)
            quotes = [q for q in job.quotes if q.status not in {"Declined", "Expired"}]
            entries = [e for e in job.work_entries if unbilled(e)]
            accepted = [q for q in quotes if q.status == "Accepted" and not quote_invoiced(q)]
            tax_rate = accepted[0].tax_rate if accepted else (quotes[0].tax_rate if quotes else company.default_tax_rate)
            # ?ticket=<id>: billing one ticket on this job; only its work starts ticked.
            for_ticket = next((t for t in job.tickets if str(t.id) == request.args.get("ticket")), None)
            return render_template(
                "job_invoice.html",
                job=job,
                ticket=for_ticket,
                customer=job.customer,
                quotes=quotes,
                entries=entries,
                billable_kinds=BILLABLE_KINDS,
                drafts=[i for i in job.invoices if i.status == "Draft"],
                tax_rate=tax_rate or 0,
            )

    @app.post("/jobs/<int:job_id>/invoice")
    def create_job_invoice(job_id: int):
        from .routes import tax_rate_from_form

        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            company = get_company_settings(session)
            quote_ids = {int(v) for v in request.form.getlist("quote_id") if v.isdigit()}
            entry_ids = {int(v) for v in request.form.getlist("entry_id") if v.isdigit()}
            quotes = [q for q in job.quotes if q.id in quote_ids]
            candidates = [e for e in job.work_entries if unbilled(e)]
            billed = [e for e in candidates if e.id in entry_ids and e.kind in BILLABLE_KINDS and e.billable]
            notes = [e for e in candidates if e.id in entry_ids and e not in billed]
            if not quotes and not billed and not notes:
                flash("Tick at least one quote or work entry to put on the invoice.")
                return redirect(url_for("build_job_invoice", job_id=job_id))

            target = request.form.get("target", "new")
            invoice = None
            if target.isdigit():
                invoice = next((i for i in job.invoices if i.id == int(target) and i.status == "Draft"), None)
            if invoice is None:
                invoice = new_draft_invoice(session, job, company, tax_rate_from_form())
                session.add(invoice)
            else:
                invoice.tax_rate = tax_rate_from_form()
            # Which ticket this bills: the one asked for, or the only ticket the ticked work came from.
            ticket = next((t for t in job.tickets if str(t.id) == request.form.get("ticket_id")), None)
            sources = {e.ticket_id for e in billed + notes}
            if ticket is None and len(sources) == 1 and None not in sources:
                ticket = next((t for t in job.tickets if t.id in sources), None)
            if ticket is not None and invoice.ticket_id is None:
                invoice.ticket_id = ticket.id
            fill_invoice(invoice, quotes, billed, notes)
            session.flush()
            invoice_id, number = invoice.id, invoice.invoice_number
        flash(f"Invoice {number} is ready as a draft. Check it, print it, then set it to Sent.")
        return redirect(url_for("edit_invoice", invoice_id=invoice_id))

    # ------------------------------------------------------------ bill a ticket
    @app.get("/tickets/<int:ticket_id>/invoice")
    def build_ticket_invoice(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                return redirect(url_for("tickets"))
            if ticket.job_id:  # the job's invoice page, with only this ticket's work ticked
                return redirect(url_for("build_job_invoice", job_id=ticket.job_id, ticket=ticket.id))
            if not ticket.customer_id:
                flash("Choose the customer on this ticket and save it first, so the invoice knows who to bill.")
                return redirect(url_for("edit_ticket", ticket_id=ticket_id))
            company = get_company_settings(session)
            return render_template(
                "job_invoice.html",
                job=None,
                ticket=ticket,
                customer=ticket.customer,
                quotes=[],
                entries=[e for e in ticket.work_entries if unbilled(e)],
                billable_kinds=BILLABLE_KINDS,
                drafts=[i for i in ticket.invoices if i.status == "Draft"],
                tax_rate=company.default_tax_rate or 0,
            )

    @app.post("/tickets/<int:ticket_id>/invoice")
    def create_ticket_invoice(ticket_id: int):
        from .routes import tax_rate_from_form

        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                return redirect(url_for("tickets"))
            if ticket.job_id or not ticket.customer_id:
                return redirect(url_for("build_ticket_invoice", ticket_id=ticket_id))
            company = get_company_settings(session)
            entry_ids = {int(v) for v in request.form.getlist("entry_id") if v.isdigit()}
            candidates = [e for e in ticket.work_entries if unbilled(e)]
            billed = [e for e in candidates if e.id in entry_ids and e.kind in BILLABLE_KINDS and e.billable]
            notes = [e for e in candidates if e.id in entry_ids and e not in billed]
            if not billed and not notes:
                flash("Tick at least one work entry to put on the invoice.")
                return redirect(url_for("build_ticket_invoice", ticket_id=ticket_id))
            target = request.form.get("target", "new")
            invoice = next((i for i in ticket.invoices if target.isdigit() and i.id == int(target) and i.status == "Draft"), None)
            if invoice is None:
                today = date.today()
                invoice = Invoice(
                    customer_id=ticket.customer_id,
                    department_id=ticket.department_id,
                    ticket_id=ticket.id,
                    invoice_number=next_invoice_number(session),
                    issue_date=today,
                    due_date=today + timedelta(days=company.default_payment_days or 30),
                    status="Draft",
                    tax_rate=tax_rate_from_form(),
                )
                session.add(invoice)
            else:
                invoice.tax_rate = tax_rate_from_form()
            fill_invoice(invoice, [], billed, notes)
            session.flush()
            invoice_id, number, ticket_number = invoice.id, invoice.invoice_number, ticket.ticket_number
        flash(f"Invoice {number} for {ticket_number} is ready as a draft. Check it, print it, then set it to Sent.")
        return redirect(url_for("edit_invoice", invoice_id=invoice_id))


    # ------------------------------------------------------------ job summary
    @app.get("/jobs/<int:job_id>/print")
    def print_job(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("job_print.html", job=job, company=company, costs=job_costs(job))
