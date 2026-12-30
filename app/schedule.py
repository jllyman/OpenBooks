"""Scheduling: two calendars and the booking forms.

  Work calendar     appointments, technician time off, job and ticket due dates.
                    Double-booking a technician (or booking over time off) is
                    allowed but warned about, and shown on the calendar.
  Billing calendar  invoices due to you, bills you owe, quotes about to expire.
                    Anything overdue is listed at the top and flagged.
  Reminders         a day's appointments with a ready-to-send message for each
                    customer. OpenBooks doesn't send anything itself.

Both calendars have a week view (one column per day, Monday first) and a month view.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from flask import flash, redirect, render_template, request, url_for

from .database import (
    APPOINTMENT_STATUSES,
    Appointment,
    Bill,
    Customer,
    Invoice,
    Job,
    Quote,
    Ticket,
    TimeOff,
    bill_balance,
    bill_counts,
    get_company_settings,
    get_session,
    invoice_balance,
    invoice_counts,
    quote_total,
)
from .records import form_text, optional_int, parse_date, safe_next
from .workflow import default_technician, technician_names

CLOSED_JOB_STATUSES = {"Done", "Cancelled"}
CLOSED_TICKET_STATUSES = {"Resolved", "Closed", "Cancelled"}
OPEN_QUOTE_STATUSES = {"Draft", "Sent"}
QUOTE_WARNING_DAYS = 7
DURATIONS = [("0.5", "30 min"), ("1", "1 hour"), ("1.5", "1.5 hours"), ("2", "2 hours"), ("3", "3 hours"), ("4", "4 hours"), ("8", "All day (8 h)")]


# ---------------------------------------------------------------- dates

def parse_time(value: str | None, default: time | None = None) -> time | None:
    try:
        return datetime.strptime((value or "").strip(), "%H:%M").time()
    except ValueError:
        return default


def combine(day: date | None, at: time | None) -> datetime | None:
    if day is None or at is None:
        return None
    return datetime.combine(day, at)


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def calendar_days(view: str, anchor: date) -> tuple[list[list[date]], date, date]:
    """Rows of days to draw, plus the first and last day shown."""
    if view == "month":
        first = anchor.replace(day=1)
        start = week_start(first)
        next_month = (first + timedelta(days=32)).replace(day=1)
        end = week_start(next_month - timedelta(days=1)) + timedelta(days=6)
    else:
        start = week_start(anchor)
        end = start + timedelta(days=6)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [days[i:i + 7] for i in range(0, len(days), 7)], start, end


def step_anchor(view: str, anchor: date, direction: int) -> date:
    if view == "month":
        month = anchor.month - 1 + direction
        return date(anchor.year + month // 12, month % 12 + 1, 1)
    return anchor + timedelta(days=7 * direction)


def period_label(view: str, start: date, end: date, anchor: date) -> str:
    if view == "month":
        return anchor.strftime("%B %Y")
    if start.month == end.month:
        return f"{start.strftime('%b')} {start.day} - {end.day}, {end.year}"
    return f"{start.strftime('%b')} {start.day} - {end.strftime('%b')} {end.day}, {end.year}"


def time_label(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def block_label(start: datetime, end: datetime) -> str:
    """'Mon Jan 5 - Wed Jan 7' for whole days, with times when the block has them."""
    def day(d):
        return f"{d.strftime('%a %b')} {d.day}"
    if start.time() == time.min and end.time() == time.min:
        last = end - timedelta(days=1)
        return day(start) if last.date() == start.date() else f"{day(start)} - {day(last)}"
    if start.date() == end.date():
        return f"{day(start)}, {time_label(start)} - {time_label(end)}"
    return f"{day(start)} {time_label(start)} - {day(end)} {time_label(end)}"


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def customer_address(customer: Customer | None) -> str:
    if customer is None:
        return ""
    parts = [customer.address_line_1, customer.address_line_2, customer.city]
    text = ", ".join(p for p in parts if p)
    if customer.state:
        text += f", {customer.state}" if text else customer.state
    if customer.postal_code:
        text += f" {customer.postal_code}"
    return text.strip()


# ---------------------------------------------------------------- conflicts

def find_conflicts(session, technician: str | None, start: datetime, end: datetime, exclude_id: int | None = None) -> list[str]:
    """What this technician already has booked (or time off) in this slot."""
    if not technician:
        return []
    found = []
    others = (
        session.query(Appointment)
        .filter(Appointment.technician == technician, Appointment.status != "Cancelled",
                Appointment.start_at < end, Appointment.end_at > start)
        .order_by(Appointment.start_at)
    )
    for other in others:
        if other.id != exclude_id:
            found.append(f"{other.title} ({time_label(other.start_at)} - {time_label(other.end_at)}, {other.start_at.strftime('%b')} {other.start_at.day})")
    away = session.query(TimeOff).filter(TimeOff.technician == technician, TimeOff.start_at < end, TimeOff.end_at > start)
    for block in away:
        found.append(f"time off{': ' + block.reason if block.reason else ''}")
    return found


def warn_conflicts(session, appointment: Appointment) -> None:
    if appointment.status == "Cancelled":
        return
    clashes = find_conflicts(session, appointment.technician, appointment.start_at, appointment.end_at, appointment.id)
    if clashes:
        flash(f"Heads up: {appointment.technician} is already booked then: {'; '.join(clashes)}. Saved anyway; move it if that's a mistake.")


# ---------------------------------------------------------------- calendar items

def item(kind, title, url, *, at=None, sub=None, tech=None, status=None, flag=None, amount=None):
    return {"kind": kind, "title": title, "url": url, "at": at, "sub": sub, "tech": tech,
            "status": status, "flag": flag, "amount": amount}


def work_calendar_items(session, start: date, end: date, tech: str | None) -> tuple[dict, dict]:
    """Calendar items by day, and the time-off blocks by day."""
    today = date.today()
    days: dict[date, list] = {}
    away: dict[date, list] = {}
    range_start = datetime.combine(start, time.min)
    range_end = datetime.combine(end + timedelta(days=1), time.min)

    query = session.query(Appointment).filter(Appointment.start_at < range_end, Appointment.end_at > range_start)
    if tech:
        query = query.filter(Appointment.technician == tech)
    appointments = query.order_by(Appointment.start_at).all()
    blocks_query = session.query(TimeOff).filter(TimeOff.start_at < range_end, TimeOff.end_at > range_start)
    if tech:
        blocks_query = blocks_query.filter(TimeOff.technician == tech)
    blocks = blocks_query.order_by(TimeOff.start_at).all()

    for block in blocks:
        day = max(block.start_at.date(), start)
        last = min((block.end_at - timedelta(seconds=1)).date(), end)
        while day <= last:
            whole_day = block.start_at <= datetime.combine(day, time.min) and block.end_at >= datetime.combine(day + timedelta(days=1), time.min)
            span = "All day" if whole_day else f"{time_label(max(block.start_at, datetime.combine(day, time.min)))} - {time_label(min(block.end_at, datetime.combine(day, time.max)))}"
            away.setdefault(day, []).append({"block": block, "span": span})
            day += timedelta(days=1)

    active = [a for a in appointments if a.status != "Cancelled"]
    for appointment in appointments:
        clash = appointment.status != "Cancelled" and appointment.technician and (
            any(o.id != appointment.id and o.technician == appointment.technician
                and overlaps(o.start_at, o.end_at, appointment.start_at, appointment.end_at) for o in active)
            or any(b.technician == appointment.technician and overlaps(b.start_at, b.end_at, appointment.start_at, appointment.end_at) for b in blocks)
        )
        who = appointment.customer.name if appointment.customer else None
        days.setdefault(appointment.start_at.date(), []).append(item(
            "appointment", appointment.title, url_for("edit_appointment", appointment_id=appointment.id),
            at=f"{time_label(appointment.start_at)} - {time_label(appointment.end_at)}",
            sub=who, tech=appointment.technician, status=appointment.status,
            flag="conflict" if clash else None,
        ))

    jobs = session.query(Job).filter(Job.due_date >= start, Job.due_date <= end, Job.status.notin_(CLOSED_JOB_STATUSES))
    for job in jobs if not tech else []:
        days.setdefault(job.due_date, []).append(item(
            "job-due", f"Job due: {job.name}", url_for("edit_job", job_id=job.id),
            sub=job.customer.name if job.customer else None, status=job.status,
            flag="late" if job.due_date < today else None,
        ))
    tickets = session.query(Ticket).filter(Ticket.due_date >= start, Ticket.due_date <= end, Ticket.status.notin_(CLOSED_TICKET_STATUSES))
    if tech:
        tickets = tickets.filter(Ticket.assigned_to == tech)
    for ticket in tickets:
        days.setdefault(ticket.due_date, []).append(item(
            "ticket-due", f"Ticket due: {ticket.ticket_number} {ticket.subject}", url_for("edit_ticket", ticket_id=ticket.id),
            sub=ticket.customer.name if ticket.customer else None, tech=ticket.assigned_to, status=ticket.status,
            flag="late" if ticket.due_date < today else None,
        ))
    return days, away


def open_invoices(session):
    return [i for i in session.query(Invoice).filter(Invoice.status != "Void") if invoice_counts(i) and invoice_balance(i) > 0]


def open_bills(session):
    return [b for b in session.query(Bill).filter(Bill.status != "Void") if bill_counts(b) and bill_balance(b) > 0]


def billing_calendar(session, start: date, end: date) -> tuple[dict, list]:
    """Billing items by day, and everything already overdue."""
    today = date.today()
    days: dict[date, list] = {}
    overdue = []

    for invoice in open_invoices(session):
        balance = invoice_balance(invoice)
        who = invoice.customer.name if invoice.customer else None
        late = invoice.due_date < today
        entry = item("invoice", f"{invoice.invoice_number} due from {who or 'customer'}", url_for("edit_invoice", invoice_id=invoice.id),
                     sub="Money in", amount=balance, flag="late" if late else None, status=invoice.status)
        if late:
            overdue.append(dict(entry, days_late=(today - invoice.due_date).days, due=invoice.due_date))
        if start <= invoice.due_date <= end:
            days.setdefault(invoice.due_date, []).append(entry)

    for bill in open_bills(session):
        balance = bill_balance(bill)
        vendor = bill.vendor_name or "vendor"
        late = bill.due_date < today
        label = bill.reference
        entry = item("bill", f"Pay {vendor}{' (' + label + ')' if label else ''}", url_for("edit_bill", bill_id=bill.id),
                     sub="Money out", amount=balance, flag="late" if late else None, status=bill.status)
        if late:
            overdue.append(dict(entry, days_late=(today - bill.due_date).days, due=bill.due_date))
        if start <= bill.due_date <= end:
            days.setdefault(bill.due_date, []).append(entry)

    quotes = session.query(Quote).filter(Quote.valid_until.isnot(None), Quote.status.in_(OPEN_QUOTE_STATUSES))
    for quote in quotes:
        expired = quote.valid_until < today
        soon = not expired and quote.valid_until <= today + timedelta(days=QUOTE_WARNING_DAYS)
        who = quote.customer.name if quote.customer else None
        entry = item("quote", f"{quote.quote_number} for {who or 'customer'} expires", url_for("edit_quote", quote_id=quote.id),
                     sub="Follow up", amount=quote_total(quote), flag="late" if expired else ("soon" if soon else None), status=quote.status)
        if start <= quote.valid_until <= end:
            days.setdefault(quote.valid_until, []).append(entry)

    overdue.sort(key=lambda e: e["due"])
    return days, overdue


# ---------------------------------------------------------------- reminders

def reminder_message(appointment: Appointment, company) -> str:
    first = (appointment.customer.name.split()[0] if appointment.customer and appointment.customer.name else "there")
    day = appointment.start_at.strftime("%A, %B ") + str(appointment.start_at.day)
    who = company.company_name or "us"
    text = f"Hi {first}, this is {who} confirming your appointment on {day} at {time_label(appointment.start_at)}"
    text += f" for {appointment.title}." if appointment.title else "."
    if appointment.location:
        text += f" Location: {appointment.location}."
    text += " Reply"
    text += f" or call {company.phone}" if company.phone else ""
    text += " if you need to change it. Thank you!"
    return text


# ---------------------------------------------------------------- form helpers

def appointment_choices(session) -> dict:
    return {
        "customers": session.query(Customer).order_by(Customer.name).all(),
        "jobs": session.query(Job).filter(Job.status.notin_(CLOSED_JOB_STATUSES)).order_by(Job.name).all(),
        "tickets": session.query(Ticket).filter(Ticket.status.notin_(CLOSED_TICKET_STATUSES)).order_by(Ticket.ticket_number.desc()).all(),
        "technicians": technician_names(session),
        "statuses": APPOINTMENT_STATUSES,
        "durations": DURATIONS,
    }


def read_appointment_form(session, appointment: Appointment) -> str | None:
    """Fill the appointment from the form. Returns an error message, or None."""
    day = parse_date(request.form.get("day"))
    start_time = parse_time(request.form.get("start_time"))
    if day is None or start_time is None:
        return "Pick a date and a start time."
    start = combine(day, start_time)
    end_time = parse_time(request.form.get("end_time"))
    if end_time is not None:
        end = combine(day, end_time)
    else:
        try:
            hours = float(request.form.get("duration") or 1)
        except ValueError:
            hours = 1
        end = start + timedelta(hours=max(hours, 0.25))
    if end <= start:
        return "The end time must be after the start time."

    ticket = session.get(Ticket, optional_int(request.form.get("ticket_id")) or 0)
    job = session.get(Job, optional_int(request.form.get("job_id")) or 0)
    if ticket is not None and job is None:
        job = ticket.job
    customer = session.get(Customer, optional_int(request.form.get("customer_id")) or 0)
    if customer is None:
        customer = (job.customer if job else None) or (ticket.customer if ticket else None)

    title = form_text("title") or (ticket.subject if ticket else None) or (job.name if job else None)
    if not title:
        return "Give the appointment a title (what's being done)."

    appointment.title = title[:160]
    appointment.start_at = start
    appointment.end_at = end
    appointment.ticket_id = ticket.id if ticket else None
    appointment.job_id = job.id if job else None
    appointment.customer_id = customer.id if customer else None
    appointment.technician = form_text("technician")
    appointment.location = form_text("location") or customer_address(customer) or None
    appointment.notes = form_text("notes")
    status = request.form.get("status")
    if status in APPOINTMENT_STATUSES:
        appointment.status = status
    if ticket is not None and ticket.status == "Open" and appointment.status == "Scheduled":
        ticket.status = "Scheduled"
    return None


def back_url(appointment: Appointment | None = None) -> str:
    if appointment is not None and appointment.start_at:
        return url_for("work_calendar", date=appointment.start_at.date().isoformat())
    return url_for("work_calendar")


def upcoming_for(appointments, limit: int = 5) -> list:
    now = datetime.now() - timedelta(hours=1)
    return [a for a in appointments if a.end_at >= now and a.status != "Cancelled"][:limit]


def todays_schedule(session) -> dict:
    """For the dashboard: today's visits, who is away, and overdue billing."""
    today = date.today()
    start = datetime.combine(today, time.min)
    end = start + timedelta(days=1)
    visits = (
        session.query(Appointment)
        .filter(Appointment.start_at < end, Appointment.end_at > start, Appointment.status != "Cancelled")
        .order_by(Appointment.start_at)
        .all()
    )
    away = session.query(TimeOff).filter(TimeOff.start_at < end, TimeOff.end_at > start).order_by(TimeOff.technician).all()
    late_in = [i for i in open_invoices(session) if i.due_date < today]
    late_out = [b for b in open_bills(session) if b.due_date < today]
    tomorrow = end
    to_remind = (
        session.query(Appointment)
        .filter(Appointment.start_at >= tomorrow, Appointment.start_at < tomorrow + timedelta(days=1),
                Appointment.status == "Scheduled", Appointment.reminded.is_(False))
        .count()
    )
    return {
        "visits": visits,
        "away": away,
        "late_invoices": len(late_in),
        "late_bills": len(late_out),
        "to_remind": to_remind,
    }


# ---------------------------------------------------------------- routes

def register_schedule_routes(app) -> None:
    app.jinja_env.globals.update(time_label=time_label, block_label=block_label, upcoming_for=upcoming_for, schedule_durations=DURATIONS)

    @app.context_processor
    def inject_today():
        return {"today": date.today()}

    def calendar_args():
        view = request.args.get("view") if request.args.get("view") in {"week", "month"} else "week"
        anchor = parse_date(request.args.get("date")) or date.today()
        return view, anchor

    def nav_links(endpoint, view, anchor, **extra):
        return {
            "prev": url_for(endpoint, view=view, date=step_anchor(view, anchor, -1).isoformat(), **extra),
            "next": url_for(endpoint, view=view, date=step_anchor(view, anchor, 1).isoformat(), **extra),
            "today": url_for(endpoint, view=view, **extra),
            "week": url_for(endpoint, view="week", date=anchor.isoformat(), **extra),
            "month": url_for(endpoint, view="month", date=anchor.isoformat(), **extra),
        }

    # ------------------------------------------------------------ calendars
    @app.get("/schedule")
    def work_calendar():
        view, anchor = calendar_args()
        tech = (request.args.get("tech") or "").strip() or None
        rows, start, end = calendar_days(view, anchor)
        extra = {"tech": tech} if tech else {}
        with get_session() as session:
            days, away = work_calendar_items(session, start, end, tech)
            return render_template(
                "calendar.html",
                calendar="work",
                view=view,
                anchor=anchor,
                rows=rows,
                days=days,
                away=away,
                today=date.today(),
                label=period_label(view, start, end, anchor),
                links=nav_links("work_calendar", view, anchor, **extra),
                tech=tech,
                technicians=technician_names(session),
                overdue=[],
            )

    @app.get("/billing-calendar")
    def billing_calendar_page():
        view, anchor = calendar_args()
        rows, start, end = calendar_days(view, anchor)
        with get_session() as session:
            days, overdue = billing_calendar(session, start, end)
            total_in = sum((e["amount"] for e in overdue if e["kind"] == "invoice"), 0)
            total_out = sum((e["amount"] for e in overdue if e["kind"] == "bill"), 0)
            return render_template(
                "calendar.html",
                calendar="billing",
                view=view,
                anchor=anchor,
                rows=rows,
                days=days,
                away={},
                today=date.today(),
                label=period_label(view, start, end, anchor),
                links=nav_links("billing_calendar_page", view, anchor),
                tech=None,
                technicians=[],
                overdue=overdue,
                overdue_in=total_in,
                overdue_out=total_out,
            )

    # ------------------------------------------------------------ appointments
    @app.get("/appointments/new")
    def new_appointment():
        with get_session() as session:
            ticket = session.get(Ticket, optional_int(request.args.get("ticket_id")) or 0)
            job = session.get(Job, optional_int(request.args.get("job_id")) or 0) or (ticket.job if ticket else None)
            customer = session.get(Customer, optional_int(request.args.get("customer_id")) or 0) or (job.customer if job else None) or (ticket.customer if ticket else None)
            day = parse_date(request.args.get("date")) or date.today()
            start = parse_time(request.args.get("time"), time(9, 0))
            draft = Appointment(
                title=(ticket.subject if ticket else None) or (job.name if job else "") or "",
                customer_id=customer.id if customer else None,
                job_id=job.id if job else None,
                ticket_id=ticket.id if ticket else None,
                technician=(ticket.assigned_to if ticket and ticket.assigned_to else default_technician()),
                start_at=datetime.combine(day, start),
                end_at=datetime.combine(day, start) + timedelta(hours=1),
                location=customer_address(customer),
                status="Scheduled",
            )
            return render_template("appointment_edit.html", appointment=draft, is_new=True,
                                   back=safe_next(back_url(draft)), **appointment_choices(session))

    @app.post("/appointments")
    def create_appointment():
        with get_session() as session:
            appointment = Appointment(status="Scheduled")
            error = read_appointment_form(session, appointment)
            if error:
                flash(error)
                return redirect(safe_next(request.referrer or url_for("new_appointment")))
            session.add(appointment)
            session.flush()
            warn_conflicts(session, appointment)
            when = f"{appointment.start_at.strftime('%a %b')} {appointment.start_at.day} at {time_label(appointment.start_at)}"
            target = safe_next(back_url(appointment))
        flash(f"Booked for {when}.")
        return redirect(target)

    @app.get("/appointments/<int:appointment_id>")
    def edit_appointment(appointment_id: int):
        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                flash("Appointment not found.")
                return redirect(url_for("work_calendar"))
            return render_template("appointment_edit.html", appointment=appointment, is_new=False,
                                   back=safe_next(back_url(appointment)), **appointment_choices(session))

    @app.post("/appointments/<int:appointment_id>")
    def update_appointment(appointment_id: int):
        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                return redirect(url_for("work_calendar"))
            error = read_appointment_form(session, appointment)
            if error:
                flash(error)
                return redirect(url_for("edit_appointment", appointment_id=appointment_id))
            session.flush()
            warn_conflicts(session, appointment)
            target = safe_next(back_url(appointment))
        flash("Appointment saved.")
        return redirect(target)

    @app.post("/appointments/<int:appointment_id>/status")
    def set_appointment_status(appointment_id: int):
        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                return redirect(url_for("work_calendar"))
            status = request.form.get("status")
            if status in APPOINTMENT_STATUSES:
                appointment.status = status
            if "reminded" in request.form:
                appointment.reminded = request.form.get("reminded") == "yes"
            target = safe_next(back_url(appointment))
        return redirect(target)

    @app.post("/appointments/<int:appointment_id>/delete")
    def delete_appointment(appointment_id: int):
        with get_session() as session:
            appointment = session.get(Appointment, appointment_id)
            if appointment is None:
                return redirect(url_for("work_calendar"))
            target = back_url(appointment)
            session.delete(appointment)
        flash("Appointment deleted.")
        return redirect(safe_next(target))

    # ------------------------------------------------------------ time off
    @app.get("/schedule/time-off")
    def time_off():
        with get_session() as session:
            now = datetime.combine(date.today(), time.min)
            blocks = session.query(TimeOff).filter(TimeOff.end_at >= now).order_by(TimeOff.start_at).all()
            return render_template("time_off.html", blocks=blocks, technicians=technician_names(session), today=date.today())

    @app.post("/schedule/time-off")
    def create_time_off():
        technician = form_text("technician")
        first = parse_date(request.form.get("start_day"))
        last = parse_date(request.form.get("end_day")) or first
        if not technician or first is None:
            flash("Pick who is away and the first day.")
            return redirect(safe_next(url_for("time_off")))
        start_time = parse_time(request.form.get("start_time"))
        end_time = parse_time(request.form.get("end_time"))
        start = datetime.combine(first, start_time or time.min)
        end = datetime.combine(last, end_time) if end_time else datetime.combine(last + timedelta(days=1), time.min)
        if end <= start:
            flash("The end must be after the start.")
            return redirect(safe_next(url_for("time_off")))
        with get_session() as session:
            block = TimeOff(technician=technician, start_at=start, end_at=end, reason=form_text("reason"))
            session.add(block)
            clashes = (
                session.query(Appointment)
                .filter(Appointment.technician == technician, Appointment.status == "Scheduled",
                        Appointment.start_at < end, Appointment.end_at > start)
                .count()
            )
        if clashes:
            flash(f"Time off saved. {technician} still has {clashes} appointment(s) booked in that time; they're flagged on the Work calendar.")
        else:
            flash("Time off saved.")
        return redirect(safe_next(url_for("time_off")))

    @app.post("/schedule/time-off/<int:block_id>/delete")
    def delete_time_off(block_id: int):
        with get_session() as session:
            block = session.get(TimeOff, block_id)
            if block is not None:
                session.delete(block)
        flash("Time off removed.")
        return redirect(safe_next(url_for("time_off")))

    # ------------------------------------------------------------ reminders
    @app.get("/schedule/reminders")
    def reminders():
        day = parse_date(request.args.get("date")) or date.today() + timedelta(days=1)
        with get_session() as session:
            company = get_company_settings(session)
            start = datetime.combine(day, time.min)
            appointments = (
                session.query(Appointment)
                .filter(Appointment.start_at >= start, Appointment.start_at < start + timedelta(days=1), Appointment.status == "Scheduled")
                .order_by(Appointment.start_at)
                .all()
            )
            rows = [{"appointment": a, "message": reminder_message(a, company)} for a in appointments]
            return render_template(
                "reminders.html", rows=rows, day=day, today=date.today(),
                prev_day=(day - timedelta(days=1)).isoformat(), next_day=(day + timedelta(days=1)).isoformat(),
            )

