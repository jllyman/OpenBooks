"""Record management: customer pages, editing and deleting records, quote to
invoice, job costs, backups and CSV exports."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from flask import Response, current_app, flash, redirect, render_template, request, send_file, url_for

from .database import (
    BILL_STATUS_CHOICES,
    Bill,
    CashTransaction,
    Customer,
    Invoice,
    InvoiceLineItem,
    Job,
    Payment,
    Quote,
    QuoteLineItem,
    WorkEntry,
    WorkImage,
    bill_balance,
    bill_counts,
    copy_sqlite,
    get_session,
    invoice_balance,
    invoice_counts,
    invoice_paid,
    invoice_total,
    line_subtotal,
    money,
    next_invoice_number,
    sales_tax,
)

AUTO_BACKUPS_KEPT = 14
BACKUP_NAME = re.compile(r"^openbooks-(auto|manual|before-update)-[0-9a-z.-]+\.db$")


# ---------------------------------------------------------------- helpers

def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def optional_int(value: str | None) -> int | None:
    return int(value) if value else None


def form_text(name: str) -> str | None:
    return request.form.get(name, "").strip() or None


def safe_next(default: str) -> str:
    """Only follow a "next" that points inside OpenBooks."""
    target = request.form.get("next") or request.args.get("next") or ""
    return target if target.startswith("/") and not target.startswith("//") else default


def job_costs(job: Job) -> dict[str, Decimal]:
    """Money in and out for one job, from linked invoices, bills and expenses."""
    invoices = [invoice for invoice in job.invoices if invoice_counts(invoice)]
    bills = [bill for bill in job.bills if bill_counts(bill)]
    expenses = [t for t in job.cash_transactions if t.transaction_type == "Expense"]
    invoiced = sum((line_subtotal(invoice) for invoice in invoices), Decimal("0.00"))
    received = sum((invoice_paid(invoice) for invoice in invoices), Decimal("0.00"))
    bill_cost = sum((money(bill.amount) for bill in bills), Decimal("0.00"))
    expense_cost = sum((money(t.amount) for t in expenses), Decimal("0.00"))
    other_cost = money(job.actual_cost)
    total_cost = bill_cost + expense_cost + other_cost
    return {
        "estimate": money(job.estimated_amount),
        "invoiced": invoiced,
        "received": received,
        "bill_cost": bill_cost,
        "expense_cost": expense_cost,
        "other_cost": other_cost,
        "total_cost": total_cost,
        "profit": invoiced - total_cost,
    }


def delete_upload(filename: str | None, still_used: bool = False) -> None:
    """Remove an uploaded file ("uploads/<folder>/<file>") unless another
    record still points at it."""
    if not filename or still_used or not filename.startswith("uploads/"):
        return
    root = Path(current_app.config["UPLOADS_DIR"]).resolve()
    path = (root / filename.removeprefix("uploads/")).resolve()
    if root in path.parents and path.exists():
        path.unlink()


def upload_in_use(session, filename: str) -> bool:
    """True if any record still points at this uploaded file. Quotes, invoices
    and work entries can share one photo (converting copies the reference)."""
    for column in (WorkImage.filename, QuoteLineItem.image_filename, InvoiceLineItem.image_filename, WorkEntry.image_filename):
        if session.query(column).filter(column == filename).first() is not None:
            return True
    return False


def remove_work_images(session, images: list[WorkImage]) -> None:
    """Delete the records' files after the records themselves are gone."""
    names = [image.filename for image in images]
    for image in list(images):
        session.delete(image)
    session.flush()
    for name in names:
        delete_upload(name, still_used=upload_in_use(session, name))


def line_images(document) -> list[str]:
    return [item.image_filename for item in document.line_items if item.image_filename]


def delete_unused(session, names) -> None:
    session.flush()
    for name in set(names):
        delete_upload(name, still_used=upload_in_use(session, name))


# ---------------------------------------------------------------- backups

def backups_dir() -> Path:
    """Backups of the company file that is open now."""
    path = Path(current_app.config.get("BACKUP_DIR") or Path(current_app.config["DATA_DIR"]) / "backups")
    path.mkdir(parents=True, exist_ok=True)
    return path


def copy_database(source: Path, target: Path) -> None:
    """Consistent copy of a SQLite file, even while it is open."""
    copy_sqlite(source, target)


def auto_backup(data_dir: Path, database_path: Path, folder: Path | None = None) -> Path | None:
    """Once a day, before OpenBooks opens the database, keep a copy of it.
    Only the newest AUTO_BACKUPS_KEPT automatic copies are kept."""
    if not database_path.exists():
        return None
    folder = folder or data_dir / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"openbooks-auto-{date.today():%Y-%m-%d}.db"
    if not target.exists():
        copy_database(database_path, target)
    autos = sorted(folder.glob("openbooks-auto-*.db"))
    for old in autos[:-AUTO_BACKUPS_KEPT]:
        old.unlink()
    return target


# ---------------------------------------------------------------- CSV

def csv_response(filename: str, header: list[str], rows) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    return Response(
        "\ufeff" + buffer.getvalue(),  # BOM so Excel reads it as UTF-8
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def register_record_routes(app):
    app.jinja_env.globals.update(job_costs=job_costs, line_subtotal=line_subtotal, sales_tax=sales_tax)

    @app.context_processor
    def inject_today():
        return {"today": date.today()}

    # ------------------------------------------------------------ customers
    @app.get("/customers/<int:customer_id>")
    def customer_detail(customer_id: int):
        with get_session() as session:
            customer = session.get(Customer, customer_id)
            if customer is None:
                flash("Customer not found.")
                return redirect(url_for("customers"))
            invoices = sorted(customer.invoices, key=lambda i: i.issue_date, reverse=True)
            payments = sorted(
                (p for invoice in customer.invoices for p in invoice.payments if p.payment_type == "AR"),
                key=lambda p: p.payment_date,
                reverse=True,
            )
            counted = [invoice for invoice in invoices if invoice_counts(invoice)]
            summary = {
                "billed": sum((invoice_total(i) for i in counted), Decimal("0.00")),
                "paid": sum((p.amount for p in payments), Decimal("0.00")),
                "balance": sum((invoice_balance(i) for i in counted), Decimal("0.00")),
            }
            return render_template(
                "customer_detail.html",
                customer=customer,
                invoices=invoices,
                quotes=sorted(customer.quotes, key=lambda q: q.issue_date, reverse=True),
                jobs=customer.jobs,
                tickets=customer.tickets,
                payments=payments,
                summary=summary,
                invoice_total=invoice_total,
            )

    @app.post("/customers/<int:customer_id>/delete")
    def delete_customer(customer_id: int):
        with get_session() as session:
            customer = session.get(Customer, customer_id)
            if customer is None:
                return redirect(url_for("customers"))
            linked = len(customer.jobs) + len(customer.quotes) + len(customer.invoices) + len(customer.tickets) + len(customer.appointments)
            if linked:
                flash(f"{customer.name} has {linked} jobs, quotes, invoices, tickets or appointments, so it can't be deleted. Delete or move those first.")
                return redirect(url_for("customer_detail", customer_id=customer_id))
            name = customer.name
            session.delete(customer)
        flash(f"Customer {name} deleted.")
        return redirect(url_for("customers"))

    # ------------------------------------------------------------ jobs
    @app.post("/jobs/<int:job_id>/delete")
    def delete_job(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return redirect(url_for("jobs"))
            linked = len(job.quotes) + len(job.invoices) + len(job.tickets) + len(job.bills) + len(job.cash_transactions) + len(job.work_entries)
            if linked:
                flash(f"This job is linked to {linked} quotes, invoices, tickets, work entries, bills or expenses, so it can't be deleted. Set it to Cancelled instead.")
                return redirect(url_for("edit_job", job_id=job_id))
            delete_upload(job.drawing_filename)
            delete_upload(job.model_filename)
            for value in list(job.detail_values):
                session.delete(value)
            job.contractors.clear()
            for appointment in list(job.appointments):
                appointment.job_id = None  # keep the visit on the calendar
            name = job.name
            session.delete(job)
        flash(f"Job {name} deleted.")
        return redirect(url_for("jobs"))

    # ------------------------------------------------------------ quotes
    @app.post("/quotes/<int:quote_id>/delete")
    def delete_quote(quote_id: int):
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                return redirect(url_for("quotes"))
            number = quote.quote_number
            photos = line_images(quote)
            for invoice in session.query(Invoice).filter(Invoice.quote_id == quote.id):
                invoice.quote_id = None
            remove_work_images(session, quote.images)
            session.delete(quote)
            delete_unused(session, photos)
        flash(f"Quote {number} deleted.")
        return redirect(url_for("quotes"))

    @app.post("/quotes/<int:quote_id>/convert")
    def convert_quote(quote_id: int):
        with get_session() as session:
            quote = session.get(Quote, quote_id)
            if quote is None:
                flash("Quote not found.")
                return redirect(url_for("quotes"))
            from .database import get_company_settings

            today = date.today()
            days = get_company_settings(session).default_payment_days or 30
            invoice = Invoice(
                quote_id=quote.id,
                customer_id=quote.customer_id,
                department_id=quote.department_id,
                job_id=quote.job_id,
                invoice_number=next_invoice_number(session),
                issue_date=today,
                due_date=today + timedelta(days=days),
                status="Draft",
                tax_rate=quote.tax_rate or 0,
                notes=quote.notes,
            )
            for item in quote.line_items:
                invoice.line_items.append(
                    InvoiceLineItem(description=item.description, quantity=item.quantity, unit_price=item.unit_price,
                                    image_filename=item.image_filename)
                )
            for image in quote.images:
                invoice.images.append(
                    WorkImage(filename=image.filename, original_filename=image.original_filename, caption=image.caption)
                )
            if quote.status in {"Draft", "Sent"}:
                quote.status = "Accepted"
            session.add(invoice)
            session.flush()
            invoice_id, number = invoice.id, invoice.invoice_number
        flash(f"Draft invoice {number} created from the quote. Check the dates, then set it to Sent.")
        return redirect(url_for("edit_invoice", invoice_id=invoice_id))

    # ------------------------------------------------------------ invoices
    @app.post("/invoices/<int:invoice_id>/delete")
    def delete_invoice(invoice_id: int):
        with get_session() as session:
            invoice = session.get(Invoice, invoice_id)
            if invoice is None:
                return redirect(url_for("invoices"))
            if invoice.status != "Draft" or invoice.payments:
                flash("Only draft invoices with no payments can be deleted. Set this one to Void instead, so your records stay complete.")
                return redirect(url_for("edit_invoice", invoice_id=invoice_id))
            number = invoice.invoice_number
            photos = line_images(invoice)
            for entry in list(invoice.work_entries):
                entry.invoice_id = None  # the work can be billed again
            remove_work_images(session, invoice.images)
            session.delete(invoice)
            delete_unused(session, photos)
        flash(f"Invoice {number} deleted.")
        return redirect(url_for("invoices"))

    # ------------------------------------------------------------ bills
    @app.get("/bills/<int:bill_id>")
    def edit_bill(bill_id: int):
        from .routes import TAX_CATEGORIES

        with get_session() as session:
            bill = session.get(Bill, bill_id)
            if bill is None:
                flash("Bill not found.")
                return redirect(url_for("bills"))
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template("bill_edit.html", bill=bill, jobs=jobs, tax_categories=TAX_CATEGORIES, today=date.today())

    @app.post("/bills/<int:bill_id>")
    def update_bill(bill_id: int):
        from .routes import clean_tax_category

        with get_session() as session:
            bill = session.get(Bill, bill_id)
            if bill is None:
                return redirect(url_for("bills"))
            bill.vendor_name = request.form["vendor_name"].strip()
            bill.reference = form_text("reference")
            bill.category = form_text("category")
            bill.tax_category = clean_tax_category(request.form.get("tax_category"))
            bill.amount = money(request.form["amount"])
            bill.due_date = parse_date(request.form["due_date"])
            bill.bill_date = parse_date(request.form.get("bill_date")) or bill.due_date
            status = request.form.get("status")
            bill.status = status if status in BILL_STATUS_CHOICES else "Open"
            bill.job_id = optional_int(request.form.get("job_id"))
            bill.notes = form_text("notes")
        flash("Bill updated.")
        return redirect(url_for("edit_bill", bill_id=bill_id))

    @app.post("/bills/<int:bill_id>/delete")
    def delete_bill(bill_id: int):
        with get_session() as session:
            bill = session.get(Bill, bill_id)
            if bill is None:
                return redirect(url_for("bills"))
            if bill.payments:
                flash("This bill has payments recorded, so it can't be deleted. Set it to Void instead, or delete the payments first.")
                return redirect(url_for("edit_bill", bill_id=bill_id))
            session.delete(bill)
        flash("Bill deleted.")
        return redirect(url_for("bills"))

    # ------------------------------------------------------------ payments
    @app.get("/payments/<int:payment_id>")
    def edit_payment(payment_id: int):
        with get_session() as session:
            payment = session.get(Payment, payment_id)
            if payment is None:
                flash("Payment not found.")
                return redirect(url_for("payments"))
            invoices = session.query(Invoice).order_by(Invoice.invoice_number.asc()).all()
            bills = session.query(Bill).order_by(Bill.vendor_name.asc()).all()
            return render_template("payment_edit.html", payment=payment, invoices=invoices, bills=bills)

    @app.post("/payments/<int:payment_id>")
    def update_payment(payment_id: int):
        with get_session() as session:
            payment = session.get(Payment, payment_id)
            if payment is None:
                return redirect(url_for("payments"))
            payment.payment_type = "AP" if request.form.get("payment_type") == "AP" else "AR"
            payment.invoice_id = optional_int(request.form.get("invoice_id")) if payment.payment_type == "AR" else None
            payment.bill_id = optional_int(request.form.get("bill_id")) if payment.payment_type == "AP" else None
            payment.payment_date = parse_date(request.form["payment_date"])
            payment.amount = money(request.form["amount"])
            payment.method = form_text("method")
            payment.notes = form_text("notes")
        flash("Payment updated.")
        return redirect(url_for("payments"))

    @app.post("/payments/<int:payment_id>/delete")
    def delete_payment(payment_id: int):
        with get_session() as session:
            payment = session.get(Payment, payment_id)
            if payment is not None:
                session.delete(payment)
        flash("Payment deleted.")
        return redirect(safe_next(url_for("payments")))

    # ------------------------------------------------------------ income & expenses
    @app.get("/finance/transactions/<int:transaction_id>")
    def edit_cash_transaction(transaction_id: int):
        from .routes import TAX_CATEGORIES
        from .database import Account

        with get_session() as session:
            transaction = session.get(CashTransaction, transaction_id)
            if transaction is None:
                flash("Entry not found.")
                return redirect(url_for("finance"))
            accounts = session.query(Account).order_by(Account.name.asc()).all()
            jobs = session.query(Job).order_by(Job.name.asc()).all()
            return render_template(
                "transaction_edit.html", transaction=transaction, accounts=accounts, jobs=jobs, tax_categories=TAX_CATEGORIES
            )

    @app.post("/finance/transactions/<int:transaction_id>")
    def update_cash_transaction(transaction_id: int):
        from .routes import clean_tax_category

        with get_session() as session:
            transaction = session.get(CashTransaction, transaction_id)
            if transaction is None:
                return redirect(url_for("finance"))
            kind = request.form.get("transaction_type")
            transaction.transaction_type = kind if kind in {"Income", "Expense"} else "Expense"
            transaction.transaction_date = parse_date(request.form["transaction_date"])
            transaction.amount = money(request.form["amount"])
            transaction.category = form_text("category")
            transaction.tax_category = clean_tax_category(request.form.get("tax_category"))
            transaction.contact_name = form_text("contact_name")
            transaction.reference = form_text("reference")
            transaction.method = form_text("method")
            transaction.account_id = optional_int(request.form.get("account_id"))
            transaction.job_id = optional_int(request.form.get("job_id"))
            transaction.notes = form_text("notes")
        flash("Entry updated.")
        return redirect(url_for("finance"))

    @app.post("/finance/transactions/<int:transaction_id>/delete")
    def delete_cash_transaction(transaction_id: int):
        with get_session() as session:
            transaction = session.get(CashTransaction, transaction_id)
            if transaction is not None:
                session.delete(transaction)
        flash("Entry deleted.")
        return redirect(url_for("finance"))

    # ------------------------------------------------------------ backups
    @app.get("/backups")
    def backups():
        files = sorted(backups_dir().glob("openbooks-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        rows = [
            {"name": p.name, "kind": "Automatic" if "-auto-" in p.name else ("Before update" if "-before-update-" in p.name else "Manual"),
             "when": datetime.fromtimestamp(p.stat().st_mtime), "size_kb": max(1, p.stat().st_size // 1024)}
            for p in files
        ]
        return render_template("backups.html", backups=rows, folder=str(backups_dir()), kept=AUTO_BACKUPS_KEPT)

    @app.post("/backups")
    def create_backup():
        target = backups_dir() / f"openbooks-manual-{datetime.now():%Y-%m-%d-%H%M%S}.db"
        copy_database(Path(current_app.config["DATABASE_PATH"]), target)
        flash(f"Backup saved: {target.name}")
        return redirect(url_for("backups"))

    @app.get("/backups/download/<name>")
    def download_backup(name: str):
        if not BACKUP_NAME.match(name) or not (backups_dir() / name).exists():
            flash("Backup not found.")
            return redirect(url_for("backups"))
        return send_file(backups_dir() / name, as_attachment=True, download_name=name)

    @app.get("/backups/full.zip")
    def download_full_backup():
        """Database plus every uploaded file (logos, drawings, work images)."""
        buffer = io.BytesIO()
        snapshot = backups_dir() / ".zip-snapshot.db"
        copy_database(Path(current_app.config["DATABASE_PATH"]), snapshot)
        try:
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.write(snapshot, "openbooks.db")
                uploads = Path(current_app.config["UPLOADS_DIR"])
                for path in uploads.rglob("*"):
                    if path.is_file():
                        archive.write(path, f"uploads/{path.relative_to(uploads).as_posix()}")
        finally:
            snapshot.unlink(missing_ok=True)
        buffer.seek(0)
        return send_file(
            buffer, mimetype="application/zip", as_attachment=True,
            download_name=f"OpenBooks-full-backup-{date.today():%Y-%m-%d}.zip",
        )

    # ------------------------------------------------------------ CSV exports
    @app.get("/export/<kind>.csv")
    def export_csv(kind: str):
        from .routes import TAX_CATEGORY_LABELS, invoice_status, bill_status

        with get_session() as session:
            if kind == "invoices":
                rows = [
                    [i.invoice_number, i.issue_date, i.due_date, i.customer.name, invoice_status(i),
                     line_subtotal(i), sales_tax(i), invoice_total(i), invoice_paid(i), invoice_balance(i),
                     i.job.name if i.job else ""]
                    for i in session.query(Invoice).order_by(Invoice.issue_date.asc())
                ]
                return csv_response("invoices.csv", ["Number", "Issued", "Due", "Customer", "Status", "Subtotal",
                                                     "Sales tax", "Total", "Paid", "Balance", "Job"], rows)
            if kind == "payments":
                rows = [
                    [p.payment_date, "Received" if p.payment_type == "AR" else "Paid out", p.amount,
                     p.invoice.invoice_number if p.invoice else "", p.invoice.customer.name if p.invoice else "",
                     p.bill.vendor_name if p.bill else "", p.method or "", p.notes or ""]
                    for p in session.query(Payment).order_by(Payment.payment_date.asc())
                ]
                return csv_response("payments.csv", ["Date", "Direction", "Amount", "Invoice", "Customer", "Vendor",
                                                     "Method", "Notes"], rows)
            if kind == "bills":
                rows = [
                    [b.bill_date or b.due_date, b.due_date, b.vendor_name, b.reference or "",
                     TAX_CATEGORY_LABELS.get(b.tax_category or "uncategorized", "Uncategorized"), b.amount,
                     bill_balance(b), bill_status(b), b.job.name if b.job else ""]
                    for b in session.query(Bill).order_by(Bill.due_date.asc())
                ]
                return csv_response("bills.csv", ["Bill date", "Due", "Vendor", "Reference", "Tax category", "Amount",
                                                  "Balance", "Status", "Job"], rows)
            if kind == "transactions":
                rows = [
                    [t.transaction_date, t.transaction_type, t.amount, t.contact_name or "", t.category or "",
                     TAX_CATEGORY_LABELS.get(t.tax_category or "uncategorized", "Uncategorized"), t.method or "",
                     t.reference or "", t.job.name if t.job else ""]
                    for t in session.query(CashTransaction).order_by(CashTransaction.transaction_date.asc())
                ]
                return csv_response("income-and-expenses.csv", ["Date", "Type", "Amount", "Contact", "Category",
                                                                "Tax category", "Method", "Reference", "Job"], rows)
            if kind == "customers":
                rows = [
                    [c.name, c.email or "", c.phone or "", c.address_line_1 or "", c.address_line_2 or "",
                     c.city or "", c.state or "", c.postal_code or ""]
                    for c in session.query(Customer).order_by(Customer.name.asc())
                ]
                return csv_response("customers.csv", ["Name", "Email", "Phone", "Address 1", "Address 2", "City",
                                                      "State", "ZIP"], rows)
        flash("Unknown export.")
        return redirect(url_for("reports"))
