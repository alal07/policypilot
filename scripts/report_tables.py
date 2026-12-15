"""Print the tables of submission/EVAL_REPORT.md from the score and trace files, as Markdown.

    python scripts/report_tables.py

Needs the four scored runs (python -m policypilot run [--stage …], then scripts/score.py on each):
    base  store/runs/base/                     (score.json, traces/)
    r1    store/runs/release-01_2026-11-25/
    r2    store/runs/release-02_2026-11-27/
    r3    submission/score.json + store/runs/live/traces/
Optional: store/runs/live_run1_score.json and store/runs/live_run1_traces/ (the first full run, uncached: timing and cost).
"""
from __future__ import annotations

import json
import re
import statistics as st
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "store" / "runs"
STAGES = [("base", RUNS / "base" / "score.json", RUNS / "base" / "traces"),
          ("r1", RUNS / "release-01_2026-11-25" / "score.json", RUNS / "release-01_2026-11-25" / "traces"),
          ("r2", RUNS / "release-02_2026-11-27" / "score.json", RUNS / "release-02_2026-11-27" / "traces"),
          ("r3", ROOT / "submission" / "score.json", RUNS / "live" / "traces")]


def scored(rows):
    return [r for r in rows if r["grade"] != "key_issue"]


def pct(rs):
    return f"{100 * sum(r['score'] for r in rs) / len(rs):.0f}%" if rs else "–"


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def p(x):
    return "–" if x is None else f"{100 * x:.0f}%"


def main() -> int:
    data = {n: json.load(open(f, encoding="utf-8")) for n, f, _ in STAGES if f.exists()}
    missing = [n for n, f, _ in STAGES if not f.exists()]
    if missing:
        print(f"missing score files for: {', '.join(missing)}", file=sys.stderr)
    names = list(data)
    types = sorted({r["qtype"] for r in data[names[-1]]})

    print("## Answer score per question type and corpus state\n")
    print("| Question type | n | " + " | ".join(names) + " |")
    print("|:--|--:|" + "--:|" * len(names))
    for t in types + ["All"]:
        cells = []
        for n in names:
            rs = [r for r in scored(data[n]) if t == "All" or r["qtype"] == t]
            cells.append(pct(rs))
        n_t = len([r for r in scored(data[names[-1]]) if t == "All" or r["qtype"] == t])
        print(f"| {t} | {n_t} | " + " | ".join(cells) + " |")
    print("| correct / partial / wrong | | " + " | ".join(
        f"{sum(r['grade'] == 'correct' for r in scored(data[n]))} / {sum(r['grade'] == 'partial' for r in scored(data[n]))}"
        f" / {sum(r['grade'] in ('incorrect', 'missing') for r in scored(data[n]))}" for n in names) + " |")

    print("\n## Other measures per state\n")
    print("| | " + " | ".join(names) + " |")
    print("|:--|" + "--:|" * len(names))
    rows = {
        "Unanswerable refused (of 7)": lambda rs: sum(bool(r.get("refused")) for r in rs if r.get("should_refuse")),
        "Answerable questions refused": lambda rs: sum(bool(r.get("refused")) for r in rs if r.get("should_refuse") is False),
        "reg_refs: reference cite present (of 29)": lambda rs: sum(bool(r.get("reg_ok")) for r in rs if r.get("reg_ok") is not None),
        "reg_refs: exact match incl. both empty (of 117)": lambda rs: sum(bool(r.get("reg_exact")) for r in rs),
        "Rule-type citations outside validity": lambda rs: f"{sum((r.get('leak') or [0, 0])[0] for r in rs)} / "
                                                           f"{sum((r.get('leak') or [0, 0])[1] for r in rs)}",
    }
    for label, fn in rows.items():
        print(f"| {label} | " + " | ".join(str(fn(data[n])) for n in names) + " |")

    last = scored(data[names[-1]])
    cs = [r["cites"] for r in last if r.get("cites")]
    ce = [r["cites_noexp"] for r in last if r.get("cites_noexp")]
    nv = sum(c["n_pred"] for c in cs)
    print(f"\n## Citation quality ({names[-1]})\n")
    print("| Measure | with same-sentence expansion | without |")
    print("|:--|--:|--:|")
    print(f"| Quotes found word for word in the cited version | {p(sum(c['valid'] for c in cs) / nv if nv else None)} | |")
    for key, label in (("doc_recall", "Reference documents cited"), ("dv_recall", "Reference document versions cited"),
                       ("precision", "Precision"), ("quote_f1", "Quote token overlap")):
        print(f"| {label} | {p(mean([c[key] for c in cs]))} | {p(mean([c[key] for c in ce]))} |")
    print("\nPrecision by type: " + ", ".join(
        f"{t} {p(mean([r['cites']['precision'] for r in last if r['qtype'] == t and r.get('cites')]))}" for t in types
        if t != "unanswerable"))

    print(f"\n## Refusals ({names[-1]})\n")
    every = data[names[-1]]                       # refusals count every question, Q085 included
    un = [r for r in every if r.get("should_refuse")]
    an = [r for r in every if r.get("should_refuse") is False]
    print("| | refused | answered |\n|:--|--:|--:|")
    print(f"| unanswerable ({len(un)}) | {sum(bool(r['refused']) for r in un)} | {sum(not r['refused'] for r in un)} |")
    print(f"| answerable ({len(an)}) | {sum(bool(r['refused']) for r in an)} | {sum(not r['refused'] for r in an)} |")

    run1 = RUNS / "live_run1_score.json"
    if run1.exists():
        r1_all = json.load(open(run1, encoding="utf-8"))
        r1 = scored(r1_all)
        print("\n## Development: run 1 vs final run (same corpus state)\n")
        print("| Question type | run 1 | final |\n|:--|--:|--:|")
        for t in types + ["All"]:
            print(f"| {t} | {pct([r for r in r1 if t == 'All' or r['qtype'] == t])} | "
                  f"{pct([r for r in last if t == 'All' or r['qtype'] == t])} |")
        print(f"| reg_refs: reference cite present | {sum(bool(r.get('reg_ok')) for r in r1_all if r.get('reg_ok') is not None)} | "
              f"{sum(bool(r.get('reg_ok')) for r in every if r.get('reg_ok') is not None)} |")
        old = {r["id"]: r["grade"] for r in r1}
        moved = [f"{r['id']} {old[r['id']]} → {r['grade']}" for r in last if r["id"] in old and old[r["id"]] != r["grade"]]
        print(f"\nGrades that moved: {', '.join(moved) or 'none'}")

    # timing and cost from the first full run, made with an empty cache. Later partial re-runs (logged in
    # store/runs/live_try*.log) overwrote some of its traces in the copied folder: those questions are left out.
    tdir = RUNS / "live_run1_traces" if (RUNS / "live_run1_traces").exists() else STAGES[-1][2]
    rerun = set()
    if tdir.name == "live_run1_traces":
        for log in RUNS.glob("live_try*.log"):
            rerun |= set(re.findall(r"^\[\d+/\d+\] (Q\d+)", log.read_text(encoding="utf-8"), re.M))
    tr = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(tdir.glob("*.json")) if f.stem not in rerun]
    if tr:
        secs = sorted(t["seconds"] for t in tr)
        print(f"\n## Cost and effort ({tdir.name}: {len(tr)} traces"
              f"{f', {len(rerun)} re-run questions left out' if rerun else ''})\n")
        print(f"- cost per question: mean ${st.mean(t['cost_usd'] for t in tr):.3f}, total ${sum(t['cost_usd'] for t in tr):.2f}")
        print(f"- seconds per question: median {st.median(secs):.1f}, p90 {secs[int(0.9 * len(secs))]:.1f}, max {secs[-1]:.1f}")
        print(f"- model turns: median {st.median(t['turns'] for t in tr)}, max {max(t['turns'] for t in tr)}; "
              f"tool calls: median {st.median(len(t['tool_calls']) for t in tr)}, max {max(len(t['tool_calls']) for t in tr)}")
        print(f"- router modes: {dict(Counter(t['router']['mode'] for t in tr))}")
        print(f"- tool calls by tool: {dict(Counter(c['tool'] for t in tr for c in t['tool_calls']).most_common())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
