"""The dashboard, in three tabs: The Work (the default), The Money, The Reports.

Each tab only gathers what it shows. The tab is picked with ?tab=work|money|reports.
"""

from __future__ import annotations

from datetime import date, timedelta

from flask import url_for
from decimal import Decimal

from .database import (
    Bill,
    Invoice,
    Job,
    Quote,
    Ticket,
    bill_balance,
    bill_counts,
    dashboard_snapshot,
    invoice_balance,
    invoice_counts,
    quote_total,
)

TABS = [
    ("work", "The Work"),
    ("money", "The Money"),
    ("reports", "The Reports"),
]
CLOSED_JOBS = {"Done", "Cancelled"}
CLOSED_TICKETS = {"Resolved", "Closed", "Cancelled"}
LIST_LIMIT = 8


def pick_tab(value: str | None) -> str:
    return value if value in {key for key, _ in TABS} else "work"


def by_due(items, attr="due_date"):
    """Soonest due first; no due date last."""
    return sorted(items, key=lambda x: (getattr(x, attr) is None, getattr(x, attr) or date.max))


# ---------------------------------------------------------------- week calendar

def week_calendar(session, kind: str, anchor: date | None, tab: str) -> dict:
    """One week of the work or billing calendar, for the top of a tab."""
    from .schedule import billing_calendar, calendar_days, period_label, step_anchor, work_calendar_items

    anchor = anchor or date.today()
    rows, start, end = calendar_days("week", anchor)
    if kind == "work":
        days, away = work_calendar_items(session, start, end, None)
        full = url_for("work_calendar", view="week", date=anchor.isoformat())
        month = url_for("work_calendar", view="month", date=anchor.isoformat())
    else:
        days, _overdue = billing_calendar(session, start, end)
        away = {}
        full = url_for("billing_calendar_page", view="week", date=anchor.isoformat())
        month = url_for("billing_calendar_page", view="month", date=anchor.isoformat())
    extra = {} if tab == "work" else {"tab": tab}
    this_week = start <= date.today() <= end
    return {
        "calendar": kind, "rows": rows, "days": days, "away": away, "tech": None,
        "week_label": "This week" if this_week else period_label("week", start, end, anchor),
        "week_is_current": this_week,
        "week_links": {
            "prev": url_for("dashboard", week=step_anchor("week", anchor, -1).isoformat(), **extra),
            "next": url_for("dashboard", week=step_anchor("week", anchor, 1).isoformat(), **extra),
            "today": url_for("dashboard", **extra),
            "full": full,
            "month": month,
        },
        "week_count": sum(len(v) for v in days.values()) + sum(len(v) for v in away.values()),
    }


# ---------------------------------------------------------------- The Work

def work_context(session) -> dict:
    from .schedule import todays_schedule
    from .workflow import next_step, quote_invoiced, unbilled

    today = date.today()
    jobs = [j for j in session.query(Job).all() if j.status not in CLOSED_JOBS]
    ready = []
    for job in jobs:
        work = sum((e.amount for e in job.work_entries if unbilled(e)), Decimal("0.00"))
        quotes = [q for q in job.quotes if q.status == "Accepted" and not quote_invoiced(q)]
        if work > 0 or quotes:
            ready.append({"job": job, "work": work, "quotes": quotes,
                          "total": work + sum((quote_total(q) for q in quotes), Decimal("0.00"))})
    ready.sort(key=lambda r: r["total"], reverse=True)

    tickets = [t for t in session.query(Ticket).all() if t.status not in CLOSED_TICKETS]
    schedule = todays_schedule(session)
    return {
        "schedule": schedule,
        "job_rows": [{"job": j, "next": next_step(j), "late": bool(j.due_date and j.due_date < today)} for j in by_due(jobs)[:LIST_LIMIT]],
        "job_count": len(jobs),
        "ticket_rows": [{"ticket": t, "late": bool(t.due_date and t.due_date < today)} for t in by_due(tickets)[:LIST_LIMIT]],
        "ticket_count": len(tickets),
        "ready": ready[:LIST_LIMIT],
        "ready_total": sum((r["total"] for r in ready), Decimal("0.00")),
        "visits_today": len([a for a in schedule["visits"] if a.status != "Cancelled"]),
    }


# ---------------------------------------------------------------- The Money

def money_context(session) -> dict:
    from .routes import build_reports_context

    today = date.today()
    invoices = [i for i in session.query(Invoice).filter(Invoice.status != "Void") if invoice_counts(i) and invoice_balance(i) > 0]
    bills = [b for b in session.query(Bill).filter(Bill.status != "Void") if bill_counts(b) and bill_balance(b) > 0]
    overdue_in = [i for i in invoices if i.due_date and i.due_date < today]
    due_soon_out = [b for b in bills if b.due_date and b.due_date <= today + timedelta(days=7)]
    # Sent quotes first (waiting on the customer), then drafts that have something on them.
    quotes = [q for q in session.query(Quote).filter(Quote.status.in_(["Draft", "Sent"]))
              if q.status == "Sent" or quote_total(q) > 0]
    quotes = sorted(by_due(quotes, "valid_until"), key=lambda q: q.status != "Sent")
    month = build_reports_context(session, {"range": "this_month"})["report"]
    return {
        "snapshot": dashboard_snapshot(session),
        "receivables": [{"invoice": i, "balance": invoice_balance(i), "days_late": (today - i.due_date).days if i.due_date and i.due_date < today else 0}
                        for i in by_due(invoices)[:LIST_LIMIT]],
        "receivable_count": len(invoices),
        "overdue_total": sum((invoice_balance(i) for i in overdue_in), Decimal("0.00")),
        "overdue_count": len(overdue_in),
        "payables": [{"bill": b, "balance": bill_balance(b), "late": bool(b.due_date and b.due_date < today)} for b in by_due(bills)[:LIST_LIMIT]],
        "payable_count": len(bills),
        "due_soon_total": sum((bill_balance(b) for b in due_soon_out), Decimal("0.00")),
        "quote_rows": [{"quote": q, "total": quote_total(q), "expired": bool(q.valid_until and q.valid_until < today)} for q in quotes[:LIST_LIMIT]],
        "quote_count": len(quotes),
        "month": month,
    }


# ---------------------------------------------------------------- The Reports

def reports_context(session) -> dict:
    from .routes import build_reports_context

    periods = []
    for key, label in [("this_month", "This month"), ("last_month", "Last month"), ("this_quarter", "This quarter"), ("this_year", "This year")]:
        report = build_reports_context(session, {"range": key})["report"]
        periods.append({"key": key, "label": label, "report": report})
    everything = build_reports_context(session, {"range": "all"})["report"]
    return {"periods": periods, "pipeline": everything["estimated_pipeline"], "ar_open": everything["ar_open"], "ap_open": everything["ap_open"],
            "this_year": date.today().year}


def tab_badges(session) -> dict:
    """Small counts on the tab buttons, so you can see at a glance where something waits."""
    today = date.today()
    late = sum(1 for i in session.query(Invoice).filter(Invoice.due_date < today)
               if invoice_counts(i) and invoice_balance(i) > 0)
    late += sum(1 for b in session.query(Bill).filter(Bill.due_date < today)
                if bill_counts(b) and bill_balance(b) > 0)
    return {"money": late} if late else {}


def dashboard_context(session, tab: str, week: date | None = None) -> dict:
    context = {"tab": tab, "tabs": TABS, "badges": tab_badges(session)}
    if tab == "work":
        context.update(work_context(session))
        context.update(week_calendar(session, "work", week, tab))
    elif tab == "money":
        context.update(money_context(session))
        context.update(week_calendar(session, "billing", week, tab))
    else:
        context.update(reports_context(session))
    return context
