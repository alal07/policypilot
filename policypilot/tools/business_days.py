"""Business-day and calendar-day deadline arithmetic for dispute timelines.

Rule (CPS-SOP-231 §4, MEMO-2018-11): "For dispute deadlines, a business day is Monday through
Friday, excluding federal holidays observed by the Federal Reserve Banks." Business-day deadlines
count forward beginning with the next day after the triggering event. Calendar-day deadlines are
the trigger date + N days and are not moved off weekends (the regulation says "no later than").

Holidays: data/real/calendar/us_federal_holidays.csv, rows with federal_reserve_closed = True.
(The case database's own `holidays` table also lists Saturday holidays and their Friday "observed"
dates, on which the Federal Reserve Banks are open; it is not used for counting.)
"""
from __future__ import annotations

import csv
import datetime as dt
from functools import lru_cache

from ..paths import DATA

CALENDAR = DATA / "real" / "calendar" / "us_federal_holidays.csv"
Date = dt.date | str


def _d(x: Date) -> dt.date:
    return x if isinstance(x, dt.date) else dt.date.fromisoformat(str(x)[:10])


@lru_cache(maxsize=1)
def holidays() -> dict[dt.date, str]:
    """Federal Reserve Bank holidays (observed dates) → name."""
    with open(CALENDAR, encoding="utf-8") as fh:
        return {dt.date.fromisoformat(r["date"]): r["name"] for r in csv.DictReader(fh)
                if r["federal_reserve_closed"] == "True"}


def coverage() -> tuple[dt.date, dt.date]:
    with open(CALENDAR, encoding="utf-8") as fh:
        ds = [dt.date.fromisoformat(r["date"]) for r in csv.DictReader(fh)]
    return dt.date(min(ds).year, 1, 1), dt.date(max(ds).year, 12, 31)


def _check_range(*ds: dt.date) -> None:
    lo, hi = coverage()
    for d in ds:
        if not lo <= d <= hi:
            raise ValueError(f"{d} is outside the holiday calendar ({lo}..{hi})")


def is_business_day(d: Date) -> bool:
    d = _d(d)
    return d.weekday() < 5 and d not in holidays()


def why_not_business_day(d: Date) -> str | None:
    d = _d(d)
    if d.weekday() >= 5:
        return d.strftime("%A")
    return holidays().get(d)


def add_business_days(start: Date, n: int) -> dict:
    """The n-th business day after `start` (start itself is day 0)."""
    s = _d(start)
    d, counted, skipped = s, 0, []
    while counted < n:
        d += dt.timedelta(days=1)
        _check_range(d)
        if is_business_day(d):
            counted += 1
        elif d.weekday() < 5:
            skipped.append({"date": d.isoformat(), "holiday": holidays()[d]})
    return {"start": s.isoformat(), "n": n, "unit": "business days", "due": d.isoformat(),
            "due_weekday": d.strftime("%A"), "holidays_skipped": skipped}


def business_days_between(start: Date, end: Date) -> dict:
    """Business days in (start, end]: how many business days after `start` `end` falls on."""
    s, e = _d(start), _d(end)
    _check_range(s, e)
    sign = 1 if e >= s else -1
    a, b = (s, e) if sign == 1 else (e, s)
    n, skipped, d = 0, [], a
    while d < b:
        d += dt.timedelta(days=1)
        if is_business_day(d):
            n += 1
        elif d.weekday() < 5:
            skipped.append({"date": d.isoformat(), "holiday": holidays()[d]})
    return {"start": s.isoformat(), "end": e.isoformat(), "business_days": sign * n,
            "calendar_days": (e - s).days, "holidays_skipped": skipped,
            "end_is_business_day": is_business_day(e)}


def add_calendar_days(start: Date, n: int) -> dict:
    s = _d(start)
    d = s + dt.timedelta(days=n)
    return {"start": s.isoformat(), "n": n, "unit": "calendar days", "due": d.isoformat(),
            "due_weekday": d.strftime("%A"), "due_is_business_day": is_business_day(d) if
            coverage()[0] <= d <= coverage()[1] else None}


# ------------------------------------------------------------------------------- named deadlines
# Each rule: (unit, n, trigger, where the number comes from). Quotes are the sentences the composer
# cites; they appear verbatim in POL-001 / POL-009 / XLS-DEADLINES / CPS-SOP-213.
RULES = {
    "reg_e_notice_timely": ("calendar", 60, "periodic statement sent", "POL-001",
        "A customer's notice of error is timely if Harborline receives it no later than 60 days after we sent the periodic statement on which the error first appeared."),
    "reg_e_investigate": ("business", 10, "notice of error received", "POL-001",
        "Harborline must investigate and determine whether an error occurred within 10 business days of receiving the notice of error."),
    "reg_e_new_account_initial": ("business", 20, "notice of error received", "POL-001",
        "For a transfer that occurred within 30 days after the first deposit to the account was made, the initial investigation period is 20 business days instead of 10."),
    "reg_e_provisional_credit": ("business", 10, "notice of error received", "POL-001",
        "If the investigation cannot be completed within 10 business days, Harborline may take up to 45 calendar days, provided that it provisionally credits the account for the amount in dispute within 10 business days of receiving the notice."),
    "reg_e_extended": ("calendar", 45, "notice of error received", "POL-001",
        "If the investigation cannot be completed within 10 business days, Harborline may take up to 45 calendar days, provided that it provisionally credits the account for the amount in dispute within 10 business days of receiving the notice."),
    "reg_e_extended_90": ("calendar", 90, "notice of error received", "POL-001",
        "The 45-day period is extended to 90 calendar days if the transfer was not initiated within a state, resulted from a point-of-sale debit card transaction, or occurred within 30 days after the first deposit to the account was made."),
    "reg_e_pc_notice": ("business", 2, "provisional credit posted", "CPS-SOP-211",
        "Harborline must tell the customer the amount and date of any provisional credit within 2 business days after crediting the account."),
    "reg_e_report_results": ("business", 3, "investigation completed", "CPS-SOP-212",
        "Harborline must report the results of the investigation to the customer within 3 business days after completing it."),
    "reg_e_honor_after_reversal": ("business", 5, "customer notified of the reversal", "CPS-SOP-213",
        "When Harborline debits a provisional credit after finding no error, it must continue to honor checks, drafts and preauthorized transfers to third parties, up to the amount of the provisional credit, for 5 business days after notifying the customer, without charging overdraft fees for them."),
    "reg_z_notice_timely": ("calendar", 60, "first periodic statement reflecting the error sent", "POL-009",
        "A credit card billing error notice is timely if Harborline receives it within 60 days after we sent the first periodic statement that reflected the error."),
    "reg_z_acknowledge": ("calendar", 30, "billing error notice received", "POL-009",
        "Harborline must acknowledge a billing error notice in writing within 30 days of receiving it, unless the dispute is resolved within that time."),
    "reg_z_resolve": ("calendar", 90, "billing error notice received", "POL-009",
        "Harborline must resolve a billing error within two complete billing cycles, and in no event later than 90 days after receiving the notice."),
}


def deadline(rule: str, trigger_date: Date) -> dict:
    """Due date for a named rule, with the source sentence to cite."""
    if rule not in RULES:
        raise KeyError(f"unknown rule {rule!r}; one of {sorted(RULES)}")
    unit, n, trigger, doc, quote = RULES[rule]
    out = add_business_days(trigger_date, n) if unit == "business" else add_calendar_days(trigger_date, n)
    return {"rule": rule, "trigger": trigger, **out, "source": {"doc_id": doc, "quote": quote}}


def notice_timely(statement_sent: Date, notice_received: Date, regulation: str = "REG_E") -> dict:
    """Timely if received no later than 60 days after the statement was sent (day 60 is still timely)."""
    rule = "reg_z_notice_timely" if regulation.upper() == "REG_Z" else "reg_e_notice_timely"
    last = add_calendar_days(statement_sent, 60)["due"]
    days = (_d(notice_received) - _d(statement_sent)).days
    return {"statement_sent": _d(statement_sent).isoformat(), "notice_received": _d(notice_received).isoformat(),
            "days_after_statement": days, "last_timely_date": last, "timely": days <= 60,
            "source": {"doc_id": RULES[rule][3], "quote": RULES[rule][4]}}
