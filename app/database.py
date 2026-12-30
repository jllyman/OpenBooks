from __future__ import annotations

import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Column, Date, DateTime, ForeignKey, Numeric, String, Table, Text, create_engine, func, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker


class Base(DeclarativeBase):
    pass


job_contractors = Table(
    "job_contractors",
    Base.metadata,
    Column("job_id", ForeignKey("jobs.id"), primary_key=True),
    Column("contractor_id", ForeignKey("contractors.id"), primary_key=True),
)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    email: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(40))
    address_line_1: Mapped[str | None] = mapped_column(String(160))
    address_line_2: Mapped[str | None] = mapped_column(String(160))
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(40))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)

    jobs: Mapped[list["Job"]] = relationship(back_populates="customer")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="customer")
    quotes: Mapped[list["Quote"]] = relationship(back_populates="customer")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="customer")
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="customer", order_by="Appointment.start_at")


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str | None] = mapped_column(Text)

    jobs: Mapped[list["Job"]] = relationship(back_populates="department")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="department")
    quotes: Mapped[list["Quote"]] = relationship(back_populates="department")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="department")
    job_fields: Mapped[list["JobDetailField"]] = relationship(
        back_populates="department",
        cascade="all, delete-orphan",
        order_by="JobDetailField.sort_order",
    )


class CompanySettings(Base):
    __tablename__ = "company_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_name: Mapped[str] = mapped_column(String(160), default="OpenBooks")
    logo_filename: Mapped[str | None] = mapped_column(String(240))
    ein: Mapped[str | None] = mapped_column(String(40))
    email: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(40))
    website: Mapped[str | None] = mapped_column(String(160))
    address_line_1: Mapped[str | None] = mapped_column(String(160))
    address_line_2: Mapped[str | None] = mapped_column(String(160))
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(40))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    theme_background: Mapped[str | None] = mapped_column(String(20), default="#f7f8fa")
    theme_paper: Mapped[str | None] = mapped_column(String(20), default="#ffffff")
    theme_ink: Mapped[str | None] = mapped_column(String(20), default="#1f2933")
    theme_muted: Mapped[str | None] = mapped_column(String(20), default="#64748b")
    theme_line: Mapped[str | None] = mapped_column(String(20), default="#d9e0e8")
    theme_accent: Mapped[str | None] = mapped_column(String(20), default="#2563eb")
    theme_accent_2: Mapped[str | None] = mapped_column(String(20), default="#0f766e")
    theme_warn: Mapped[str | None] = mapped_column(String(20), default="#b45309")
    app_font: Mapped[str | None] = mapped_column(String(40), default="system")
    app_density: Mapped[str | None] = mapped_column(String(40), default="compact")
    app_nav_layout: Mapped[str | None] = mapped_column(String(40), default="top")
    app_content_width: Mapped[str | None] = mapped_column(String(40), default="full")
    app_corner_radius: Mapped[int | None] = mapped_column(default=6)
    default_labor_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=0)
    default_tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), default=0)  # percent
    default_payment_days: Mapped[int | None] = mapped_column(default=30)
    # Sending email (Settings > Email). The password is encrypted for this
    # Windows user (see mailer.protect), never stored as plain text.
    smtp_host: Mapped[str | None] = mapped_column(String(160))
    smtp_port: Mapped[int | None] = mapped_column()
    smtp_security: Mapped[str | None] = mapped_column(String(20), default="ssl")
    smtp_username: Mapped[str | None] = mapped_column(String(160))
    smtp_password: Mapped[str | None] = mapped_column(Text)
    email_from_name: Mapped[str | None] = mapped_column(String(160))
    email_from: Mapped[str | None] = mapped_column(String(160))
    email_copy_self: Mapped[bool | None] = mapped_column(default=False)
    email_signature: Mapped[str | None] = mapped_column(Text)
    # Website quote requests (see web_intake.py). Token and private key are DPAPI-protected.
    intake_url: Mapped[str | None] = mapped_column(String(300))
    intake_token: Mapped[str | None] = mapped_column(Text)
    intake_secret_key: Mapped[str | None] = mapped_column(Text)
    intake_public_key: Mapped[str | None] = mapped_column(String(80))
    intake_form_secret: Mapped[str | None] = mapped_column(String(80))
    intake_prices: Mapped[str | None] = mapped_column(Text)
    intake_price_note: Mapped[str | None] = mapped_column(String(300))
    intake_auto: Mapped[bool | None] = mapped_column(default=True)
    intake_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    intake_error: Mapped[str | None] = mapped_column(String(300))
    intake_published_at: Mapped[datetime | None] = mapped_column(DateTime)
    intake_site_folder: Mapped[str | None] = mapped_column(String(400))  # the website's folder on this PC
    intake_folder_copied_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Phone app (see phone_sync.py). The private key and pairing secrets are DPAPI-protected.
    phone_enabled: Mapped[bool | None] = mapped_column(default=False)
    phone_secret_key: Mapped[str | None] = mapped_column(Text)
    phone_public_key: Mapped[str | None] = mapped_column(String(120))
    phone_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    phone_error: Mapped[str | None] = mapped_column(String(300))
    phone_snapshot_hash: Mapped[str | None] = mapped_column(String(64))
    phone_pair_id: Mapped[str | None] = mapped_column(String(40))
    phone_pair_secret: Mapped[str | None] = mapped_column(Text)
    phone_pair_token: Mapped[str | None] = mapped_column(Text)
    phone_pair_device: Mapped[str | None] = mapped_column(String(40))
    phone_pair_expires: Mapped[datetime | None] = mapped_column(DateTime)


class AppUser(Base):
    __tablename__ = "app_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(default=True)
    email: Mapped[str | None] = mapped_column(String(160))
    recovery_hash: Mapped[str | None] = mapped_column(String(255))  # one-time recovery code, hashed
    recovery_created_at: Mapped[datetime | None] = mapped_column(DateTime)


class PasswordResetCode(Base):
    """A 6-digit code emailed to a user who forgot their password."""

    __tablename__ = "password_reset_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"))
    code_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(default=0)
    used: Mapped[bool] = mapped_column(default=False)


class EmailLog(Base):
    """Every email OpenBooks tried to send, and whether it went."""

    __tablename__ = "email_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    kind: Mapped[str] = mapped_column(String(40))  # quote, invoice, reminder, test, password-reset
    record_id: Mapped[int | None] = mapped_column()
    to_address: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(240))
    ok: Mapped[bool] = mapped_column(default=True)
    error: Mapped[str | None] = mapped_column(Text)
    sent_by: Mapped[str | None] = mapped_column(String(120))


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    role: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(40))
    address_line_1: Mapped[str | None] = mapped_column(String(160))
    address_line_2: Mapped[str | None] = mapped_column(String(160))
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(40))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(default=True)
    notes: Mapped[str | None] = mapped_column(Text)


class Contractor(Base):
    __tablename__ = "contractors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    company_name: Mapped[str | None] = mapped_column(String(160))
    specialty: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(40))
    address_line_1: Mapped[str | None] = mapped_column(String(160))
    address_line_2: Mapped[str | None] = mapped_column(String(160))
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(40))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    jobs: Mapped[list["Job"]] = relationship(secondary=job_contractors, back_populates="contractors")


class TicketType(Base):
    __tablename__ = "ticket_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    ticket_prefix: Mapped[str] = mapped_column(String(20), default="T-")
    description: Mapped[str | None] = mapped_column(Text)

    tickets: Mapped[list["Ticket"]] = relationship(back_populates="ticket_type_record")
    fields: Mapped[list["TicketDetailField"]] = relationship(
        back_populates="ticket_type",
        cascade="all, delete-orphan",
        order_by="TicketDetailField.sort_order",
    )


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    account_type: Mapped[str] = mapped_column(String(40))
    detail_type: Mapped[str | None] = mapped_column(String(80))
    opening_balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True)
    cash_transactions: Mapped[list["CashTransaction"]] = relationship(back_populates="account")


class CashTransaction(Base):
    __tablename__ = "cash_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_type: Mapped[str] = mapped_column(String(20))
    transaction_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    category: Mapped[str | None] = mapped_column(String(80))
    tax_category: Mapped[str | None] = mapped_column(String(120))
    contact_name: Mapped[str | None] = mapped_column(String(140))
    reference: Mapped[str | None] = mapped_column(String(80))
    method: Mapped[str | None] = mapped_column(String(60))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    notes: Mapped[str | None] = mapped_column(Text)

    account: Mapped[Account | None] = relationship(back_populates="cash_transactions")
    job: Mapped["Job | None"] = relationship(back_populates="cash_transactions")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    name: Mapped[str] = mapped_column(String(140))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="Planned")
    due_date: Mapped[date | None] = mapped_column(Date)
    estimated_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    actual_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    drawing_filename: Mapped[str | None] = mapped_column(String(240))
    drawing_original_filename: Mapped[str | None] = mapped_column(String(240))
    model_filename: Mapped[str | None] = mapped_column(String(240))
    model_original_filename: Mapped[str | None] = mapped_column(String(240))

    customer: Mapped[Customer] = relationship(back_populates="jobs")
    department: Mapped[Department | None] = relationship(back_populates="jobs")
    detail_values: Mapped[list["JobDetailValue"]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    quotes: Mapped[list["Quote"]] = relationship(back_populates="job")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="job")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="job")
    contractors: Mapped[list[Contractor]] = relationship(secondary=job_contractors, back_populates="jobs")
    bills: Mapped[list["Bill"]] = relationship(back_populates="job")
    cash_transactions: Mapped[list[CashTransaction]] = relationship(back_populates="job")
    work_entries: Mapped[list["WorkEntry"]] = relationship(
        back_populates="job", order_by="(WorkEntry.entry_date, WorkEntry.id)"
    )
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="job", order_by="Appointment.start_at")


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_number: Mapped[str] = mapped_column(String(40), unique=True)
    ticket_type: Mapped[str] = mapped_column(String(40), default="Automotive")
    status: Mapped[str] = mapped_column(String(40), default="Open")
    priority: Mapped[str] = mapped_column(String(40), default="Normal")
    subject: Mapped[str] = mapped_column(String(160))
    ticket_type_id: Mapped[int | None] = mapped_column(ForeignKey("ticket_types.id"))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    requested_by: Mapped[str | None] = mapped_column(String(140))
    contact_phone: Mapped[str | None] = mapped_column(String(40))
    assigned_to: Mapped[str | None] = mapped_column(String(120))
    opened_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    completed_date: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    vehicle_year: Mapped[str | None] = mapped_column(String(20))
    vehicle_make: Mapped[str | None] = mapped_column(String(80))
    vehicle_model: Mapped[str | None] = mapped_column(String(80))
    vehicle_vin: Mapped[str | None] = mapped_column(String(40))
    vehicle_plate: Mapped[str | None] = mapped_column(String(40))
    vehicle_mileage: Mapped[str | None] = mapped_column(String(40))
    it_asset_tag: Mapped[str | None] = mapped_column(String(80))
    it_device_type: Mapped[str | None] = mapped_column(String(80))
    it_system: Mapped[str | None] = mapped_column(String(120))
    it_location: Mapped[str | None] = mapped_column(String(120))

    customer: Mapped[Customer | None] = relationship(back_populates="tickets")
    department: Mapped[Department | None] = relationship(back_populates="tickets")
    job: Mapped[Job | None] = relationship(back_populates="tickets")
    ticket_type_record: Mapped[TicketType | None] = relationship(back_populates="tickets")
    detail_values: Mapped[list["TicketDetailValue"]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
    )
    work_entries: Mapped[list["WorkEntry"]] = relationship(
        back_populates="ticket", order_by="(WorkEntry.entry_date, WorkEntry.id)"
    )
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="ticket", order_by="Appointment.start_at")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="ticket", order_by="Invoice.issue_date")

    @property
    def billed_invoices(self) -> list["Invoice"]:
        """Invoices for this ticket, not voided: linked to it, or holding its billed work."""
        found = set(self.invoices) | {e.invoice for e in self.work_entries if e.invoice is not None}
        return sorted((i for i in found if i.status != "Void"), key=lambda i: (i.issue_date, i.id))


class TicketDetailField(Base):
    __tablename__ = "ticket_detail_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_type_id: Mapped[int] = mapped_column(ForeignKey("ticket_types.id"))
    label: Mapped[str] = mapped_column(String(120))
    field_type: Mapped[str] = mapped_column(String(40), default="text")
    sort_order: Mapped[int] = mapped_column(default=0)

    ticket_type: Mapped[TicketType] = relationship(back_populates="fields")
    values: Mapped[list["TicketDetailValue"]] = relationship(
        back_populates="field",
        cascade="all, delete-orphan",
    )


class TicketDetailValue(Base):
    __tablename__ = "ticket_detail_values"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"))
    field_id: Mapped[int] = mapped_column(ForeignKey("ticket_detail_fields.id"))
    value: Mapped[str | None] = mapped_column(Text)

    ticket: Mapped[Ticket] = relationship(back_populates="detail_values")
    field: Mapped[TicketDetailField] = relationship(back_populates="values")


class JobDetailField(Base):
    __tablename__ = "job_detail_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    label: Mapped[str] = mapped_column(String(120))
    field_type: Mapped[str] = mapped_column(String(40), default="text")
    sort_order: Mapped[int] = mapped_column(default=0)

    department: Mapped[Department] = relationship(back_populates="job_fields")
    values: Mapped[list["JobDetailValue"]] = relationship(
        back_populates="field",
        cascade="all, delete-orphan",
    )


class JobDetailValue(Base):
    __tablename__ = "job_detail_values"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    field_id: Mapped[int] = mapped_column(ForeignKey("job_detail_fields.id"))
    value: Mapped[str | None] = mapped_column(Text)

    job: Mapped[Job] = relationship(back_populates="detail_values")
    field: Mapped[JobDetailField] = relationship(back_populates="values")


class Quote(Base):
    __tablename__ = "quotes"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    quote_number: Mapped[str] = mapped_column(String(40), unique=True)
    issue_date: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="Draft")
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)  # percent
    notes: Mapped[str | None] = mapped_column(Text)

    customer: Mapped[Customer] = relationship(back_populates="quotes")
    department: Mapped[Department | None] = relationship(back_populates="quotes")
    job: Mapped[Job | None] = relationship(back_populates="quotes")
    line_items: Mapped[list["QuoteLineItem"]] = relationship(
        back_populates="quote", cascade="all, delete-orphan"
    )
    images: Mapped[list["WorkImage"]] = relationship(back_populates="quote", cascade="all, delete-orphan")


class QuoteLineItem(Base):
    __tablename__ = "quote_line_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"))
    description: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=1)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)

    image_filename: Mapped[str | None] = mapped_column(String(240))

    quote: Mapped[Quote] = relationship(back_populates="line_items")


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    invoice_number: Mapped[str] = mapped_column(String(40), unique=True)
    issue_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="Draft")
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)  # percent
    notes: Mapped[str | None] = mapped_column(Text)
    quote_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))

    customer: Mapped[Customer] = relationship(back_populates="invoices")
    source_quote: Mapped[Quote | None] = relationship(foreign_keys=[quote_id])
    ticket: Mapped[Ticket | None] = relationship(back_populates="invoices")

    @property
    def linked_ticket(self) -> "Ticket | None":
        """The ticket this invoice bills: set directly, or (older invoices) the one
        ticket all its logged work came from."""
        if self.ticket is not None:
            return self.ticket
        tickets = {entry.ticket for entry in self.work_entries if entry.ticket is not None}
        return tickets.pop() if len(tickets) == 1 else None
    work_entries: Mapped[list["WorkEntry"]] = relationship(
        back_populates="invoice", order_by="(WorkEntry.entry_date, WorkEntry.id)"
    )
    department: Mapped[Department | None] = relationship(back_populates="invoices")
    job: Mapped[Job | None] = relationship(back_populates="invoices")
    line_items: Mapped[list["InvoiceLineItem"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )
    payments: Mapped[list["Payment"]] = relationship(back_populates="invoice")
    images: Mapped[list["WorkImage"]] = relationship(back_populates="invoice", cascade="all, delete-orphan")


class InvoiceLineItem(Base):
    __tablename__ = "invoice_line_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"))
    description: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=1)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)

    image_filename: Mapped[str | None] = mapped_column(String(240))

    invoice: Mapped[Invoice] = relationship(back_populates="line_items")


WORK_ENTRY_KINDS = ["Labor", "Part", "Note"]


class WorkEntry(Base):
    """One line of the work log: what a technician did, used or noted.

    Labor (hours x rate) and Part (qty x price) entries can be billed. Once an
    entry is put on an invoice, invoice_id points to it so it is never billed
    twice. Notes are never billed but can be reported on the invoice.
    The entry's job always follows its ticket's job.
    """

    __tablename__ = "work_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    entry_date: Mapped[date] = mapped_column(Date)
    technician: Mapped[str | None] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20), default="Note")
    description: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)  # hours for labor
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)  # rate for labor
    billable: Mapped[bool] = mapped_column(default=True)
    image_filename: Mapped[str | None] = mapped_column(String(240))

    job: Mapped[Job | None] = relationship(back_populates="work_entries")
    ticket: Mapped[Ticket | None] = relationship(back_populates="work_entries")
    invoice: Mapped[Invoice | None] = relationship(back_populates="work_entries")

    @property
    def amount(self) -> Decimal:
        if self.kind == "Note" or not self.billable:
            return Decimal("0.00")
        return money(Decimal(self.quantity or 0) * Decimal(self.unit_price or 0))


APPOINTMENT_STATUSES = ["Scheduled", "Done", "Cancelled", "No-show"]


class Appointment(Base):
    """A booked visit: when a technician works on a job or ticket for a customer."""

    __tablename__ = "appointments"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    technician: Mapped[str | None] = mapped_column(String(120))
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    location: Mapped[str | None] = mapped_column(String(240))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="Scheduled")
    reminded: Mapped[bool] = mapped_column(default=False)

    customer: Mapped[Customer | None] = relationship(back_populates="appointments")
    job: Mapped[Job | None] = relationship(back_populates="appointments")
    ticket: Mapped[Ticket | None] = relationship(back_populates="appointments")


class TimeOff(Base):
    """A technician is away or busy: no appointments should land here."""

    __tablename__ = "time_off"

    id: Mapped[int] = mapped_column(primary_key=True)
    technician: Mapped[str] = mapped_column(String(120))
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    reason: Mapped[str | None] = mapped_column(String(160))


class WebRequest(Base):
    """A quote request from the website form, opened and kept here."""

    __tablename__ = "web_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    ref: Mapped[str] = mapped_column(String(20), unique=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    fetched_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="New")  # New, Imported, Declined
    name: Mapped[str] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(40))
    email: Mapped[str | None] = mapped_column(String(160))
    summary: Mapped[str | None] = mapped_column(String(240))
    data: Mapped[str] = mapped_column(Text)  # the request as JSON; photos are files, listed in it
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    quote_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)

    customer: Mapped[Customer | None] = relationship()
    job: Mapped[Job | None] = relationship()
    ticket: Mapped[Ticket | None] = relationship()
    quote: Mapped[Quote | None] = relationship()


class PhoneDevice(Base):
    """A phone paired with this company file. It holds its own key, made on the phone."""

    __tablename__ = "phone_devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    public_key: Mapped[str] = mapped_column(String(120))  # the phone's P-256 key, base64
    token_hash: Mapped[str] = mapped_column(String(64))  # what the website checks; the token stays on the phone
    paired_at: Mapped[datetime] = mapped_column(DateTime)
    last_item_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    number_blocks: Mapped[list["NumberBlock"]] = relationship(back_populates="device", order_by="NumberBlock.start")
    items: Mapped[list["PhoneItem"]] = relationship(back_populates="device")


class NumberBlock(Base):
    """Quote or invoice numbers set aside for one phone, so it can give a customer
    the real number on the spot. OpenBooks never hands these out itself."""

    __tablename__ = "number_blocks"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("phone_devices.id"))
    kind: Mapped[str] = mapped_column(String(20))  # quote or invoice
    prefix: Mapped[str] = mapped_column(String(20))
    start: Mapped[int] = mapped_column()
    end: Mapped[int] = mapped_column()  # inclusive
    created_at: Mapped[datetime] = mapped_column(DateTime)

    device: Mapped[PhoneDevice] = relationship(back_populates="number_blocks")


class PhoneItem(Base):
    """Something made on a phone (customer, quote or invoice) and what became of it."""

    __tablename__ = "phone_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(String(40), unique=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("phone_devices.id"))
    kind: Mapped[str] = mapped_column(String(20))
    client_ref: Mapped[str | None] = mapped_column(String(40))
    made_at: Mapped[datetime | None] = mapped_column(DateTime)
    received_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20))  # Imported or Failed
    message: Mapped[str | None] = mapped_column(String(300))
    number: Mapped[str | None] = mapped_column(String(40))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    quote_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))

    device: Mapped[PhoneDevice] = relationship(back_populates="items")
    customer: Mapped[Customer | None] = relationship()
    quote: Mapped["Quote | None"] = relationship()
    invoice: Mapped["Invoice | None"] = relationship()


class WorkImage(Base):
    __tablename__ = "work_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    quote_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    filename: Mapped[str] = mapped_column(String(240))
    original_filename: Mapped[str | None] = mapped_column(String(240))
    caption: Mapped[str | None] = mapped_column(String(200))

    quote: Mapped[Quote | None] = relationship(back_populates="images")
    invoice: Mapped[Invoice | None] = relationship(back_populates="images")


class Bill(Base):
    __tablename__ = "bills"

    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_name: Mapped[str] = mapped_column(String(140))
    reference: Mapped[str | None] = mapped_column(String(60))
    category: Mapped[str | None] = mapped_column(String(80))
    tax_category: Mapped[str | None] = mapped_column(String(120))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    bill_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="Open")
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    notes: Mapped[str | None] = mapped_column(Text)

    payments: Mapped[list["Payment"]] = relationship(back_populates="bill")
    job: Mapped[Job | None] = relationship(back_populates="bills")


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_type: Mapped[str] = mapped_column(String(40))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    bill_id: Mapped[int | None] = mapped_column(ForeignKey("bills.id"))
    payment_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    method: Mapped[str | None] = mapped_column(String(60))
    notes: Mapped[str | None] = mapped_column(Text)

    invoice: Mapped[Invoice | None] = relationship(back_populates="payments")
    bill: Mapped[Bill | None] = relationship(back_populates="payments")


engine = None
SessionLocal = None


class DataNewerThanAppError(RuntimeError):
    """The company file was last opened by a newer OpenBooks than this one."""

    def __init__(self, data_version: str, app_version: str):
        super().__init__(
            f"This company file was last used by OpenBooks {data_version}, which is newer than this "
            f"copy ({app_version}). Install OpenBooks {data_version} or later to open it. "
            "Nothing was changed."
        )
        self.data_version = data_version
        self.app_version = app_version


class UpgradeFailedError(RuntimeError):
    """Upgrading the company file failed; it was put back as it was."""


class AppMeta(Base):
    """Small key/value table, e.g. which OpenBooks version last opened this file."""

    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str | None] = mapped_column(String(200))


def copy_sqlite(source: Path, target: Path) -> None:
    """Consistent copy of a SQLite file, even while it is open. sqlite3's
    "with" only commits, so close explicitly to release the files on Windows."""
    src = sqlite3.connect(source)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def read_data_version(database_path: Path) -> str | None:
    """Version of OpenBooks that last opened this file, or None if unknown."""
    connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT value FROM app_meta WHERE key = 'data_version'").fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None  # older files have no app_meta table
    finally:
        connection.close()


def init_db(database_path: Path, app_version: str = "0.0.0", backup_dir: Path | None = None) -> None:
    """Open the company file and bring its structure up to date.

    Data safety rules, in order:
    1. A file last used by a NEWER OpenBooks is refused untouched, so older
       code never edits data it does not understand.
    2. Before a different version changes the file, a full copy is saved as
       backups/openbooks-before-update-<old>-to-<new>.db.
    3. If any upgrade step fails, that copy is put back and the error is
       reported, so a half-upgraded file is never left behind.
    Upgrade steps only ever ADD tables, columns and default rows.
    """
    global engine, SessionLocal
    from .version import version_tuple

    existed = database_path.exists() and database_path.stat().st_size > 0
    data_version = read_data_version(database_path) if existed else None
    if data_version and version_tuple(data_version) > version_tuple(app_version):
        raise DataNewerThanAppError(data_version, app_version)

    backup = None
    if existed and data_version != app_version:
        folder = backup_dir or database_path.parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        label = f"{data_version}-to-{app_version}" if data_version else f"to-{app_version}"
        backup = folder / f"openbooks-before-update-{label}.db"
        if not backup.exists():
            copy_sqlite(database_path, backup)

    engine = create_engine(f"sqlite:///{database_path}", future=True)
    SessionLocal = sessionmaker(bind=engine, future=True)
    try:
        Base.metadata.create_all(engine)
        ensure_schema_compatibility()
        seed_default_accounts()
        seed_default_ticket_types()
        seed_default_job_fields()
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO app_meta (key, value) VALUES ('data_version', :v) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value"),
                {"v": app_version},
            )
    except Exception as exc:
        engine.dispose()  # close every connection before touching the file
        if backup is not None and backup.exists():
            # A plain file copy restores it byte for byte. A leftover journal
            # would belong to the half-upgraded file, so it must go too.
            Path(f"{database_path}-journal").unlink(missing_ok=True)
            shutil.copyfile(backup, database_path)
            raise UpgradeFailedError(
                f"OpenBooks {app_version} could not upgrade your company file, so it was put back "
                f"exactly as it was (from {backup.name}). Details: {exc}"
            ) from exc
        raise


def ensure_schema_compatibility() -> None:
    if engine is None:
        return

    inspector = inspect(engine)
    table_names = inspector.get_table_names()
    with engine.begin() as connection:
        if "quotes" in table_names:
            quote_columns = {column["name"] for column in inspector.get_columns("quotes")}
            if "department_id" not in quote_columns:
                connection.execute(text("ALTER TABLE quotes ADD COLUMN department_id INTEGER"))

        if "invoices" in table_names:
            invoice_columns = {column["name"] for column in inspector.get_columns("invoices")}
            if "department_id" not in invoice_columns:
                connection.execute(text("ALTER TABLE invoices ADD COLUMN department_id INTEGER"))

        if "jobs" in table_names:
            job_columns = {column["name"] for column in inspector.get_columns("jobs")}
            if "department_id" not in job_columns:
                connection.execute(text("ALTER TABLE jobs ADD COLUMN department_id INTEGER"))

            job_file_columns = {
                "drawing_filename": "VARCHAR(240)",
                "drawing_original_filename": "VARCHAR(240)",
                "model_filename": "VARCHAR(240)",
                "model_original_filename": "VARCHAR(240)",
            }
            for column_name, column_type in job_file_columns.items():
                if column_name not in job_columns:
                    connection.execute(text(f"ALTER TABLE jobs ADD COLUMN {column_name} {column_type}"))

        if "company_settings" in table_names:
            company_columns = {column["name"] for column in inspector.get_columns("company_settings")}
            if "ein" not in company_columns:
                connection.execute(text("ALTER TABLE company_settings ADD COLUMN ein VARCHAR(40)"))
            appearance_columns = {
                "theme_background": "VARCHAR(20)",
                "theme_paper": "VARCHAR(20)",
                "theme_ink": "VARCHAR(20)",
                "theme_muted": "VARCHAR(20)",
                "theme_line": "VARCHAR(20)",
                "theme_accent": "VARCHAR(20)",
                "theme_accent_2": "VARCHAR(20)",
                "theme_warn": "VARCHAR(20)",
                "app_font": "VARCHAR(40)",
                "app_density": "VARCHAR(40)",
                "app_nav_layout": "VARCHAR(40)",
                "app_content_width": "VARCHAR(40)",
                "app_corner_radius": "INTEGER",
            }
            for column_name, column_type in appearance_columns.items():
                if column_name not in company_columns:
                    connection.execute(text(f"ALTER TABLE company_settings ADD COLUMN {column_name} {column_type}"))

        if "bills" in table_names:
            bill_columns = {column["name"] for column in inspector.get_columns("bills")}
            if "tax_category" not in bill_columns:
                connection.execute(text("ALTER TABLE bills ADD COLUMN tax_category VARCHAR(120)"))
            if "bill_date" not in bill_columns:
                connection.execute(text("ALTER TABLE bills ADD COLUMN bill_date DATE"))
                connection.execute(text("UPDATE bills SET bill_date = due_date WHERE bill_date IS NULL"))
            # Partly paid and overdue are now worked out from payments and dates.
            connection.execute(text("UPDATE bills SET status = 'Open' WHERE status NOT IN ('Open', 'Paid', 'Void')"))

        if "invoices" in table_names:
            connection.execute(
                text("UPDATE invoices SET status = 'Sent' WHERE status NOT IN ('Draft', 'Sent', 'Paid', 'Void')")
            )

        if "cash_transactions" in table_names:
            transaction_columns = {column["name"] for column in inspector.get_columns("cash_transactions")}
            if "tax_category" not in transaction_columns:
                connection.execute(text("ALTER TABLE cash_transactions ADD COLUMN tax_category VARCHAR(120)"))

        if "tickets" in table_names:
            ticket_columns = {column["name"] for column in inspector.get_columns("tickets")}
            if "ticket_type_id" not in ticket_columns:
                connection.execute(text("ALTER TABLE tickets ADD COLUMN ticket_type_id INTEGER"))

        address_columns = {
            "address_line_1": "VARCHAR(160)",
            "address_line_2": "VARCHAR(160)",
            "city": "VARCHAR(80)",
            "state": "VARCHAR(40)",
            "postal_code": "VARCHAR(20)",
        }
        new_columns = {
            "invoices": {"tax_rate": "NUMERIC(6, 3) DEFAULT 0", "quote_id": "INTEGER", "ticket_id": "INTEGER"},
            "quote_line_items": {"image_filename": "VARCHAR(240)"},
            "invoice_line_items": {"image_filename": "VARCHAR(240)"},
            "company_settings": {
                "default_labor_rate": "NUMERIC(12, 2) DEFAULT 0",
                "default_tax_rate": "NUMERIC(6, 3) DEFAULT 0",
                "default_payment_days": "INTEGER DEFAULT 30",
                "smtp_host": "VARCHAR(160)",
                "smtp_port": "INTEGER",
                "smtp_security": "VARCHAR(20) DEFAULT 'ssl'",
                "smtp_username": "VARCHAR(160)",
                "smtp_password": "TEXT",
                "email_from_name": "VARCHAR(160)",
                "email_from": "VARCHAR(160)",
                "email_copy_self": "BOOLEAN DEFAULT 0",
                "email_signature": "TEXT",
                "intake_url": "VARCHAR(300)",
                "intake_token": "TEXT",
                "intake_secret_key": "TEXT",
                "intake_public_key": "VARCHAR(80)",
                "intake_form_secret": "VARCHAR(80)",
                "intake_prices": "TEXT",
                "intake_price_note": "VARCHAR(300)",
                "intake_auto": "BOOLEAN DEFAULT 1",
                "intake_checked_at": "DATETIME",
                "intake_error": "VARCHAR(300)",
                "intake_published_at": "DATETIME",
                "intake_site_folder": "VARCHAR(400)",
                "intake_folder_copied_at": "DATETIME",
                "phone_enabled": "BOOLEAN DEFAULT 0",
                "phone_secret_key": "TEXT",
                "phone_public_key": "VARCHAR(120)",
                "phone_synced_at": "DATETIME",
                "phone_error": "VARCHAR(300)",
                "phone_snapshot_hash": "VARCHAR(64)",
                "phone_pair_id": "VARCHAR(40)",
                "phone_pair_secret": "TEXT",
                "phone_pair_token": "TEXT",
                "phone_pair_device": "VARCHAR(40)",
                "phone_pair_expires": "DATETIME",
            },
            "app_users": {
                "email": "VARCHAR(160)",
                "recovery_hash": "VARCHAR(255)",
                "recovery_created_at": "DATETIME",
            },
            "quotes": {"tax_rate": "NUMERIC(6, 3) DEFAULT 0"},
            "bills": {"job_id": "INTEGER"},
            "cash_transactions": {"job_id": "INTEGER"},
        }
        for table_name, columns in new_columns.items():
            if table_name in table_names:
                existing_columns = {column["name"] for column in inspector.get_columns(table_name)}
                for column_name, column_type in columns.items():
                    if column_name not in existing_columns:
                        connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"))

        for table_name in ["employees", "contractors", "customers"]:
            if table_name in table_names:
                existing_columns = {column["name"] for column in inspector.get_columns(table_name)}
                for column_name, column_type in address_columns.items():
                    if column_name not in existing_columns:
                        connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"))


def seed_default_accounts() -> None:
    if SessionLocal is None:
        return

    defaults = [
        ("Checking", "Asset", "Bank", "Primary operating cash account"),
        ("Accounts Receivable", "Asset", "Accounts Receivable", "Customer invoices not yet paid"),
        ("Inventory Asset", "Asset", "Inventory", "Material or product value on hand"),
        ("Accounts Payable", "Liability", "Accounts Payable", "Vendor bills not yet paid"),
        ("Sales Revenue", "Income", "Service/Product Income", "Revenue from invoices"),
        ("Job Materials", "Expense", "Cost of Goods Sold", "Materials and shop costs"),
        ("Rent and Utilities", "Expense", "Operating Expense", "Facilities and utilities"),
        ("Owner Equity", "Equity", "Owner Equity", "Owner investment and retained value"),
    ]

    with SessionLocal() as session:
        existing_names = {name for (name,) in session.query(Account.name).all()}
        for name, account_type, detail_type, description in defaults:
            if name not in existing_names:
                session.add(
                    Account(
                        name=name,
                        account_type=account_type,
                        detail_type=detail_type,
                        description=description,
                    )
                )
        session.commit()


def seed_default_ticket_types() -> None:
    if SessionLocal is None:
        return

    defaults = [
        ("Automotive", "AUTO-", "Vehicle service and repair work"),
        ("IT", "IT-", "Computer, network, and systems support"),
        ("General", "T-", "General service requests"),
    ]

    with SessionLocal() as session:
        existing_names = {name for (name,) in session.query(TicketType.name).all()}
        for name, prefix, description in defaults:
            if name not in existing_names:
                session.add(TicketType(name=name, ticket_prefix=prefix, description=description))
        session.flush()
        ticket_types_by_name = {ticket_type.name: ticket_type for ticket_type in session.query(TicketType).all()}
        for ticket in session.query(Ticket).filter(Ticket.ticket_type_id.is_(None)).all():
            ticket_type = ticket_types_by_name.get(ticket.ticket_type) or ticket_types_by_name.get("General")
            if ticket_type:
                ticket.ticket_type_id = ticket_type.id
                ticket.ticket_type = ticket_type.name
        session.commit()


def seed_default_job_fields() -> None:
    if SessionLocal is None:
        return

    with SessionLocal() as session:
        departments = session.query(Department).all()
        for department in departments:
            add_default_job_fields(department)
        session.commit()


def add_default_job_fields(department: Department) -> None:
    defaults = {
        "3d": [
            ("Material", "text"),
            ("Filament color", "text"),
            ("Nozzle size", "text"),
            ("Layer height", "text"),
            ("Infill", "text"),
            ("Supports", "checkbox"),
            ("Print temperature", "text"),
            ("Bed temperature", "text"),
            ("Estimated print time", "text"),
        ],
        "fabrication": [
            ("Material", "text"),
            ("Material thickness", "text"),
            ("Cut length", "text"),
            ("Weld process", "text"),
            ("Finish", "text"),
            ("Hardware", "long_text"),
            ("Inspection notes", "long_text"),
        ],
    }

    name = department.name.lower()
    fields = defaults.get("3d") if "3d" in name or "print" in name else None
    if fields is None and "fabrication" in name:
        fields = defaults["fabrication"]
    if not fields or department.job_fields:
        return

    for sort_order, (label, field_type) in enumerate(fields, start=1):
        department.job_fields.append(
            JobDetailField(label=label, field_type=field_type, sort_order=sort_order)
        )


@contextmanager
def get_session():
    if SessionLocal is None:
        raise RuntimeError("Database has not been initialized.")
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def money(value: Decimal | int | float | None) -> Decimal:
    if value in (None, ""):
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"))


def line_subtotal(document: Invoice | Quote) -> Decimal:
    total = Decimal("0.00")
    for item in document.line_items:
        total += money(item.quantity) * money(item.unit_price)
    return money(total)


def sales_tax(document: Invoice | Quote) -> Decimal:
    """Sales tax on the whole subtotal at the document's rate (a percent)."""
    rate = Decimal(str(document.tax_rate or 0))
    return money(line_subtotal(document) * rate / Decimal("100"))


def invoice_total(invoice: Invoice) -> Decimal:
    return line_subtotal(invoice) + sales_tax(invoice)


def quote_total(quote: Quote) -> Decimal:
    return line_subtotal(quote) + sales_tax(quote)


def invoice_paid(invoice: Invoice) -> Decimal:
    total = Decimal("0.00")
    for payment in invoice.payments:
        if payment.payment_type == "AR":
            total += money(payment.amount)
    return total


def bill_paid(bill: Bill) -> Decimal:
    total = Decimal("0.00")
    for payment in bill.payments:
        if payment.payment_type == "AP":
            total += money(payment.amount)
    return total


# Statuses a person picks. "Paid" set by hand means it was settled outside
# OpenBooks; otherwise Paid, Partially Paid and Overdue follow the payments
# and the due date (see invoice_status / bill_status).
INVOICE_STATUS_CHOICES = ["Draft", "Sent", "Paid", "Void"]
BILL_STATUS_CHOICES = ["Open", "Paid", "Void"]


def invoice_counts(invoice: Invoice) -> bool:
    """Drafts and voided invoices are not money owed or earned."""
    return invoice.status not in {"Draft", "Void"}


def bill_counts(bill: Bill) -> bool:
    return bill.status != "Void"


def invoice_balance(invoice: Invoice) -> Decimal:
    if not invoice_counts(invoice) or invoice.status == "Paid":
        return Decimal("0.00")
    return max(invoice_total(invoice) - invoice_paid(invoice), Decimal("0.00"))


def bill_balance(bill: Bill) -> Decimal:
    if not bill_counts(bill) or bill.status == "Paid":
        return Decimal("0.00")
    return max(money(bill.amount) - bill_paid(bill), Decimal("0.00"))


def invoice_status(invoice: Invoice, today: date | None = None) -> str:
    if invoice.status in {"Draft", "Void"}:
        return invoice.status
    paid = invoice_paid(invoice)
    if invoice_balance(invoice) == 0:
        return "Paid"
    if invoice.due_date and invoice.due_date < (today or date.today()):
        return "Overdue"
    return "Partially Paid" if paid > 0 else "Sent"


def bill_status(bill: Bill, today: date | None = None) -> str:
    if bill.status == "Void":
        return "Void"
    if bill_balance(bill) == 0:
        return "Paid"
    if bill.due_date and bill.due_date < (today or date.today()):
        return "Overdue"
    return "Partially Paid" if bill_paid(bill) > 0 else "Open"


def dashboard_snapshot(session: Session) -> dict[str, Decimal | int]:
    invoices = [invoice for invoice in session.scalars(select(Invoice)).all() if invoice_counts(invoice)]
    bills = [bill for bill in session.scalars(select(Bill)).all() if bill_counts(bill)]
    cash_transactions = session.scalars(select(CashTransaction)).all()
    jobs = session.scalars(select(Job)).all()
    tickets = session.scalars(select(Ticket)).all()

    ar_open = sum((invoice_balance(invoice) for invoice in invoices), Decimal("0.00"))
    ap_open = sum((bill_balance(bill) for bill in bills), Decimal("0.00"))

    revenue = sum((line_subtotal(invoice) for invoice in invoices), Decimal("0.00"))  # before sales tax
    revenue += sum(
        (money(transaction.amount) for transaction in cash_transactions if transaction.transaction_type == "Income"),
        Decimal("0.00"),
    )
    expenses = sum((money(bill.amount) for bill in bills), Decimal("0.00"))
    expenses += sum(
        (money(transaction.amount) for transaction in cash_transactions if transaction.transaction_type == "Expense"),
        Decimal("0.00"),
    )
    active_jobs = sum(1 for job in jobs if job.status not in {"Done", "Cancelled"})
    open_tickets = sum(1 for ticket in tickets if ticket.status not in {"Resolved", "Closed", "Cancelled"})

    return {
        "ar_open": ar_open,
        "ap_open": ap_open,
        "revenue": revenue,
        "expenses": expenses,
        "active_jobs": active_jobs,
        "open_tickets": open_tickets,
    }


def next_number(session: Session, column, prefix: str) -> str:
    """Next unused number like INV-0005: one past the highest number in use
    with this prefix, so hand-edited numbers never cause a clash."""
    used = {value for value in session.scalars(select(column).where(column.like(f"{prefix}%")))}
    highest = 0
    for value in used:
        suffix = value[len(prefix):]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    # Never hand out numbers set aside for a phone: carry on after the last block.
    reserved = session.scalar(select(func.max(NumberBlock.end)).where(NumberBlock.prefix == prefix))
    if reserved:
        highest = max(highest, int(reserved))
    candidate = highest + 1
    while f"{prefix}{candidate:04d}" in used:
        candidate += 1
    return f"{prefix}{candidate:04d}"


def number_taken(session: Session, model, column, value: str, exclude_id: int | None = None) -> bool:
    query = select(model.id).where(column == value)
    if exclude_id is not None:
        query = query.where(model.id != exclude_id)
    return session.scalar(query) is not None


def next_invoice_number(session: Session) -> str:
    return next_number(session, Invoice.invoice_number, "INV-")


def next_quote_number(session: Session) -> str:
    return next_number(session, Quote.quote_number, "Q-")


def next_ticket_number(session: Session, ticket_type: TicketType | None = None) -> str:
    prefix = ticket_type.ticket_prefix if ticket_type else "T-"
    return next_number(session, Ticket.ticket_number, prefix)


def get_company_settings(session: Session) -> CompanySettings:
    settings = session.get(CompanySettings, 1)
    if settings is None:
        settings = CompanySettings(id=1, company_name="OpenBooks")
        session.add(settings)
        session.flush()
    return settings
