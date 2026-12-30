"""How a ticket connects to the rest of the work: customer, job, quotes, work, invoices.

The ticket page shows this as one strip (Customer > Job > Quote > Work > Invoice > Paid)
with the next thing to do, and linking a ticket to a job happens here, not in the
ticket form.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from flask import flash, redirect, request, url_for

from .database import Job, Ticket, get_session, invoice_balance, invoice_counts, quote_total
from .records import optional_int

CLOSED_JOBS = {"Done", "Cancelled"}


def move_ticket_work(ticket: Ticket) -> None:
    """Put the ticket's unbilled work on the ticket's job. Work already on an
    invoice stays with the job it was billed on."""
    for entry in ticket.work_entries:
        if entry.invoice_id is None:
            entry.job_id = ticket.job_id


def job_choices(session, ticket: Ticket) -> dict:
    """Jobs a ticket could join: this customer's open jobs first."""
    open_jobs = [j for j in session.query(Job).order_by(Job.name).all() if j.status not in CLOSED_JOBS and j.id != ticket.job_id]
    mine = [j for j in open_jobs if ticket.customer_id and j.customer_id == ticket.customer_id]
    others = [j for j in open_jobs if j not in mine]
    return {"mine": mine, "others": others}


def ticket_connections(session, ticket: Ticket) -> dict:
    from .workflow import quote_invoiced, unbilled

    job = ticket.job
    entries = list(ticket.work_entries)
    unbilled_amount = sum((e.amount for e in entries if unbilled(e)), Decimal("0.00"))
    quotes = list(job.quotes) if job else []
    invoices = [i for i in (job.invoices if job else []) if i.status != "Void"]
    counted = [i for i in invoices if invoice_counts(i)]
    owing = sum((invoice_balance(i) for i in counted), Decimal("0.00"))
    accepted_waiting = [q for q in quotes if q.status == "Accepted" and not quote_invoiced(q)]
    now = datetime.now()
    visits = sorted(set(ticket.appointments) | set(job.appointments if job else []), key=lambda a: a.start_at)
    upcoming = [a for a in visits if a.start_at >= now and a.status == "Scheduled"]

    steps = [
        {"key": "customer", "label": "Customer", "done": ticket.customer is not None},
        {"key": "job", "label": "Job", "done": job is not None},
        {"key": "quote", "label": "Quote", "done": bool(quotes), "optional": True},
        {"key": "work", "label": "Work", "done": bool(entries)},
        {"key": "invoice", "label": "Invoice", "done": bool(counted) and unbilled_amount == 0 and not accepted_waiting},
        {"key": "paid", "label": "Paid", "done": bool(counted) and owing == 0},
    ]
    current = next((s["key"] for s in steps if not s["done"] and not s.get("optional")), None)
    if current is None and not quotes:
        current = None  # all required steps done; the quote was optional

    return {
        "steps": steps,
        "current": current,
        "job": job,
        "quotes": [{"quote": q, "total": quote_total(q)} for q in quotes],
        "invoices": [{"invoice": i, "balance": invoice_balance(i) if invoice_counts(i) else None} for i in invoices],
        "owing": owing,
        "entries": len(entries),
        "unbilled_amount": unbilled_amount,
        "ready_to_bill": unbilled_amount > 0 or bool(accepted_waiting),
        "next_visit": upcoming[0] if upcoming else None,
        "visit_count": len(visits),
        "job_choices": job_choices(session, ticket),
    }


def register_ticket_link_routes(app) -> None:
    @app.post("/tickets/<int:ticket_id>/link-job")
    def link_ticket_job(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                return redirect(url_for("tickets"))
            job = session.get(Job, optional_int(request.form.get("job_id")) or 0)
            if job is None:
                flash("Choose a job to put this ticket on.")
                return redirect(url_for("edit_ticket", ticket_id=ticket_id))
            if ticket.customer_id and job.customer_id != ticket.customer_id:
                flash(f"That job is for {job.customer.name}, but this ticket is for {ticket.customer.name}. Change the ticket's customer first if it really belongs there.")
                return redirect(url_for("edit_ticket", ticket_id=ticket_id))
            ticket.job_id = job.id
            ticket.customer_id = job.customer_id
            if not ticket.department_id:
                ticket.department_id = job.department_id
            move_ticket_work(ticket)
            name = job.name
        flash(f"Ticket is now on the job {name}. Its unbilled work moved with it.")
        return redirect(url_for("edit_ticket", ticket_id=ticket_id))

    @app.post("/tickets/<int:ticket_id>/unlink-job")
    def unlink_ticket_job(ticket_id: int):
        with get_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                return redirect(url_for("tickets"))
            if ticket.job_id:
                ticket.job_id = None
                move_ticket_work(ticket)
                flash("Ticket taken off the job. Work already invoiced stays on that job's invoice.")
        return redirect(url_for("edit_ticket", ticket_id=ticket_id))

    @app.post("/jobs/<int:job_id>/attach-ticket")
    def attach_ticket_to_job(job_id: int):
        with get_session() as session:
            job = session.get(Job, job_id)
            ticket = session.get(Ticket, optional_int(request.form.get("ticket_id")) or 0)
            if job is None:
                return redirect(url_for("jobs"))
            if ticket is None:
                flash("Choose a ticket to add to this job.")
            elif ticket.customer_id and ticket.customer_id != job.customer_id:
                flash(f"{ticket.ticket_number} is for {ticket.customer.name}, not {job.customer.name}.")
            else:
                ticket.job_id = job.id
                ticket.customer_id = job.customer_id
                if not ticket.department_id:
                    ticket.department_id = job.department_id
                move_ticket_work(ticket)
                flash(f"{ticket.ticket_number} added to this job, with its unbilled work.")
        return redirect(url_for("edit_job", job_id=job_id) + "#tickets")
