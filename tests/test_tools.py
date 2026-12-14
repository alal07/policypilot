"""Business-day calculator and read-only case-database tool."""
import sqlite3

import pytest

from policypilot.tools import business_days as bd
from policypilot.tools import casedb

need_db = pytest.mark.skipif(not casedb.DB.exists(), reason="needs data/db")
need_cal = pytest.mark.skipif(not bd.CALENDAR.exists(), reason="needs data/real/calendar")


@need_cal
def test_business_days_follow_fed_calendar():
    assert bd.is_business_day("2026-11-27")             # day after Thanksgiving: Fed open
    assert not bd.is_business_day("2026-11-26")         # Thanksgiving
    assert not bd.is_business_day("2026-06-19")         # Juneteenth (Fed closed from 2022)
    assert bd.is_business_day("2021-06-18")             # 2021 observed Juneteenth: Fed open
    assert bd.is_business_day("2020-07-03")             # Friday "observed" July 4th: Fed open


@need_cal
@pytest.mark.parametrize("rule,start,due", [
    ("reg_e_investigate", "2026-11-25", "2026-12-10"),          # skips Thanksgiving
    ("reg_e_investigate", "2026-06-15", "2026-06-30"),          # skips Juneteenth
    ("reg_e_investigate", "2026-10-07", "2026-10-22"),          # skips Columbus Day
    ("reg_e_honor_after_reversal", "2026-12-18", "2026-12-28"), # skips Christmas
    ("reg_e_extended_90", "2026-11-25", "2027-02-23"),          # calendar days
    ("reg_z_resolve", "2026-10-05", "2027-01-03"),              # calendar days, lands on a Sunday: not moved
])
def test_named_deadlines(rule, start, due):
    assert bd.deadline(rule, start)["due"] == due


@need_cal
def test_notice_timely_day_60_is_last_day():
    assert bd.notice_timely("2026-09-26", "2026-11-25")["timely"]        # 60 days
    assert not bd.notice_timely("2026-09-25", "2026-11-25")["timely"]    # 61 days


@need_cal
def test_business_days_between_counts_after_start():
    r = bd.business_days_between("2021-01-12", "2021-02-01")
    assert r["business_days"] == 13 and r["holidays_skipped"][0]["holiday"].startswith("Martin Luther King")


@need_cal
def test_outside_calendar_raises():
    with pytest.raises(ValueError):
        bd.add_business_days("2030-01-02", 5)


@need_db
@pytest.mark.parametrize("sql", ["DELETE FROM dispute_cases", "UPDATE accounts SET status = 'x'",
                                 "SELECT 1; DROP TABLE holidays", "PRAGMA writable_schema = 1"])
def test_query_rejects_writes(sql):
    with pytest.raises(ValueError):
        casedb.query(sql)


@need_db
def test_connection_itself_is_read_only():
    con = casedb.connect()
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("INSERT INTO holidays VALUES ('2030-01-01', 'x')")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("ATTACH DATABASE ':memory:' AS x")


@need_db
def test_query_caps_rows():
    r = casedb.query("SELECT case_id FROM dispute_cases", limit=5)
    assert len(r["rows"]) == 5 and r["truncated"]


@need_db
@pytest.mark.parametrize("case_id,check,ok", [
    ("HL-2021-005253", "provisional_credit_timing", False),   # 13 business days
    ("HL-2021-000544", "provisional_credit_timing", True),    # 8 business days
    ("HL-2025-000139", "provisional_credit_timing", True),    # 11 bd, but new account: 20 allowed
    ("HL-2022-000335", "classification", False),              # Fedwire wire opened as Reg E
    ("HL-2023-000031", "notice_timely", False),               # 86 days
])
def test_check_case(case_id, check, ok):
    r = casedb.check_case(case_id)
    assert {c["check"]: c for c in r["checks"]}[check]["ok"] is ok


@need_db
def test_timely_rule_agrees_with_database_flag():
    rows = casedb.query("SELECT statement_sent_date, notice_date, timely_notice, regulation FROM dispute_cases "
                        "WHERE statement_sent_date IS NOT NULL LIMIT 200")["rows"]
    for sent, notice, flag, reg in rows:
        assert bd.notice_timely(sent, notice, reg)["timely"] == bool(flag)


def test_unknown_case():
    if not casedb.DB.exists():
        pytest.skip("needs data/db")
    assert casedb.check_case("HL-1999-000000") == {"case_id": "HL-1999-000000", "found": False}
