from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from flask import current_app, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import func
from werkzeug.datastructures import FileStorage
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from .workflow import apply_line_items, sync_ticket_work, workspace_context
from .ticket_links import ticket_connections
from .database import (
    BILL_STATUS_CHOICES,
    INVOICE_STATUS_CHOICES,
    Account,
    AppUser,
    Bill,
    CashTransaction,
    CompanySettings,
    Contractor,
    Customer,
    Department,
    Employee,
    Invoice,
    InvoiceLineItem,
    Job,
    JobDetailField,
    JobDetailValue,
    Payment,
    Quote,
    QuoteLineItem,
    Ticket,
    TicketDetailField,
    TicketDetailValue,
    TicketType,
    WorkImage,
    add_default_job_fields,
    bill_balance,
    bill_counts,
    bill_paid,
    bill_status,
    dashboard_snapshot,
    get_company_settings,
    get_session,
    invoice_balance,
    invoice_counts,
    invoice_paid,
    invoice_status,
    invoice_total,
    line_subtotal,
    money,
    sales_tax,
    next_invoice_number,
    next_quote_number,
    next_ticket_number,
    number_taken,
    quote_total,
)


ALLOWED_IMAGE_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
ALLOWED_JOB_FILE_EXTENSIONS = {
    ".3dm",
    ".3mf",
    ".ai",
    ".dwg",
    ".dxf",
    ".fcstd",
    ".f3d",
    ".iges",
    ".igs",
    ".jpeg",
    ".jpg",
    ".obj",
    ".pdf",
    ".png",
    ".sldasm",
    ".sldprt",
    ".skp",
    ".step",
    ".stl",
    ".stp",
    ".svg",
    ".webp",
}
DEFAULT_APPEARANCE = {
    "theme_background": "#f5f7fb",
    "theme_paper": "#ffffff",
    "theme_ink": "#101828",
    "theme_muted": "#667085",
    "theme_line": "#e4e7ec",
    "theme_accent": "#2563eb",
    "theme_accent_2": "#0e9384",
    "theme_warn": "#b54708",
    "app_font": "system",
    "app_density": "compact",
    "app_nav_layout": "top",
    "app_content_width": "full",
    "app_corner_radius": 6,
}
FONT_OPTIONS = {"serif", "sans", "system"}
DENSITY_OPTIONS = {"comfortable", "compact", "spacious"}
NAV_LAYOUT_OPTIONS = {"top", "sidebar"}
CONTENT_WIDTH_OPTIONS = {"full", "contained", "wide"}
TAX_CATEGORIES = [
    ("advertising", "Advertising"),
    ("car_truck", "Car and truck expenses"),
    ("commissions_fees", "Commissions and fees"),
    ("contract_labor", "Contract labor"),
    ("depletion", "Depletion"),
    ("depreciation_section_179", "Depreciation and section 179"),
    ("employee_benefits", "Employee benefit programs"),
    ("insurance", "Insurance, other than health"),
    ("interest_mortgage", "Interest, mortgage"),
    ("interest_other", "Interest, other"),
    ("legal_professional", "Legal and professional services"),
    ("office", "Office expense"),
    ("pension_profit_sharing", "Pension and profit-sharing plans"),
    ("rent_vehicles_equipment", "Rent or lease, vehicles/equipment"),
    ("rent_other", "Rent or lease, other business property"),
    ("repairs_maintenance", "Repairs and maintenance"),
    ("supplies", "Supplies"),
    ("taxes_licenses", "Taxes and licenses"),
    ("travel", "Travel"),
    ("deductible_meals", "Deductible meals"),
    ("utilities", "Utilities"),
    ("wages", "Wages"),
    ("energy_buildings", "Energy efficient commercial buildings deduction"),
    ("other_expenses", "Other expenses"),
    ("business_use_home", "Business use of home"),
    ("cost_of_goods_sold", "Cost of goods sold / materials"),
    ("uncategorized", "Uncategorized"),
]
TAX_CATEGORY_LABELS = dict(TAX_CATEGORIES)
TICKET_STATUSES = ["Open", "Scheduled", "In Progress", "Waiting", "Resolved", "Closed", "Cancelled"]
TICKET_PRIORITIES = ["Low", "Normal", "High", "Urgent"]
FIELD_TYPES = ["text", "number", "date", "checkbox", "long_text"]
PUBLIC_ENDPOINTS = {
    "login", "login_post", "setup_admin", "create_admin_user", "static",
    # forgot password and company files, all reachable from the login page
    "forgot_password", "reset_with_recovery", "send_reset_code", "reset_with_email_code",
    "switch_company_file", "new_company_file", "create_company_file", "open_other_file", "copy_in_company_file",
}


def parse_date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


def users_exist() -> bool:
    with get_session() as db_session:
        return (db_session.query(AppUser.id).limit(1).first()) is not None


def safe_next_url(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return url_for("dashboard")


def clean_color(value: str | None, fallback: str) -> str:
    value = (value or "").strip()
    if len(value) == 7 and value.startswith("#") and all(character in "0123456789abcdefABCDEF" for character in value[1:]):
        return value
    return fallback


def clean_choice(value: str | None, allowed_values: set[str], fallback: str) -> str:
    value = (value or "").strip()
    return value if value in allowed_values else fallback


def clean_radius(value: str | None) -> int:
    try:
        radius = int(value or DEFAULT_APPEARANCE["app_corner_radius"])
    except ValueError:
        radius = int(DEFAULT_APPEARANCE["app_corner_radius"])
    return max(4, min(radius, 32))


def appearance_settings(settings: CompanySettings | None) -> dict[str, str | int]:
    appearance = DEFAULT_APPEARANCE.copy()
    if settings is None:
        return appearance

    for key, fallback in DEFAULT_APPEARANCE.items():
        appearance[key] = getattr(settings, key, None) or fallback
    return appearance


def open_invoice_amount(invoice: Invoice) -> Decimal:
    return invoice_balance(invoice)


def open_bill_amount(bill: Bill) -> Decimal:
    return bill_balance(bill)


def transaction_total(transactions: list[CashTransaction], transaction_type: str) -> Decimal:
    return sum(
        (money(transaction.amount) for transaction in transactions if transaction.transaction_type == transaction_type),
        Decimal("0.00"),
    )


def clean_tax_category(value: str | None) -> str:
    value = (value or "").strip()
    return value if value in TAX_CATEGORY_LABELS else "uncategorized"


def clean_ticket_choice(value: str | None, choices: list[str], fallback: str) -> str:
    value = (value or "").strip()
    return value if value in choices else fallback


def tax_rate_from_form() -> Decimal:
    return tax_rate_from_form_named("tax_rate")


def workspace_context_for_ticket(session, ticket) -> dict:
    from .workflow import WORK_ENTRY_KINDS, default_technician, technician_names, unbilled

    company = get_company_settings(session)
    return {
        "technicians": technician_names(session),
        "default_technician": default_technician(),
        "work_kinds": WORK_ENTRY_KINDS,
        "labor_rate": money(company.default_labor_rate),
        "unbilled": unbilled,
    }


def tax_rate_from_form_named(name: str) -> Decimal:
    """Sales tax percent from the form, kept between 0 and 100."""
    try:
        rate = Decimal(str(request.form.get(name) or "0")).quantize(Decimal("0.001"))
    except ArithmeticError:
        rate = Decimal("0")
    return max(Decimal("0"), min(rate, Decimal("100")))


def optional_int(value: str | None) -> int | None:
    return int(value) if value else None


def apply_ticket_form(session, ticket: Ticket) -> TicketType | None:
    ticket_type_id = optional_int(request.form.get("ticket_type_id"))
    ticket_type = session.get(TicketType, ticket_type_id) if ticket_type_id else None
    ticket.ticket_type_id = ticket_type_id
    ticket.ticket_type = ticket_type.name if ticket_type else "General"
    ticket.status = clean_ticket_choice(request.form.get("status"), TICKET_STATUSES, "Open")
    ticket.priority = clean_ticket_choice(request.form.get("priority"), TICKET_PRIORITIES, "Normal")
    ticket.subject = request.form["subject"].strip()
    ticket.customer_id = optional_int(request.form.get("customer_id"))
    ticket.department_id = optional_int(request.form.get("department_id"))
    if "job_id" in request.form:  # the ticket page links jobs with its own buttons instead
        ticket.job_id = optional_int(request.form.get("job_id"))
        job = session.get(Job, ticket.job_id) if ticket.job_id else None
        if job is not None:
            if ticket.customer_id is None:
                ticket.customer_id = job.customer_id
            elif ticket.customer_id != job.customer_id:
                ticket.job_id = None
                flash(f"That job is for {job.customer.name}, so the ticket was saved without it.")
    ticket.requested_by = request.form.get("requested_by", "").strip() or None
    ticket.contact_phone = request.form.get("contact_phone", "").strip() or None
    ticket.assigned_to = request.form.get("assigned_to", "").strip() or None
    ticket.opened_date = parse_date(request.form.get("opened_date", "")) or date.today()
    ticket.due_date = parse_date(request.form.get("due_date", ""))
    ticket.completed_date = parse_date(request.form.get("completed_date", ""))
    ticket.description = request.form.get("description", "").strip() or None
    ticket.resolution = request.form.get("resolution", "").strip() or None
    ticket.vehicle_year = request.form.get("vehicle_year", "").strip() or None
    ticket.vehicle_make = request.form.get("vehicle_make", "").strip() or None
    ticket.vehicle_model = request.form.get("vehicle_model", "").strip() or None
    ticket.vehicle_vin = request.form.get("vehicle_vin", "").strip() or None
    ticket.vehicle_plate = request.form.get("vehicle_plate", "").strip() or None
    ticket.vehicle_mileage = request.form.get("vehicle_mileage", "").strip() or None
    ticket.it_asset_tag = request.form.get("it_asset_tag", "").strip() or None
    ticket.it_device_type = request.form.get("it_device_type", "").strip() or None
    ticket.it_system = request.form.get("it_system", "").strip() or None
    ticket.it_location = request.form.get("it_location", "").strip() or None
    return ticket_type


def ticket_detail_value_map(ticket: Ticket) -> dict[int, TicketDetailValue]:
    return {detail_value.field_id: detail_value for detail_value in ticket.detail_values}


def save_ticket_detail_values(ticket: Ticket, fields: list[TicketDetailField]) -> None:
    values_by_field_id = ticket_detail_value_map(ticket)
    for field in fields:
        form_key = f"ticket_field_{field.id}"
        value = "Yes" if field.field_type == "checkbox" and request.form.get(form_key) else request.form.get(form_key, "")
        value = value.strip() if value else None

        detail_value = values_by_field_id.get(field.id)
        if detail_value is None:
            detail_value = TicketDetailValue(field_id=field.id)
            ticket.detail_values.append(detail_value)
        detail_value.value = value


def tax_year_options() -> list[int]:
    current_year = date.today().year
    return list(range(current_year, current_year - 7, -1))


TAX_BASIS_OPTIONS = [("cash", "Cash basis"), ("accrual", "Accrual basis")]


def clean_tax_basis(value: str | None) -> str:
    return value if value in dict(TAX_BASIS_OPTIONS) else "cash"


def build_tax_report_context(session, year: int, basis: str = "cash") -> dict:
    """Income and Schedule C-style expenses for one calendar year.

    Cash basis counts money when it changes hands: customer payments received
    and vendor payments sent in the year. Accrual basis counts invoices by
    issue date and bills by bill date. Drafts and voided items never count.
    Direct income and expenses count by their own date either way.
    """
    basis = clean_tax_basis(basis)
    start = date(year, 1, 1)
    end = date(year, 12, 31)
    income_transactions = session.query(CashTransaction).filter(
        CashTransaction.transaction_type == "Income",
        CashTransaction.transaction_date >= start,
        CashTransaction.transaction_date <= end,
    ).order_by(CashTransaction.transaction_date.asc()).all()
    transactions = session.query(CashTransaction).filter(
        CashTransaction.transaction_type == "Expense",
        CashTransaction.transaction_date >= start,
        CashTransaction.transaction_date <= end,
    ).order_by(CashTransaction.transaction_date.asc()).all()

    category_totals = {key: Decimal("0.00") for key, _label in TAX_CATEGORIES}
    income_rows = []
    rows = []
    invoice_income = Decimal("0.00")
    direct_income = Decimal("0.00")
    paid_without_payment = []
    sales_tax_collected = Decimal("0.00")

    if basis == "cash":
        payments = session.query(Payment).filter(
            Payment.payment_date >= start, Payment.payment_date <= end
        ).order_by(Payment.payment_date.asc()).all()
        for payment in payments:
            amount = money(payment.amount)
            if payment.payment_type == "AR":
                invoice = payment.invoice
                tax_part = Decimal("0.00")
                if invoice is not None and invoice_total(invoice) > 0:
                    tax_part = money(amount * sales_tax(invoice) / invoice_total(invoice))
                sales_tax_collected += tax_part
                amount -= tax_part
                invoice_income += amount
                income_rows.append(
                    {
                        "date": payment.payment_date,
                        "source": "Payment received",
                        "name": invoice.customer.name if invoice else "-",
                        "reference": invoice.invoice_number if invoice else (payment.notes or None),
                        "category": "Invoice revenue",
                        "amount": amount,
                    }
                )
            elif payment.payment_type == "AP":
                bill = payment.bill
                category = clean_tax_category(bill.tax_category if bill else "uncategorized")
                category_totals[category] += amount
                rows.append(
                    {
                        "date": payment.payment_date,
                        "source": "Bill payment",
                        "name": bill.vendor_name if bill else "-",
                        "reference": bill.reference if bill else None,
                        "category": category,
                        "amount": amount,
                    }
                )
        # Marked Paid by hand with no payment recorded: there is no payment
        # date, so cash basis cannot place it in a year. List it to fix.
        for invoice in session.query(Invoice).filter(Invoice.status == "Paid").all():
            missing = invoice_total(invoice) - invoice_paid(invoice)
            if missing > 0:
                paid_without_payment.append({"kind": "Invoice", "id": invoice.id, "label": invoice.invoice_number, "name": invoice.customer.name, "amount": missing})
        for bill in session.query(Bill).filter(Bill.status == "Paid").all():
            missing = money(bill.amount) - bill_paid(bill)
            if missing > 0:
                paid_without_payment.append({"kind": "Bill", "id": bill.id, "label": bill.reference or bill.vendor_name, "name": bill.vendor_name, "amount": missing})
    else:
        invoices = session.query(Invoice).filter(
            Invoice.issue_date >= start, Invoice.issue_date <= end
        ).order_by(Invoice.issue_date.asc()).all()
        for invoice in invoices:
            if not invoice_counts(invoice):
                continue
            amount = line_subtotal(invoice)
            sales_tax_collected += sales_tax(invoice)
            invoice_income += amount
            income_rows.append(
                {
                    "date": invoice.issue_date,
                    "source": "Invoice",
                    "name": invoice.customer.name,
                    "reference": invoice.invoice_number,
                    "category": "Invoice revenue",
                    "amount": amount,
                }
            )
        bill_date = func.coalesce(Bill.bill_date, Bill.due_date)
        bills = session.query(Bill).filter(bill_date >= start, bill_date <= end).order_by(bill_date.asc()).all()
        for bill in bills:
            if not bill_counts(bill):
                continue
            category = clean_tax_category(bill.tax_category or "uncategorized")
            amount = money(bill.amount)
            category_totals[category] += amount
            rows.append(
                {
                    "date": bill.bill_date or bill.due_date,
                    "source": "Bill",
                    "name": bill.vendor_name,
                    "reference": bill.reference,
                    "category": category,
                    "amount": amount,
                }
            )

    for transaction in income_transactions:
        amount = money(transaction.amount)
        direct_income += amount
        income_rows.append(
            {
                "date": transaction.transaction_date,
                "source": "Direct income",
                "name": transaction.contact_name or "-",
                "reference": transaction.reference,
                "category": transaction.category or "Direct income",
                "amount": amount,
            }
        )

    for transaction in transactions:
        category = clean_tax_category(transaction.tax_category or "uncategorized")
        amount = money(transaction.amount)
        category_totals[category] += amount
        rows.append(
            {
                "date": transaction.transaction_date,
                "source": "Direct expense",
                "name": transaction.contact_name or "-",
                "reference": transaction.reference,
                "category": category,
                "amount": amount,
            }
        )

    income_rows.sort(key=lambda row: row["date"])
    rows.sort(key=lambda row: row["date"])
    total_income = invoice_income + direct_income
    total_expenses = sum(category_totals.values(), Decimal("0.00"))
    return {
        "year": year,
        "basis": basis,
        "basis_label": dict(TAX_BASIS_OPTIONS)[basis],
        "basis_options": TAX_BASIS_OPTIONS,
        "paid_without_payment": paid_without_payment,
        "sales_tax_collected": sales_tax_collected,
        "year_options": tax_year_options(),
        "tax_categories": TAX_CATEGORIES,
        "tax_category_labels": TAX_CATEGORY_LABELS,
        "income_rows": income_rows,
        "invoice_income": invoice_income,
        "direct_income": direct_income,
        "total_income": total_income,
        "category_totals": category_totals,
        "expense_rows": rows,
        "expense_total": total_expenses,
        "net_profit": total_income - total_expenses,
    }


REPORT_RANGES = [
    ("all", "All time"),
    ("this_month", "This month"),
    ("last_month", "Last month"),
    ("this_quarter", "This quarter"),
    ("this_year", "This year"),
    ("last_year", "Last year"),
    ("custom", "Custom dates"),
]


def report_period(args) -> tuple[str, date | None, date | None]:
    """(range key, start, end) from ?range=...&start=...&end=..."""
    today = date.today()
    key = args.get("range", "all")
    if key == "this_month":
        return key, today.replace(day=1), today
    if key == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return key, end.replace(day=1), end
    if key == "this_quarter":
        return key, date(today.year, 3 * ((today.month - 1) // 3) + 1, 1), today
    if key == "this_year":
        return key, date(today.year, 1, 1), today
    if key == "last_year":
        return key, date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    if key == "custom":
        try:
            return key, parse_date(args.get("start", "")), parse_date(args.get("end", ""))
        except ValueError:
            return key, None, None
    return "all", None, None


def in_period(value: date | None, start: date | None, end: date | None) -> bool:
    if value is None:
        return start is None and end is None
    return (start is None or value >= start) and (end is None or value <= end)


AGING_BUCKETS = ["Current", "1-30 days", "31-60 days", "61-90 days", "Over 90 days"]


def ar_aging(invoices, today: date | None = None) -> dict:
    """Open invoice balances grouped by how far past due they are."""
    today = today or date.today()
    totals = {bucket: Decimal("0.00") for bucket in AGING_BUCKETS}
    rows = []
    for invoice in invoices:
        balance = invoice_balance(invoice)
        if balance <= 0:
            continue
        days = (today - invoice.due_date).days if invoice.due_date else 0
        if days <= 0:
            bucket = "Current"
        elif days <= 30:
            bucket = "1-30 days"
        elif days <= 60:
            bucket = "31-60 days"
        elif days <= 90:
            bucket = "61-90 days"
        else:
            bucket = "Over 90 days"
        totals[bucket] += balance
        rows.append({"invoice": invoice, "days": max(days, 0), "bucket": bucket, "balance": balance})
    rows.sort(key=lambda row: row["days"], reverse=True)
    return {"buckets": AGING_BUCKETS, "totals": totals, "rows": rows}


def build_reports_context(session, args=None):
    range_key, start, end = report_period(args or {})
    all_invoices = session.query(Invoice).order_by(Invoice.issue_date.desc()).all()
    all_bills = session.query(Bill).order_by(Bill.due_date.asc()).all()
    open_invoices = [invoice for invoice in all_invoices if invoice_counts(invoice)]
    open_bills = [bill for bill in all_bills if bill_counts(bill)]
    # Profit and loss covers the chosen period; open AR/AP is as of today.
    invoices = [invoice for invoice in open_invoices if in_period(invoice.issue_date, start, end)]
    bills = [bill for bill in open_bills if in_period(bill.bill_date or bill.due_date, start, end)]
    cash_transactions = [
        transaction
        for transaction in session.query(CashTransaction).order_by(CashTransaction.transaction_date.desc()).all()
        if in_period(transaction.transaction_date, start, end)
    ]
    jobs = session.query(Job).order_by(Job.name.asc()).all()
    accounts = session.query(Account).order_by(Account.account_type.asc(), Account.name.asc()).all()

    invoice_revenue = sum((line_subtotal(invoice) for invoice in invoices), Decimal("0.00"))
    sales_tax_billed = sum((sales_tax(invoice) for invoice in invoices), Decimal("0.00"))
    direct_income = transaction_total(cash_transactions, "Income")
    bill_expenses = sum((money(bill.amount) for bill in bills), Decimal("0.00"))
    direct_expenses = transaction_total(cash_transactions, "Expense")
    revenue = invoice_revenue + direct_income
    expenses = bill_expenses + direct_expenses
    gross_profit = revenue - expenses
    ar_open = sum((open_invoice_amount(invoice) for invoice in open_invoices), Decimal("0.00"))
    ap_open = sum((open_bill_amount(bill) for bill in open_bills), Decimal("0.00"))
    estimated_pipeline = sum(
        (money(job.estimated_amount) for job in jobs if job.status not in {"Done", "Cancelled"}),
        Decimal("0.00"),
    )

    return {
        "report": {
            "revenue": revenue,
            "invoice_revenue": invoice_revenue,
            "sales_tax_billed": sales_tax_billed,
            "direct_income": direct_income,
            "expenses": expenses,
            "bill_expenses": bill_expenses,
            "direct_expenses": direct_expenses,
            "gross_profit": gross_profit,
            "ar_open": ar_open,
            "ap_open": ap_open,
            "estimated_pipeline": estimated_pipeline,
        },
        "invoices": open_invoices,
        "bills": open_bills,
        "aging": ar_aging(open_invoices),
        "report_ranges": REPORT_RANGES,
        "range_key": range_key,
        "period_start": start,
        "period_end": end,
        "period_label": dict(REPORT_RANGES).get(range_key, "All time"),
        "cash_transactions": cash_transactions,
        "accounts": accounts,
        "invoice_total": invoice_total,
        "open_invoice_amount": open_invoice_amount,
        "open_bill_amount": open_bill_amount,
    }


def save_work_images(files: list[FileStorage]) -> list[WorkImage]:
    upload_dir = Path(current_app.config["UPLOADS_DIR"]) / "work_images"
    upload_dir.mkdir(parents=True, exist_ok=True)

    images = []
    for uploaded_file in files:
        if not uploaded_file or not uploaded_file.filename:
            continue

        original_filename = secure_filename(uploaded_file.filename)
        extension = Path(original_filename).suffix.lower()
        if extension not in ALLOWED_IMAGE_EXTENSIONS:
            continue

        filename = f"{uuid4().hex}{extension}"
        uploaded_file.save(upload_dir / filename)
        images.append(
            WorkImage(
                filename=f"uploads/work_images/{filename}",
                original_filename=original_filename,
            )
        )

    return images


def save_logo(uploaded_file: FileStorage | None) -> str | None:
    if not uploaded_file or not uploaded_file.filename:
        return None

    original_filename = secure_filename(uploaded_file.filename)
    extension = Path(original_filename).suffix.lower()
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        return None

    upload_dir = Path(current_app.config["UPLOADS_DIR"]) / "company"
    upload_dir.mkdir(parents=True, exist_ok=True)
    filename = f"logo-{uuid4().hex}{extension}"
    uploaded_file.save(upload_dir / filename)
    return f"uploads/company/{filename}"


def save_job_file(uploaded_file: FileStorage | None, file_type: str) -> tuple[str, str] | None:
    if not uploaded_file or not uploaded_file.filename:
        return None

    original_filename = secure_filename(uploaded_file.filename)
    extension = Path(original_filename).suffix.lower()
    if extension not in ALLOWED_JOB_FILE_EXTENSIONS:
        return None

    upload_dir = Path(current_app.config["UPLOADS_DIR"]) / "job_files"
    upload_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{file_type}-{uuid4().hex}{extension}"
    uploaded_file.save(upload_dir / filename)
    return f"uploads/job_files/{filename}", original_filename


def delete_static_file(filename: str | None) -> None:
    if not filename:
        return

    # Stored names look like "uploads/<folder>/<file>", relative to the static URL.
    if not filename.startswith("uploads/"):
        return
    uploads_root = Path(current_app.config["UPLOADS_DIR"]).resolve()
    file_path = (uploads_root / filename.removeprefix("uploads/")).resolve()
    if uploads_root in file_path.parents and file_path.exists():
        file_path.unlink()


def field_value_map(job: Job) -> dict[int, JobDetailValue]:
    return {detail_value.field_id: detail_value for detail_value in job.detail_values}


def save_job_detail_values(job: Job, fields: list[JobDetailField]) -> None:
    values_by_field_id = field_value_map(job)
    for field in fields:
        form_key = f"field_{field.id}"
        value = "Yes" if field.field_type == "checkbox" and request.form.get(form_key) else request.form.get(form_key, "")
        value = value.strip() if value else None

        detail_value = values_by_field_id.get(field.id)
        if detail_value is None:
            detail_value = JobDetailValue(field_id=field.id)
            job.detail_values.append(detail_value)
        detail_value.value = value


def contractor_ids_from_form() -> list[int]:
    contractor_ids = []
    for value in request.form.getlist("contractor_ids"):
        if value:
            contractor_ids.append(int(value))
    return contractor_ids


def assign_job_contractors(session, job: Job) -> None:
    contractor_ids = contractor_ids_from_form()
    job.contractors = (
        session.query(Contractor)
        .filter(Contractor.id.in_(contractor_ids))
        .order_by(Contractor.name.asc())
        .all()
        if contractor_ids
        else []
    )


def register_routes(app):
    from .records import register_record_routes
    from .updater import register_update_routes
    from .accounts import register_account_routes
    from .mailer import register_email_routes
    from .schedule import register_schedule_routes
    from .workflow import register_workflow_routes
    from .ticket_links import register_ticket_link_routes
    from .phone_sync import register_phone_routes
    from .web_intake import register_web_intake_routes

    register_record_routes(app)
    register_workflow_routes(app)
    register_ticket_link_routes(app)
    register_web_intake_routes(app)
    register_phone_routes(app)
    register_schedule_routes(app)
    register_email_routes(app)
    register_account_routes(app)
    register_update_routes(app)
    app.jinja_env.globals.update(
        invoice_status=invoice_status,
        invoice_balance=invoice_balance,
        bill_status=bill_status,
        bill_balance=bill_balance,
        invoice_status_choices=INVOICE_STATUS_CHOICES,
        bill_status_choices=BILL_STATUS_CHOICES,
    )
    @app.before_request
    def require_login():
        endpoint = request.endpoint or ""
        if endpoint in PUBLIC_ENDPOINTS or endpoint.startswith("static"):
            return None

        has_users = users_exist()
        if not has_users:
            return redirect(url_for("setup_admin"))

        user_id = session.get("user_id")
        if not user_id:
            return redirect(url_for("login", next=request.full_path if request.query_string else request.path))

        with get_session() as db_session:
            user = db_session.get(AppUser, user_id)
            if user is None or not user.is_active:
                session.clear()
                return redirect(url_for("login"))
            g.current_user = {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name or user.username,
                "needs_recovery": not user.recovery_hash,
            }

        return None

    @app.template_filter("currency")
    def currency_filter(value):
        return f"${float(value or 0):,.2f}"

    @app.context_processor
    def inject_company_settings():
        with get_session() as session:
            settings = session.get(CompanySettings, 1)
            company_name = settings.company_name if settings else "OpenBooks"
            logo_filename = settings.logo_filename if settings else None
            return {
                "company_settings": {
                    "company_name": company_name,
                    "logo_filename": logo_filename,
                },
                "appearance": appearance_settings(settings),
                "current_user": getattr(g, "current_user", None),
            }

    @app.get("/setup")
    def setup_admin():
        if users_exist():
            return redirect(url_for("login"))
        return render_template("setup.html")

    @app.post("/setup")
    def create_admin_user():
        if users_exist():
            return redirect(url_for("login"))

        username = request.form["username"].strip()
        password = request.form["password"]
        confirm_password = request.form["confirm_password"]
        display_name = request.form.get("display_name", "").strip() or None
        email = request.form.get("email", "").strip() or None

        if len(username) < 3:
            flash("Username must be at least 3 characters.")
            return redirect(url_for("setup_admin"))
        if len(password) < 10:
            flash("Password must be at least 10 characters.")
            return redirect(url_for("setup_admin"))
        if password != confirm_password:
            flash("Passwords do not match.")
            return redirect(url_for("setup_admin"))

        from .accounts import set_recovery_code

        with get_session() as db_session:
            user = AppUser(
                username=username,
                display_name=display_name,
                email=email,
                password_hash=generate_password_hash(password),
            )
            code = set_recovery_code(user)
            db_session.add(user)

        return render_template("recovery_code.html", code=code, name=display_name or username, reason="setup")

    @app.get("/login")
    def login():
        if not users_exist():
            return redirect(url_for("setup_admin"))
        return render_template("login.html", next_url=safe_next_url(request.args.get("next")))

    @app.post("/login")
    def login_post():
        if not users_exist():
            return redirect(url_for("setup_admin"))

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        next_url = safe_next_url(request.form.get("next"))

        with get_session() as db_session:
            user = db_session.query(AppUser).filter(AppUser.username == username).first()
            if user is None or not user.is_active or not check_password_hash(user.password_hash, password):
                flash("Invalid username or password.")
                return redirect(url_for("login", next=next_url))

            session.clear()
            session["user_id"] = user.id

        return redirect(next_url)

    @app.post("/logout")
    def logout():
        session.clear()
        flash("Signed out.")
        return redirect(url_for("login"))

    @app.get("/")
    def dashboard():
        # Three tabs: The Work (default), The Money, The Reports.
        from .dashboard import dashboard_context, pick_tab

        with get_session() as session:
            try:
                week = parse_date(request.args.get("week", ""))
            except ValueError:
                week = None
            return render_template("dashboard.html", **dashboard_context(session, pick_tab(request.args.get("tab")), week))

    @app.get("/settings")
    @app.get("/settings/<section>")
    def settings(section: str = "menu"):
        valid_sections = {"menu", "company", "employees", "contractors", "departments", "tickets", "appearance"}
        if section not in valid_sections:
            return redirect(url_for("settings"))

        with get_session() as session:
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            employees = session.query(Employee).order_by(Employee.name.asc()).all()
            contractors = session.query(Contractor).order_by(Contractor.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            ticket_types = session.query(TicketType).order_by(TicketType.name.asc()).all()
            return render_template(
                "settings.html",
                company=company,
                employees=employees,
                contractors=contractors,
                departments=departments,
                ticket_types=ticket_types,
                field_types=FIELD_TYPES,
                active_section=section,
            )

    @app.post("/settings/company")
    def update_company_settings():
        with get_session() as session:
            company = get_company_settings(session)
            company.company_name = request.form.get("company_name", "").strip() or "OpenBooks"
            company.ein = request.form.get("ein", "").strip() or None
            company.email = request.form.get("email", "").strip() or None
            company.phone = request.form.get("phone", "").strip() or None
            company.website = request.form.get("website", "").strip() or None
            company.address_line_1 = request.form.get("address_line_1", "").strip() or None
            company.address_line_2 = request.form.get("address_line_2", "").strip() or None
            company.city = request.form.get("city", "").strip() or None
            company.state = request.form.get("state", "").strip() or None
            company.postal_code = request.form.get("postal_code", "").strip() or None
            company.notes = request.form.get("notes", "").strip() or None
            company.default_labor_rate = money(request.form.get("default_labor_rate") or 0)
            company.default_tax_rate = tax_rate_from_form_named("default_tax_rate")
            try:
                company.default_payment_days = max(0, min(365, int(request.form.get("default_payment_days") or 30)))
            except ValueError:
                company.default_payment_days = 30

            logo_filename = save_logo(request.files.get("logo"))
            if logo_filename:
                company.logo_filename = logo_filename

        flash("Company settings updated.")
        return redirect(url_for("settings", section="company"))

    @app.post("/settings/appearance")
    def update_appearance_settings():
        with get_session() as session:
            company = get_company_settings(session)
            for field in [
                "theme_background",
                "theme_paper",
                "theme_ink",
                "theme_muted",
                "theme_line",
                "theme_accent",
                "theme_accent_2",
                "theme_warn",
            ]:
                setattr(company, field, clean_color(request.form.get(field), str(DEFAULT_APPEARANCE[field])))

            company.app_font = clean_choice(request.form.get("app_font"), FONT_OPTIONS, str(DEFAULT_APPEARANCE["app_font"]))
            company.app_density = clean_choice(
                request.form.get("app_density"),
                DENSITY_OPTIONS,
                str(DEFAULT_APPEARANCE["app_density"]),
            )
            company.app_nav_layout = clean_choice(
                request.form.get("app_nav_layout"),
                NAV_LAYOUT_OPTIONS,
                str(DEFAULT_APPEARANCE["app_nav_layout"]),
            )
            company.app_content_width = clean_choice(
                request.form.get("app_content_width"),
                CONTENT_WIDTH_OPTIONS,
                str(DEFAULT_APPEARANCE["app_content_width"]),
            )
            company.app_corner_radius = clean_radius(request.form.get("app_corner_radius"))

        flash("Appearance settings updated.")
        return redirect(url_for("settings", section="appearance"))

    @app.post("/employees")
    def create_employee():
        with get_session() as session:
            session.add(
                Employee(
                    name=request.form["name"].strip(),
                    role=request.form.get("role", "").strip() or None,
                    email=request.form.get("email", "").strip() or None,
                    phone=request.form.get("phone", "").strip() or None,
                    address_line_1=request.form.get("address_line_1", "").strip() or None,
                    address_line_2=request.form.get("address_line_2", "").strip() or None,
                    city=request.form.get("city", "").strip() or None,
                    state=request.form.get("state", "").strip() or None,
                    postal_code=request.form.get("postal_code", "").strip() or None,
                    is_active=bool(request.form.get("is_active")),
                    notes=request.form.get("notes", "").strip() or None,
                )
            )
        flash("Employee added.")
        return redirect(url_for("settings", section="employees"))

    @app.post("/employees/<int:employee_id>")
    def update_employee(employee_id: int):
        with get_session() as session:
            employee = session.get(Employee, employee_id)
            if employee is None:
                flash("Employee not found.")
                return redirect(url_for("settings", section="employees"))

            employee.name = request.form["name"].strip()
            employee.role = request.form.get("role", "").strip() or None
            employee.email = request.form.get("email", "").strip() or None
            employee.phone = request.form.get("phone", "").strip() or None
            employee.address_line_1 = request.form.get("address_line_1", "").strip() or None
            employee.address_line_2 = request.form.get("address_line_2", "").strip() or None
            employee.city = request.form.get("city", "").strip() or None
            employee.state = request.form.get("state", "").strip() or None
            employee.postal_code = request.form.get("postal_code", "").strip() or None
            employee.is_active = bool(request.form.get("is_active"))
            employee.notes = request.form.get("notes", "").strip() or None

        flash("Employee updated.")
        return redirect(url_for("settings", section="employees"))

    @app.post("/contractors")
    def create_contractor():
        with get_session() as session:
            session.add(
                Contractor(
                    name=request.form["name"].strip(),
                    company_name=request.form.get("company_name", "").strip() or None,
                    specialty=request.form.get("specialty", "").strip() or None,
                    email=request.form.get("email", "").strip() or None,
                    phone=request.form.get("phone", "").strip() or None,
                    address_line_1=request.form.get("address_line_1", "").strip() or None,
                    address_line_2=request.form.get("address_line_2", "").strip() or None,
                    city=request.form.get("city", "").strip() or None,
                    state=request.form.get("state", "").strip() or None,
                    postal_code=request.form.get("postal_code", "").strip() or None,
                    is_active=bool(request.form.get("is_active")),
                    notes=request.form.get("notes", "").strip() or None,
                )
            )
        flash("Contractor added.")
        return redirect(url_for("settings", section="contractors"))

    @app.post("/contractors/<int:contractor_id>")
    def update_contractor(contractor_id: int):
        with get_session() as session:
            contractor = session.get(Contractor, contractor_id)
            if contractor is None:
                flash("Contractor not found.")
                return redirect(url_for("settings", section="contractors"))

            contractor.name = request.form["name"].strip()
            contractor.company_name = request.form.get("company_name", "").strip() or None
            contractor.specialty = request.form.get("specialty", "").strip() or None
            contractor.email = request.form.get("email", "").strip() or None
            contractor.phone = request.form.get("phone", "").strip() or None
            contractor.address_line_1 = request.form.get("address_line_1", "").strip() or None
            contractor.address_line_2 = request.form.get("address_line_2", "").strip() or None
            contractor.city = request.form.get("city", "").strip() or None
            contractor.state = request.form.get("state", "").strip() or None
            contractor.postal_code = request.form.get("postal_code", "").strip() or None
            contractor.is_active = bool(request.form.get("is_active"))
            contractor.notes = request.form.get("notes", "").strip() or None

        flash("Contractor updated.")
        return redirect(url_for("settings", section="contractors"))

    @app.get("/departments")
    def departments():
        return redirect(url_for("settings", section="departments"))

    @app.post("/departments")
    def create_department():
        with get_session() as session:
            department = Department(
                name=request.form["name"].strip(),
                description=request.form.get("description", "").strip() or None,
            )
            add_default_job_fields(department)
            session.add(department)
        flash("Department created.")
        return redirect(url_for("settings", section="departments"))

    @app.post("/departments/<int:department_id>/job-fields")
    def create_job_detail_field(department_id: int):
        with get_session() as session:
            department = session.get(Department, department_id)
            if department is None:
                flash("Department not found.")
                return redirect(url_for("settings", section="departments"))

            label = request.form["label"].strip()
            if not label:
                flash("Field label is required.")
                return redirect(url_for("settings", section="departments"))

            next_sort_order = max((field.sort_order for field in department.job_fields), default=0) + 1
            department.job_fields.append(
                JobDetailField(
                    label=label,
                    field_type=request.form.get("field_type", "text"),
                    sort_order=next_sort_order,
                )
            )

        flash("Job detail field added.")
        return redirect(url_for("settings", section="departments"))

    @app.post("/ticket-types")
    def create_ticket_type():
        with get_session() as session:
            session.add(
                TicketType(
                    name=request.form["name"].strip(),
                    ticket_prefix=request.form.get("ticket_prefix", "").strip() or "T-",
                    description=request.form.get("description", "").strip() or None,
                )
            )
        flash("Ticket type created.")
        return redirect(url_for("settings", section="tickets"))

    @app.post("/ticket-types/<int:ticket_type_id>")
    def update_ticket_type(ticket_type_id: int):
        with get_session() as session:
            ticket_type = session.get(TicketType, ticket_type_id)
            if ticket_type is None:
                flash("Ticket type not found.")
                return redirect(url_for("settings", section="tickets"))

            ticket_type.name = request.form["name"].strip()
            ticket_type.ticket_prefix = request.form.get("ticket_prefix", "").strip() or "T-"
            ticket_type.description = request.form.get("description", "").strip() or None

        flash("Ticket type updated.")
        return redirect(url_for("settings", section="tickets"))

    @app.post("/ticket-types/<int:ticket_type_id>/fields")
    def create_ticket_detail_field(ticket_type_id: int):
        with get_session() as session:
            ticket_type = session.get(TicketType, ticket_type_id)
            if ticket_type is None:
                flash("Ticket type not found.")
                return redirect(url_for("settings", section="tickets"))

            label = request.form["label"].strip()
            if not label:
                flash("Field label is required.")
                return redirect(url_for("settings", section="tickets"))

            field_type = request.form.get("field_type", "text")
            if field_type not in FIELD_TYPES:
                field_type = "text"

            next_sort_order = max((field.sort_order for field in ticket_type.fields), default=0) + 1
            ticket_type.fields.append(
                TicketDetailField(
                    label=label,
                    field_type=field_type,
                    sort_order=next_sort_order,
                )
            )

        flash("Ticket field added.")
        return redirect(url_for("settings", section="tickets"))

    @app.get("/accounting")
    def accounting():
        with get_session() as session:
            accounts = session.query(Account).order_by(Account.account_type.asc(), Account.name.asc()).all()
            return render_template("accounting.html", accounts=accounts)

    @app.get("/finance")
    def finance():
        with get_session() as session:
            transactions = session.query(CashTransaction).order_by(
                CashTransaction.transaction_date.desc(),
                CashTransaction.id.desc(),
            ).all()
            accounts = session.query(Account).filter(Account.is_active == True).order_by(Account.name.asc()).all()
            income_total = transaction_total(transactions, "Income")
            expense_total = transaction_total(transactions, "Expense")
            return render_template(
                "finance.html",
                transactions=transactions,
                jobs=session.query(Job).order_by(Job.name.asc()).all(),
                accounts=accounts,
                income_total=income_total,
                expense_total=expense_total,
                tax_categories=TAX_CATEGORIES,
                tax_category_labels=TAX_CATEGORY_LABELS,
            )

    @app.post("/finance/transactions")
    def create_cash_transaction():
        transaction_type = request.form.get("transaction_type", "Expense")
        if transaction_type not in {"Income", "Expense"}:
            transaction_type = "Expense"

        with get_session() as session:
            session.add(
                CashTransaction(
                    transaction_type=transaction_type,
                    transaction_date=parse_date(request.form["transaction_date"]),
                    amount=money(request.form["amount"]),
                    category=request.form.get("category", "").strip() or None,
                    tax_category=clean_tax_category(request.form.get("tax_category")),
                    contact_name=request.form.get("contact_name", "").strip() or None,
                    reference=request.form.get("reference", "").strip() or None,
                    method=request.form.get("method", "").strip() or None,
                    account_id=int(request.form["account_id"]) if request.form.get("account_id") else None,
                    job_id=optional_int(request.form.get("job_id")),
                    notes=request.form.get("notes", "").strip() or None,
                )
            )

        flash(f"{transaction_type} recorded.")
        return redirect(url_for("finance"))

    @app.post("/accounting/accounts")
    def create_account():
        with get_session() as session:
            session.add(
                Account(
                    name=request.form["name"].strip(),
                    account_type=request.form["account_type"],
                    detail_type=request.form.get("detail_type", "").strip() or None,
                    opening_balance=money(request.form.get("opening_balance", "0")),
                    description=request.form.get("description", "").strip() or None,
                    is_active=bool(request.form.get("is_active")),
                )
            )
        flash("Account created.")
        return redirect(url_for("accounting"))

    @app.post("/accounting/accounts/<int:account_id>")
    def update_account(account_id: int):
        with get_session() as session:
            account = session.get(Account, account_id)
            if account is None:
                flash("Account not found.")
                return redirect(url_for("accounting"))

            account.name = request.form["name"].strip()
            account.account_type = request.form["account_type"]
            account.detail_type = request.form.get("detail_type", "").strip() or None
            account.opening_balance = money(request.form.get("opening_balance", "0"))
            account.description = request.form.get("description", "").strip() or None
            account.is_active = bool(request.form.get("is_active"))

        flash("Account updated.")
        return redirect(url_for("accounting"))

    @app.get("/reports")
    def reports():
        with get_session() as session:
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("reports.html", company=company, **build_reports_context(session, request.args))

    @app.get("/reports/tax")
    def tax_report():
        year = int(request.args.get("year", date.today().year))
        basis = clean_tax_basis(request.args.get("basis"))
        with get_session() as session:
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("tax_report.html", company=company, **build_tax_report_context(session, year, basis))

    @app.get("/reports/print")
    def print_reports():
        with get_session() as session:
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("reports_print.html", company=company, **build_reports_context(session, request.args))

    @app.get("/reports/tax/print")
    def print_tax_report():
        year = int(request.args.get("year", date.today().year))
        basis = clean_tax_basis(request.args.get("basis"))
        with get_session() as session:
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("tax_report_print.html", company=company, **build_tax_report_context(session, year, basis))

    @app.get("/customers")
    def customers():
        with get_session() as session:
            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            return render_template("customers.html", customers=customers)

    @app.post("/customers")
    def create_customer():
        with get_session() as session:
            session.add(
                Customer(
                    name=request.form["name"].strip(),
                    email=request.form.get("email", "").strip() or None,
                    phone=request.form.get("phone", "").strip() or None,
                    address_line_1=request.form.get("address_line_1", "").strip() or None,
                    address_line_2=request.form.get("address_line_2", "").strip() or None,
                    city=request.form.get("city", "").strip() or None,
                    state=request.form.get("state", "").strip() or None,
                    postal_code=request.form.get("postal_code", "").strip() or None,
                    notes=request.form.get("notes", "").strip() or None,
                )
            )
        flash("Customer added.")
        return redirect(url_for("customers"))

    @app.post("/customers/<int:customer_id>")
    def update_customer(customer_id: int):
        with get_session() as session:
            customer = session.get(Customer, customer_id)
            if customer is None:
                flash("Customer not found.")
                return redirect(url_for("customers"))

            customer.name = request.form["name"].strip()
            customer.email = request.form.get("email", "").strip() or None
            customer.phone = request.form.get("phone", "").strip() or None
            customer.notes = request.form.get("notes", "").strip() or None
            if "address_line_1" in request.form:
                for field in ("address_line_1", "address_line_2", "city", "state", "postal_code"):
                    setattr(customer, field, request.form.get(field, "").strip() or None)

        flash("Customer updated.")
        if request.form.get("next") == "detail":
            return redirect(url_for("customer_detail", customer_id=customer_id))
        return redirect(url_for("customers"))

    @app.get("/jobs")
    def jobs():
        with get_session() as session:
            jobs = session.query(Job).order_by(Job.due_date.asc(), Job.name.asc()).all()
            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            contractors = session.query(Contractor).filter(Contractor.is_active.is_(True)).order_by(Contractor.name.asc()).all()
            return render_template("jobs.html", jobs=jobs, customers=customers, departments=departments, contractors=contractors)

    @app.post("/jobs")
    def create_job():
        with get_session() as session:
            job = Job(
                customer_id=int(request.form["customer_id"]),
                department_id=int(request.form["department_id"]) if request.form.get("department_id") else None,
                name=request.form["name"].strip(),
                description=request.form.get("description", "").strip() or None,
                status=request.form["status"],
                due_date=parse_date(request.form.get("due_date", "")),
                estimated_amount=money(request.form.get("estimated_amount", "0")),
                actual_cost=money(request.form.get("actual_cost", "0")),
            )

            drawing_file = save_job_file(request.files.get("drawing_file"), "drawing")
            if drawing_file:
                job.drawing_filename, job.drawing_original_filename = drawing_file

            model_file = save_job_file(request.files.get("model_file"), "model")
            if model_file:
                job.model_filename, job.model_original_filename = model_file

            session.add(job)
            assign_job_contractors(session, job)
        flash("Job created.")
        return redirect(url_for("jobs"))

    @app.get("/jobs/<int:job_id>")
    def edit_job(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                flash("Job not found.")
                return redirect(url_for("jobs"))

            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            contractors = session.query(Contractor).filter(Contractor.is_active.is_(True)).order_by(Contractor.name.asc()).all()
            detail_fields = job.department.job_fields if job.department else []
            return render_template(
                "job_workspace.html",
                **workspace_context(session, job),
                job=job,
                customers=customers,
                departments=departments,
                contractors=contractors,
                detail_fields=detail_fields,
                detail_values=field_value_map(job),
            )

    @app.post("/jobs/<int:job_id>")
    def update_job(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                flash("Job not found.")
                return redirect(url_for("jobs"))

            job.customer_id = int(request.form["customer_id"])
            job.department_id = int(request.form["department_id"]) if request.form.get("department_id") else None
            job.name = request.form["name"].strip()
            job.description = request.form.get("description", "").strip() or None
            job.status = request.form["status"]
            job.due_date = parse_date(request.form.get("due_date", ""))
            job.estimated_amount = money(request.form.get("estimated_amount", "0"))
            job.actual_cost = money(request.form.get("actual_cost", "0"))
            assign_job_contractors(session, job)

            drawing_file = save_job_file(request.files.get("drawing_file"), "drawing")
            model_file = save_job_file(request.files.get("model_file"), "model")

            if drawing_file:
                delete_static_file(job.drawing_filename)
                job.drawing_filename, job.drawing_original_filename = drawing_file
            if model_file:
                delete_static_file(job.model_filename)
                job.model_filename, job.model_original_filename = model_file

            department = session.get(Department, job.department_id) if job.department_id else None
            if department:
                save_job_detail_values(job, list(department.job_fields))

        flash("Job updated.")
        return redirect(url_for("edit_job", job_id=job_id))

    @app.post("/jobs/<int:job_id>/files")
    def update_job_files(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                flash("Job not found.")
                return redirect(url_for("jobs"))

            drawing_file = save_job_file(request.files.get("drawing_file"), "drawing")
            model_file = save_job_file(request.files.get("model_file"), "model")

            if drawing_file:
                delete_static_file(job.drawing_filename)
                job.drawing_filename, job.drawing_original_filename = drawing_file
            if model_file:
                delete_static_file(job.model_filename)
                job.model_filename, job.model_original_filename = model_file

            if drawing_file or model_file:
                flash("Job files updated.")
            else:
                flash("Choose a drawing or model file to upload.")
        return redirect(url_for("jobs"))

    @app.get("/tickets")
    def tickets():
        with get_session() as session:
            tickets = session.query(Ticket).order_by(Ticket.due_date.asc(), Ticket.opened_date.desc()).all()
            ticket_types = session.query(TicketType).order_by(TicketType.name.asc()).all()
            default_ticket_type = ticket_types[0] if ticket_types else None
            employees = session.query(Employee).filter(Employee.is_active.is_(True)).order_by(Employee.name.asc()).all()
            contractors = session.query(Contractor).filter(Contractor.is_active.is_(True)).order_by(Contractor.name.asc()).all()
            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template(
                "tickets.html",
                tickets=tickets,
                ticket_types=ticket_types,
                default_ticket_type=default_ticket_type,
                next_ticket_numbers={ticket_type.id: next_ticket_number(session, ticket_type) for ticket_type in ticket_types},
                employees=employees,
                contractors=contractors,
                customers=customers,
                departments=departments,
                jobs=jobs,
                ticket_statuses=TICKET_STATUSES,
                ticket_priorities=TICKET_PRIORITIES,
                today=date.today(),
            )

    @app.post("/tickets")
    def create_ticket():
        with get_session() as session:
            ticket = Ticket(ticket_number=request.form["ticket_number"].strip() or "T-0001", opened_date=date.today(), subject="")
            ticket_type = apply_ticket_form(session, ticket)
            if not request.form.get("ticket_number", "").strip():
                ticket.ticket_number = next_ticket_number(session, ticket_type)
            elif number_taken(session, Ticket, Ticket.ticket_number, ticket.ticket_number):
                flash(f"Ticket number {ticket.ticket_number} is already used. Leave it blank to get the next free number.")
                return redirect(url_for("tickets"))
            if ticket_type:
                save_ticket_detail_values(ticket, list(ticket_type.fields))
            session.add(ticket)
            session.flush()
            new_id = ticket.id
            sync_ticket_work(ticket)
        flash("Ticket created.")
        return redirect(url_for("edit_ticket", ticket_id=new_id))

    @app.get("/tickets/<int:ticket_id>")
    def edit_ticket(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                flash("Ticket not found.")
                return redirect(url_for("tickets"))

            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            employees = session.query(Employee).filter(Employee.is_active.is_(True)).order_by(Employee.name.asc()).all()
            contractors = session.query(Contractor).filter(Contractor.is_active.is_(True)).order_by(Contractor.name.asc()).all()
            ticket_types = session.query(TicketType).order_by(TicketType.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            detail_fields = ticket.ticket_type_record.fields if ticket.ticket_type_record else []
            return render_template(
                "ticket_edit.html",
                ticket=ticket,
                ticket_types=ticket_types,
                employees=employees,
                contractors=contractors,
                customers=customers,
                departments=departments,
                jobs=jobs,
                next_ticket_numbers={ticket_type.id: next_ticket_number(session, ticket_type) for ticket_type in ticket_types},
                ticket_statuses=TICKET_STATUSES,
                ticket_priorities=TICKET_PRIORITIES,
                detail_fields=detail_fields,
                detail_values=ticket_detail_value_map(ticket),
                links=ticket_connections(session, ticket),
                **workspace_context_for_ticket(session, ticket),
            )

    @app.post("/tickets/<int:ticket_id>")
    def update_ticket(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                flash("Ticket not found.")
                return redirect(url_for("tickets"))

            ticket.ticket_number = request.form["ticket_number"].strip() or ticket.ticket_number
            ticket_type = apply_ticket_form(session, ticket)
            if ticket_type:
                save_ticket_detail_values(ticket, list(ticket_type.fields))
            sync_ticket_work(ticket)

        flash("Ticket updated.")
        return redirect(url_for("edit_ticket", ticket_id=ticket_id))

    @app.get("/quotes")
    def quotes():
        with get_session() as session:
            quotes = session.query(Quote).order_by(Quote.issue_date.desc()).all()
            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template(
                "quotes.html",
                quotes=quotes,
                customers=customers,
                departments=departments,
                jobs=jobs,
                draft_number=next_quote_number(session),
                quote_total=quote_total,
            )

    @app.post("/quotes")
    def create_quote():
        descriptions = request.form.getlist("item_description")
        quantities = request.form.getlist("item_quantity")
        prices = request.form.getlist("item_unit_price")

        with get_session() as session:
            quote_number = request.form["quote_number"].strip()
            if number_taken(session, Quote, Quote.quote_number, quote_number):
                flash(f"Quote number {quote_number} is already used. The next free number is {next_quote_number(session)}.")
                return redirect(url_for("quotes"))
            quote = Quote(
                customer_id=int(request.form["customer_id"]),
                department_id=int(request.form["department_id"]) if request.form.get("department_id") else None,
                job_id=int(request.form["job_id"]) if request.form.get("job_id") else None,
                quote_number=request.form["quote_number"].strip(),
                issue_date=parse_date(request.form["issue_date"]),
                valid_until=parse_date(request.form.get("valid_until", "")),
                status=request.form["status"],
                tax_rate=tax_rate_from_form(),
                notes=request.form.get("notes", "").strip() or None,
            )

            session.add(quote)
            apply_line_items(session, quote, QuoteLineItem)
            quote.images.extend(save_work_images(request.files.getlist("work_images")))
        flash("Quote created.")
        return redirect(url_for("quotes"))

    @app.get("/quotes/<int:quote_id>")
    def edit_quote(quote_id: int):
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                flash("Quote not found.")
                return redirect(url_for("quotes"))

            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template(
                "quote_edit.html",
                quote=quote,
                customers=customers,
                departments=departments,
                jobs=jobs,
                quote_total=quote_total,
            )

    @app.get("/quotes/<int:quote_id>/print")
    def print_quote(quote_id: int):
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                flash("Quote not found.")
                return redirect(url_for("quotes"))
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template("quote_print.html", quote=quote, company=company, quote_total=quote_total)

    @app.post("/quotes/<int:quote_id>")
    def update_quote(quote_id: int):
        descriptions = request.form.getlist("item_description")
        quantities = request.form.getlist("item_quantity")
        prices = request.form.getlist("item_unit_price")

        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                flash("Quote not found.")
                return redirect(url_for("quotes"))

            quote_number = request.form["quote_number"].strip()
            if number_taken(session, Quote, Quote.quote_number, quote_number, exclude_id=quote.id):
                flash(f"Quote number {quote_number} is already used by another quote. Nothing was saved.")
                return redirect(url_for("edit_quote", quote_id=quote_id))
            quote.customer_id = int(request.form["customer_id"])
            quote.department_id = int(request.form["department_id"]) if request.form.get("department_id") else None
            quote.job_id = int(request.form["job_id"]) if request.form.get("job_id") else None
            quote.quote_number = request.form["quote_number"].strip()
            quote.issue_date = parse_date(request.form["issue_date"])
            quote.valid_until = parse_date(request.form.get("valid_until", ""))
            quote.status = request.form["status"]
            quote.tax_rate = tax_rate_from_form()
            quote.notes = request.form.get("notes", "").strip() or None
            apply_line_items(session, quote, QuoteLineItem)

            quote.images.extend(save_work_images(request.files.getlist("work_images")))

        flash("Quote updated.")
        return redirect(url_for("edit_quote", quote_id=quote_id))

    @app.get("/invoices")
    def invoices():
        with get_session() as session:
            invoices = session.query(Invoice).order_by(Invoice.issue_date.desc()).all()
            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template(
                "invoices.html",
                invoices=invoices,
                customers=customers,
                departments=departments,
                jobs=jobs,
                draft_number=next_invoice_number(session),
                invoice_total=invoice_total,
                invoice_paid=invoice_paid,
            )

    @app.post("/invoices")
    def create_invoice():
        descriptions = request.form.getlist("item_description")
        quantities = request.form.getlist("item_quantity")
        prices = request.form.getlist("item_unit_price")

        with get_session() as session:
            invoice_number = request.form["invoice_number"].strip()
            if number_taken(session, Invoice, Invoice.invoice_number, invoice_number):
                flash(f"Invoice number {invoice_number} is already used. The next free number is {next_invoice_number(session)}.")
                return redirect(url_for("invoices"))
            invoice = Invoice(
                customer_id=int(request.form["customer_id"]),
                department_id=int(request.form["department_id"]) if request.form.get("department_id") else None,
                job_id=int(request.form["job_id"]) if request.form.get("job_id") else None,
                invoice_number=request.form["invoice_number"].strip(),
                issue_date=parse_date(request.form["issue_date"]),
                due_date=parse_date(request.form["due_date"]),
                status=clean_ticket_choice(request.form.get("status"), INVOICE_STATUS_CHOICES, "Draft"),
                tax_rate=tax_rate_from_form(),
                notes=request.form.get("notes", "").strip() or None,
            )

            session.add(invoice)
            apply_line_items(session, invoice, InvoiceLineItem)
            invoice.images.extend(save_work_images(request.files.getlist("work_images")))
        flash("Invoice created.")
        return redirect(url_for("invoices"))

    @app.get("/invoices/<int:invoice_id>")
    def edit_invoice(invoice_id: int):
        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                flash("Invoice not found.")
                return redirect(url_for("invoices"))

            customers = session.query(Customer).order_by(Customer.name.asc()).all()
            departments = session.query(Department).order_by(Department.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            tickets = [t for t in session.query(Ticket).order_by(Ticket.opened_date.desc()).all()
                       if t.customer_id in (None, invoice.customer_id) or t.id == invoice.ticket_id]
            return render_template(
                "invoice_edit.html",
                invoice=invoice,
                customers=customers,
                departments=departments,
                jobs=jobs,
                tickets=tickets,
                invoice_total=invoice_total,
                invoice_paid=invoice_paid,
            )

    @app.get("/invoices/<int:invoice_id>/print")
    def print_invoice(invoice_id: int):
        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                flash("Invoice not found.")
                return redirect(url_for("invoices"))
            company = session.get(CompanySettings, 1) or CompanySettings(id=1, company_name="OpenBooks")
            return render_template(
                "invoice_print.html",
                invoice=invoice,
                company=company,
                invoice_total=invoice_total,
                invoice_paid=invoice_paid,
            )

    @app.post("/invoices/<int:invoice_id>")
    def update_invoice(invoice_id: int):
        descriptions = request.form.getlist("item_description")
        quantities = request.form.getlist("item_quantity")
        prices = request.form.getlist("item_unit_price")

        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                flash("Invoice not found.")
                return redirect(url_for("invoices"))

            invoice_number = request.form["invoice_number"].strip()
            if number_taken(session, Invoice, Invoice.invoice_number, invoice_number, exclude_id=invoice.id):
                flash(f"Invoice number {invoice_number} is already used by another invoice. Nothing was saved.")
                return redirect(url_for("edit_invoice", invoice_id=invoice_id))
            invoice.customer_id = int(request.form["customer_id"])
            invoice.department_id = int(request.form["department_id"]) if request.form.get("department_id") else None
            invoice.job_id = int(request.form["job_id"]) if request.form.get("job_id") else None
            if "ticket_id" in request.form:
                ticket = session.get(Ticket, optional_int(request.form.get("ticket_id")) or 0)
                if ticket is not None and ticket.customer_id not in (None, invoice.customer_id):
                    flash(f"Ticket {ticket.ticket_number} is for {ticket.customer.name}, so it wasn't linked to this invoice.")
                else:
                    invoice.ticket_id = ticket.id if ticket else None
            invoice.invoice_number = request.form["invoice_number"].strip()
            invoice.issue_date = parse_date(request.form["issue_date"])
            invoice.due_date = parse_date(request.form["due_date"])
            invoice.status = clean_ticket_choice(request.form.get("status"), INVOICE_STATUS_CHOICES, "Draft")
            invoice.tax_rate = tax_rate_from_form()
            invoice.notes = request.form.get("notes", "").strip() or None
            apply_line_items(session, invoice, InvoiceLineItem)

            invoice.images.extend(save_work_images(request.files.getlist("work_images")))

        flash("Invoice updated.")
        return redirect(url_for("edit_invoice", invoice_id=invoice_id))

    @app.get("/bills")
    def bills():
        with get_session() as session:
            bills = session.query(Bill).order_by(Bill.due_date.asc()).all()
            return render_template(
                "bills.html",
                bills=bills,
                jobs=session.query(Job).order_by(Job.name.asc()).all(),
                bill_paid=bill_paid,
                tax_categories=TAX_CATEGORIES,
                tax_category_labels=TAX_CATEGORY_LABELS,
            )

    @app.post("/bills")
    def create_bill():
        with get_session() as session:
            session.add(
                Bill(
                    vendor_name=request.form["vendor_name"].strip(),
                    reference=request.form.get("reference", "").strip() or None,
                    category=request.form.get("category", "").strip() or None,
                    tax_category=clean_tax_category(request.form.get("tax_category")),
                    amount=money(request.form["amount"]),
                    bill_date=parse_date(request.form.get("bill_date", "")) or parse_date(request.form["due_date"]),
                    due_date=parse_date(request.form["due_date"]),
                    status=clean_ticket_choice(request.form.get("status"), BILL_STATUS_CHOICES, "Open"),
                    job_id=optional_int(request.form.get("job_id")),
                    notes=request.form.get("notes", "").strip() or None,
                )
            )
        flash("Bill recorded.")
        return redirect(url_for("bills"))

    @app.get("/payments")
    def payments():
        with get_session() as session:
            payments = session.query(Payment).order_by(Payment.payment_date.desc()).all()
            invoices = session.query(Invoice).order_by(Invoice.invoice_number.asc()).all()
            bills = session.query(Bill).order_by(Bill.vendor_name.asc()).all()
            return render_template("payments.html", payments=payments, invoices=invoices, bills=bills)

    @app.post("/payments")
    def create_payment():
        payment_type = "AP" if request.form.get("payment_type") == "AP" else "AR"
        invoice_id = optional_int(request.form.get("invoice_id")) if payment_type == "AR" else None
        bill_id = optional_int(request.form.get("bill_id")) if payment_type == "AP" else None
        with get_session() as session:
            session.add(
                Payment(
                    payment_type=payment_type,
                    invoice_id=invoice_id,
                    bill_id=bill_id,
                    payment_date=parse_date(request.form["payment_date"]),
                    amount=money(request.form["amount"]),
                    method=request.form.get("method", "").strip() or None,
                    notes=request.form.get("notes", "").strip() or None,
                )
            )
        flash("Payment saved.")
        target = request.form.get("next", "")
        if target.startswith("/") and not target.startswith("//"):
            return redirect(target)
        return redirect(url_for("payments"))
