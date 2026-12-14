"""Read-only access to the case database (data/db/harborline_disputes.sqlite) plus per-case checks.

Safety: the database is opened read-only (mode=ro, query_only), an authorizer allows only reads,
`query()` accepts a single SELECT / WITH statement, and results are capped. The agent can look
things up but can never change a record.

`check_case()` recomputes, from the raw dates, the facts a reviewer asks about: was the notice
timely, which initial / extended period applies (new account, point of sale, foreign), how many
business days the provisional credit and the determination took, and whether the regulation the
case was opened under fits the transaction (a Fedwire wire is not an EFT under Regulation E).
Every check carries the rule sentence it applies, for citation.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3

from ..paths import DATA
from . import business_days as bd

DB = DATA / "db" / "harborline_disputes.sqlite"
MAX_ROWS = 200
CASE_ID = re.compile(r"\bHL-\d{4}-\d{6}\b")
_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}


def _authorizer(action, *_):
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


def connect(db=DB) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.set_authorizer(_authorizer)
    return con


def schema(con: sqlite3.Connection | None = None) -> dict[str, list[str]]:
    con = con or connect()
    con.set_authorizer(None)
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {n: [c[1] for c in con.execute(f'PRAGMA table_info("{n}")')] for n in names}
    finally:
        con.set_authorizer(_authorizer)


def query(sql: str, params: tuple | dict = (), limit: int = MAX_ROWS, con=None) -> dict:
    """Run one read-only SELECT. Returns {columns, rows, truncated}."""
    s = sql.strip().rstrip(";").strip()
    if ";" in s:
        raise ValueError("one statement only")
    if not re.match(r"(?is)^(select|with)\b", s):
        raise ValueError("only SELECT / WITH queries are allowed")
    con = con or connect()
    cur = con.execute(s, params)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchmany(min(limit, MAX_ROWS) + 1)
    return {"columns": cols, "rows": [list(r) for r in rows[:limit]], "truncated": len(rows) > limit}


def _one(con, sql, *p) -> dict | None:
    r = con.execute(sql, p).fetchone()
    return dict(r) if r else None


def get_case(case_id: str, con=None) -> dict | None:
    """The case with its account, card, transaction, events, letters, chargebacks and analyst."""
    con = con or connect()
    c = _one(con, "SELECT * FROM dispute_cases WHERE case_id = ?", case_id)
    if not c:
        return None
    out = {"case": c,
           "account": _one(con, "SELECT * FROM accounts WHERE account_id = ?", c["account_id"]),
           "transaction": _one(con, "SELECT * FROM transactions WHERE txn_id = ?", c["txn_id"]),
           "analyst": _one(con, "SELECT * FROM analysts WHERE analyst_id = ?", c["assigned_analyst"]),
           "events": [dict(r) for r in con.execute(
               "SELECT event_date, event_type, actor, detail FROM case_events WHERE case_id = ? "
               "ORDER BY event_date, event_id", (case_id,))],
           "letters": [dict(r) for r in con.execute(
               "SELECT * FROM letters WHERE case_id = ? ORDER BY sent_date", (case_id,))],
           "chargebacks": [dict(r) for r in con.execute(
               "SELECT * FROM chargebacks WHERE case_id = ?", (case_id,))]}
    t = out["transaction"]
    out["card"] = _one(con, "SELECT * FROM cards WHERE card_id = ?", t["card_id"]) if t and t["card_id"] else None
    return out


def _chk(name, ok, value, limit, explain, rule=None) -> dict:
    src = None
    if rule:
        src = {"doc_id": bd.RULES[rule][3], "quote": bd.RULES[rule][4]}
    return {"check": name, "ok": ok, "value": value, "limit": limit, "explanation": explain, "source": src}


WIRE_RULE = {"doc_id": "POL-001", "quote": "Wire transfers made through Fedwire or a similar wire transfer system "
             "are not electronic fund transfers under Regulation E and are handled under the Wire Transfer "
             "Agreement, not this procedure."}


def check_case(case_id: str, con=None) -> dict:
    """Recompute the timing and coverage facts of one case from its raw dates."""
    rec = get_case(case_id, con)
    if rec is None:
        return {"case_id": case_id, "found": False}
    c, a, t = rec["case"], rec["account"] or {}, rec["transaction"] or {}
    checks: list[dict] = []
    # coverage / classification
    channel = (t.get("channel") or "").upper()
    if channel == "WIRE":
        ok = c["regulation"] not in ("REG_E", "REG_E_LIMITED")
        checks.append({"check": "classification", "ok": ok, "value": f"{c['regulation']} / txn channel WIRE "
                       f"({t.get('merchant_name')})", "limit": "wire transfers are not EFTs under Regulation E",
                       "explanation": ("opened under Regulation E, but the disputed item is a Fedwire wire transfer, "
                                       "which is not an electronic fund transfer; it belongs under the Wire Transfer Agreement")
                       if not ok else "wire transfer correctly treated as not covered by Regulation E",
                       "source": WIRE_RULE})
    elif a.get("account_type") == "credit" and c["regulation"] != "REG_Z":
        checks.append({"check": "classification", "ok": False, "value": c["regulation"],
                       "limit": "credit card account → Regulation Z", "explanation":
                       "credit card billing disputes are handled under Regulation Z (POL-009)", "source": None})
    reg = c["regulation"]
    # timely notice
    if c["statement_sent_date"] and c["notice_date"]:
        nt = bd.notice_timely(c["statement_sent_date"], c["notice_date"], "REG_Z" if reg == "REG_Z" else "REG_E")
        dd = nt["days_after_statement"]
        when = (f"{dd} days after the statement sent {nt['statement_sent']}" if dd >= 0 else
                f"received {-dd} days before the statement was sent ({nt['statement_sent']})")
        checks.append(_chk("notice_timely", nt["timely"], when, "60 days", f"notice {nt['notice_received']}; last timely "
                           f"date {nt['last_timely_date']}", "reg_z_notice_timely" if reg == "REG_Z" else "reg_e_notice_timely"))
    if reg in ("REG_E", "REG_E_LIMITED"):
        # new account: transfer within 30 days after the first deposit
        new_acct = bool(c["new_account"])
        if a.get("first_deposit_date") and t.get("txn_date"):
            gap = (dt.date.fromisoformat(t["txn_date"]) - dt.date.fromisoformat(a["first_deposit_date"])).days
            new_acct = 0 <= gap <= 30
            checks.append({"check": "new_account", "ok": None, "value": new_acct,
                           "limit": "transfer within 30 days after first deposit",
                           "explanation": f"first deposit {a['first_deposit_date']}, transfer {t['txn_date']} ({gap} days later)"
                                          + ("" if new_acct == bool(c["new_account"]) else
                                             f"; the case record says new_account={bool(c['new_account'])}"),
                           "source": {"doc_id": "POL-001", "quote": bd.RULES["reg_e_new_account_initial"][4]}})
        initial = 20 if new_acct else 10
        ext = 90 if (new_acct or c["point_of_sale"] or c["foreign_initiated"]) else 45
        why = [w for w, f in (("new account", new_acct), ("point-of-sale debit card", c["point_of_sale"]),
                              ("foreign-initiated", c["foreign_initiated"])) if f]
        checks.append({"check": "periods", "ok": None, "value": {"initial_business_days": initial,
                       "extended_calendar_days": ext}, "limit": None,
                       "explanation": "extended to 90 days: " + ", ".join(why) if why else "standard 10 / 45",
                       "source": {"doc_id": "POL-001", "quote": bd.RULES["reg_e_extended_90" if ext == 90 else "reg_e_extended"][4]}})
        if c["provisional_credit_date"]:
            n = bd.business_days_between(c["notice_date"], c["provisional_credit_date"])
            hol = ", ".join(f"{h['date']} {h['holiday']}" for h in n["holidays_skipped"])
            checks.append(_chk("provisional_credit_timing", n["business_days"] <= initial,
                               f"{n['business_days']} business days (notice {c['notice_date']}, credit "
                               f"{c['provisional_credit_date']})", f"{initial} business days",
                               ("new account: 20-business-day initial period" if initial == 20 else "not a new account")
                               + (f"; holidays skipped: {hol}" if hol else ""),
                               "reg_e_new_account_initial" if initial == 20 else "reg_e_provisional_credit"))
        if c["determination_date"] and c["determination"] not in ("PENDING", "WITHDRAWN"):
            n = bd.business_days_between(c["notice_date"], c["determination_date"])
            within_initial = n["business_days"] <= initial
            ok = within_initial or (bool(c["provisional_credit_date"]) and n["calendar_days"] <= ext)
            checks.append(_chk("determination_timing", ok, f"{n['business_days']} business days / "
                               f"{n['calendar_days']} calendar days", f"{initial} business days, or {ext} calendar "
                               f"days with provisional credit", "within the initial period" if within_initial else
                               ("extended period used; provisional credit was given" if c["provisional_credit_date"]
                                else "past the initial period without provisional credit"),
                               "reg_e_extended_90" if ext == 90 else "reg_e_extended"))
    if reg == "REG_Z" and c["determination_date"] and c["determination"] not in ("PENDING", "WITHDRAWN"):
        days = (dt.date.fromisoformat(c["determination_date"]) - dt.date.fromisoformat(c["notice_date"])).days
        checks.append(_chk("reg_z_resolution", days <= 90, f"{days} calendar days", "90 days",
                           f"notice {c['notice_date']}, resolved {c['determination_date']}", "reg_z_resolve"))
    if c["reversal_date"]:
        h = bd.deadline("reg_e_honor_after_reversal", c["reversal_date"])
        checks.append({"check": "honor_after_reversal", "ok": None, "value": h["due"], "limit": "5 business days",
                       "explanation": f"keep honoring third-party items through {h['due']}", "source": h["source"]})
    return {"case_id": case_id, "found": True, "case": c, "checks": checks}
