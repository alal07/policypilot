"""Check each state (base, after release 01, 02, 03) against docs/architecture/CHANGE_FEED_PLAN.md.

    python scripts/check_changes.py          (after python -m policypilot.changes)

Prints one line per check: PASS / FAIL, the state it ran on, and what was found.
Exit code 1 if any check fails.
"""
from __future__ import annotations

import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from policypilot.index.search import Searcher  # noqa: E402

SNAP = ROOT / "store" / "snapshots"
STATES = ["base", "release-01_2026-11-25", "release-02_2026-11-27", "release-03_2026-11-28"]
SHORT = {"base": "base", "release-01_2026-11-25": "r1", "release-02_2026-11-27": "r2", "release-03_2026-11-28": "r3"}
results: list[bool] = []


def check(state: str, name: str, ok: bool, found) -> None:
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {SHORT[state]:4s} {name:62s} {found}")


def ids(hits) -> list[str]:
    return sorted({h.version_id for h in hits})


def main() -> int:
    S = {s: Searcher(SNAP / s / "index.sqlite") for s in STATES if (SNAP / s / "index.sqlite").exists()}
    if len(S) < 4:
        print("run python -m policypilot.changes first")
        return 1
    thr = "debit card ATM claims automatically provisionally credited ClaimTrack threshold"
    for s, x in S.items():
        # CPS-SOP-211: v2 in force before Dec 1 in every state; v3 only from Dec 1 and only once released
        v_1126 = [v["version_id"] for v in x.in_force("2026-11-26", "CPS-SOP-211")]
        v_1202 = [v["version_id"] for v in x.in_force("2026-12-02", "CPS-SOP-211")]
        check(s, "CPS-SOP-211 in force 2026-11-26 is v2", v_1126 == ["CPS-SOP-211@v2"], v_1126)
        want = ["CPS-SOP-211@v2"] if s == "base" else ["CPS-SOP-211@v3"]
        check(s, f"CPS-SOP-211 in force 2026-12-02 is {want[0][-2:]}", v_1202 == want, v_1202)
        # Q002-style question as of the snapshot date must not change after any release
        h = x.search("internal target decide post provisional credit business day", as_of="2026-11-23", k=5,
                     doc_ids=["CPS-SOP-211"])
        check(s, "as of 2026-11-23 the SOP answer is still v2", ids(h) == ["CPS-SOP-211@v2"], ids(h))
        # scheduled mode: on 11-26 v3 is announced but not yet in force
        h = x.search(thr, as_of="2026-11-26", mode="scheduled", k=10, doc_ids=["CPS-SOP-211"])
        want = [] if s == "base" else ["CPS-SOP-211@v3"]
        check(s, "scheduled (announced, not in force) on 2026-11-26", ids(h) == want, ids(h))

    r3 = S["release-03_2026-11-28"]
    # Q048: as of 2026-12-02 the threshold answer cites CPS-SOP-211 v3 and OB-2026-21 v3
    q = "As of December 2, 2026, what is the auto-provisional credit threshold for debit card claims?"
    quote = "Debit card and ATM claims of $500 or less are automatically provisionally credited"
    h = r3.search(q, as_of="2026-12-02", k=10)
    got = sorted({x.version_id for x in h if "$500" in x.raw_text})
    check("release-03_2026-11-28", "Q048 raw question: $500 evidence from SOP v3 + OB v3 in top 10",
          {"CPS-SOP-211@v3", "OB-2026-21@v3"} <= set(got), got)
    # the exact cited sentence does not contain "threshold": a reworded query (the agent's job) finds it
    h = r3.search("debit card ATM claims $500 or less automatically provisionally credited",
                  as_of="2026-12-02", k=10)
    got = sorted({x.version_id for x in h if quote in x.raw_text})
    check("release-03_2026-11-28", "Q048 exact quote, reworded query, top 10",
          got == ["CPS-SOP-211@v3", "OB-2026-21@v3"], got)
    h = S["base"].search(q, as_of="2026-12-02", k=10)
    check("base", "Q048 before release 01: no $500 evidence anywhere",
          not any("$500" in x.raw_text for x in h), [x.version_id for x in h if "$500" in x.raw_text][:3])
    # corrections: only the latest bulletin in default search; earlier ones under as-known-at
    for s, want in (("release-01_2026-11-25", ["OB-2026-21@v1"]), ("release-02_2026-11-27", ["OB-2026-21@v2"]),
                    ("release-03_2026-11-28", ["OB-2026-21@v3"])):
        h = S[s].search(thr, as_of="2026-11-29", k=50, doc_ids=["OB-2026-21"])
        check(s, "OB-2026-21 default search shows only the latest version", ids(h) == want, ids(h))
    for at, want in (("2026-11-25T12:00:00-05:00", ["OB-2026-21@v1"]), ("2026-11-27T15:00:00-05:00", ["OB-2026-21@v2"]),
                     ("2026-11-28", ["OB-2026-21@v3"])):
        h = r3.search(thr, as_of="2026-11-29", k=50, doc_ids=["OB-2026-21"], known_at=at)
        check("release-03_2026-11-28", f"as known at {at[:16]} → {want[0][-2:]}", ids(h) == want, ids(h))
    h = r3.search("QuickSend claims auto-provisional credit", as_of="2026-11-29", k=50, doc_ids=["OB-2026-21"])
    qs = [x.raw_text for x in h if "QuickSend" in x.raw_text and "Harborline QuickSend claims" == x.raw_text.strip()]
    check("release-03_2026-11-28", "v1's 'QuickSend included' line hidden by default", not qs, qs[:1])
    # RETIRE WI-031: gone for dates from 2026-11-27, still there for 2020
    wi = "refer fraud operations"
    for s in ("release-02_2026-11-27", "release-03_2026-11-28"):
        late = S[s].search(wi, as_of="2026-11-28", k=50, doc_ids=["WI-031"])
        early = S[s].search(wi, as_of="2020-11-16", k=50, doc_ids=["WI-031"])
        check(s, "WI-031 absent on 2026-11-28, present on 2020-11-16", not late and bool(early),
              f"late={len(late)} early={len(early)}")
    late = S["release-01_2026-11-25"].search(wi, as_of="2026-11-28", k=50, doc_ids=["WI-031"])
    check("release-01_2026-11-25", "WI-031 still present before the RETIRE release", bool(late), len(late))
    # DELETE: the shared-drive FINAL.docx has no file row and a tombstone
    for s, x in S.items():
        n = x.con.execute("SELECT count(*) FROM files WHERE path LIKE '%Provisional Credit Procedure FINAL.docx'").fetchone()[0]
        t = x.tombstones("FINAL.docx")
        want_gone = s in ("release-02_2026-11-27", "release-03_2026-11-28")
        check(s, "FINAL.docx " + ("deleted + tombstone" if want_gone else "still present"),
              (n == 0 and len(t) == 1) if want_gone else (n == 1 and not t),
              f"files={n} tombstones={[(y['was_version'], y['justified_by']) for y in t]}")
    # Q071: record mode finds the memo that retired WI-031, even for a question dated before it
    h = r3.search("Which document retired WI-031, and why?", as_of="2026-11-23", mode="record", k=10)
    check("release-03_2026-11-28", "Q071 MEMO-2026-11 in record-mode top 10", "MEMO-2026-11@v1" in ids(h), ids(h)[:5])
    # archived bytes still quote exactly for the replaced versions
    for vid in ("CPS-SOP-211@v2", "OB-2026-21@v1", "OB-2026-21@v2"):
        row = r3.con.execute("SELECT count(*) FROM spans WHERE version_id = ?", (vid,)).fetchone()[0]
        check("release-03_2026-11-28", f"{vid} spans kept (archived, citable for its dates)", row > 0, row)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
