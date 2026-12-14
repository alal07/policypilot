"""Run the deterministic tools on the public deadline_calc and database questions.

    python scripts/check_tools.py

For each question the expected value is read from the reference answer (a date, a yes/no, or a
business-day count) and compared with what the tool computes. Prints PASS / FAIL / KEY? per question.
KEY? = the tool follows the written rule and the reference answer contradicts itself (see notes).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from policypilot.tools import business_days as bd  # noqa: E402
from policypilot.tools.casedb import check_case  # noqa: E402

# question id -> how to compute it with the tools (the agent will choose these itself later)
PLAN = {
    "Q082": lambda: bd.deadline("reg_e_investigate", "2026-11-25")["due"],
    "Q083": lambda: bd.deadline("reg_e_extended_90", "2026-11-25")["due"],
    "Q085": lambda: bd.notice_timely("2026-09-25", "2026-11-25")["timely"],
    "Q086": lambda: bd.notice_timely("2026-09-24", "2026-11-25")["timely"],
    "Q088": lambda: bd.deadline("reg_e_honor_after_reversal", "2026-12-18")["due"],
    "Q089": lambda: bd.deadline("reg_z_resolve", "2026-10-05")["due"],
    "Q091": lambda: bd.deadline("reg_e_investigate", "2026-06-15")["due"],
    "Q092": lambda: bd.deadline("reg_e_investigate", "2026-10-07")["due"],
}
KNOWN_KEY_ISSUES = {
    "Q085": "reference says 'Yes — it is 61 days after the statement was sent, within 60 days'; 61 > 60. "
            "The rule (POL-001) and the case database (all 15 Reg E cases at 60 days timely, none at 61) say No.",
}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def expected(ans: str):
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December) "
                  r"(\d{1,2}), (\d{4})", ans)
    if m:
        return f"{m[3]}-{MONTHS[m[1].lower()]:02d}-{int(m[2]):02d}"
    return ans.strip().lower().startswith("yes")


def case_value(q: dict):
    cid = re.search(r"HL-\d{4}-\d{6}", q["question"])[0]
    r = check_case(cid)
    by = {c["check"]: c for c in r["checks"]}
    text = q["question"].lower()
    if "classification" in text:
        return by["classification"]["ok"] if "classification" in by else True, by.get("classification")
    if "timely" in text:
        return by["notice_timely"]["ok"], by["notice_timely"]
    c = by["provisional_credit_timing"]
    late_q = "was that late" in text
    return (not c["ok"]) if late_q else c["ok"], c


def main() -> int:
    qs = [json.loads(l) for l in open(ROOT / "eval" / "questions_public.jsonl", encoding="utf-8")]
    n_ok = n = 0
    for q in qs:
        if q["qtype"] not in ("deadline_calc", "database"):
            continue
        want = expected(q["answer"])
        if q["qtype"] == "database":
            want = q["answer"].lower().startswith("yes")
            got, detail = case_value(q)
            shown = f"{got} ({detail['value']})" if detail else got
        elif q["id"] in PLAN:
            got = PLAN[q["id"]]()
            shown = got
        else:
            print(f"SKIP  {q['id']}  no plan"); continue
        n += 1
        if got == want:
            n_ok += 1; tag = "PASS"
        else:
            tag = "KEY?" if q["id"] in KNOWN_KEY_ISSUES else "FAIL"
        print(f"{tag}  {q['id']} {q['qtype']:13s} want={want!s:12s} got={shown}")
        if tag == "KEY?":
            print(f"      {KNOWN_KEY_ISSUES[q['id']]}")
    print(f"\n{n_ok}/{n} match the reference answer")
    bad = n - n_ok - sum(1 for k in KNOWN_KEY_ISSUES)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
