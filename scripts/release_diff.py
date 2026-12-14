"""Before/after the change releases: how the same 117 questions are answered on each corpus state.

    python scripts/release_diff.py            # needs store/runs/<stage>/score.json for base, r1, r2 and
                                              # submission/score.json for r3 (run scripts/score.py on each first)
    -> store/runs/release_diff.md  (reference answers quoted: kept out of git)

For every question it compares, stage to stage, the cited document versions, the refusal flag and the answer's key
value (a date or amount), and the score against the reference. The reference answers describe the final state
(after release 3), so a lower score on an earlier state is expected exactly where a release changed the answer;
an unexpected change elsewhere points at run-to-run variation.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
STAGES = [("base", ROOT / "store" / "runs" / "base"),
          ("r1", ROOT / "store" / "runs" / "release-01_2026-11-25"),
          ("r2", ROOT / "store" / "runs" / "release-02_2026-11-27"),
          ("r3", ROOT / "submission")]
KEY_RX = re.compile(r"\$[\d,]+|\b(?:January|February|March|April|May|June|July|August|September|October|November|"
                    r"December) \d{1,2}, \d{4}|\b\d{4}-\d{2}-\d{2}\b|\b\d+ (?:business |calendar )?days\b")


MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}
# documents each release added, corrected, retired or deleted (submission/changes_applied.md)
TOUCHED = {"r1": {"CPS-SOP-211", "OB-2026-21"},
           "r2": {"OB-2026-21", "MEMO-2026-11", "WI-031", "DOP-211"},
           "r3": {"OB-2026-21"}}


def keys(answer: str, as_of: str) -> set[str]:
    """Key values in an answer, normalised: dates to ISO, trailing punctuation dropped, the as_of echo ignored."""
    out = set()
    for k in KEY_RX.findall(answer):
        k = k.rstrip(",.")
        m = re.match(r"(\w+) (\d{1,2}), (\d{4})", k)
        if m and m.group(1) in MONTHS:
            k = f"{m.group(3)}-{MONTHS[m.group(1)]:02d}-{int(m.group(2)):02d}"
        if k != as_of:
            out.add(k)
    return out


def load(stage_dir: Path):
    preds = {json.loads(l)["id"]: json.loads(l) for l in open(stage_dir / "predictions.jsonl", encoding="utf-8")}
    score = {r["id"]: r for r in json.load(open(stage_dir / "score.json", encoding="utf-8"))}
    return preds, score


def cited(p):
    return {f"{c['doc_id']} v{c['version']}" for c in p.get("citations", [])}


def main() -> int:
    qs = {json.loads(l)["id"]: json.loads(l) for l in open(ROOT / "eval" / "questions_public.jsonl", encoding="utf-8")}
    data = {name: load(d) for name, d in STAGES}
    lines = ["# Answers across the change releases", "",
             "Same 117 public questions, same agent, run on each corpus state. Scores are against the reference "
             "answers, which describe the state after release 3.", "",
             "| state | answer score | correct | partial | wrong | refused (7 unanswerable) | cost |",
             "|---|---|---|---|---|---|---|"]
    for name, _ in STAGES:
        preds, score = data[name]
        rs = [r for r in score.values() if r["grade"] != "key_issue"]
        tr_cost = sum(r.get("cost") or 0 for r in rs)
        lines.append(f"| {name} | {100 * sum(r['score'] for r in rs) / len(rs):.0f}% | "
                     f"{sum(r['grade'] == 'correct' for r in rs)} | {sum(r['grade'] == 'partial' for r in rs)} | "
                     f"{sum(r['grade'] in ('incorrect', 'missing') for r in rs)} | "
                     f"{sum(p['refused'] for p in preds.values())} | ${tr_cost:.2f} |")
    lines += ["", "## Questions whose answer changed between states", "",
              "Changed = different cited document versions, refusal flag or key values (dates, amounts, day counts).", ""]
    names = [n for n, _ in STAGES]
    summary_at = len(lines)
    n_changed = n_driven = 0
    for qid, q in qs.items():
        steps = []
        for a, b in zip(names, names[1:]):
            pa, pb = data[a][0].get(qid), data[b][0].get(qid)
            if not pa or not pb:
                continue
            ca, cb = cited(pa), cited(pb)
            ka, kb = keys(pa["answer"], q["as_of"]), keys(pb["answer"], q["as_of"])
            if ca != cb or pa["refused"] != pb["refused"] or ka != kb:
                docs = {x.split(" v")[0] for x in ca ^ cb}     # a touched document came into or left the citations
                steps.append((a, b, ca, cb, ka, kb, bool(docs & TOUCHED[b])))
        if not steps:
            continue
        n_changed += 1
        driven = any(x[6] for x in steps)
        n_driven += driven
        grades = " → ".join(f"{n}: {data[n][1][qid]['grade']}" for n in names if qid in data[n][1])
        tag = "release-driven (a document the release touched entered or left the citations)" if driven else "run-to-run variation"
        lines += [f"### {qid} · {q['qtype']} · as of {q['as_of']} · {tag}", "", f"**Q:** {q['question']}", "",
                  f"**Reference (after r3):** {q['answer']}", "", f"Grades: {grades}", ""]
        for a, b, ca, cb, ka, kb, _ in steps:
            bits = []
            if ca - cb:
                bits.append("dropped " + ", ".join(sorted(ca - cb)))
            if cb - ca:
                bits.append("added " + ", ".join(sorted(cb - ca)))
            if ka != kb:
                bits.append(f"key values {sorted(ka)} → {sorted(kb)}")
            lines.append(f"- **{a} → {b}:** " + ("; ".join(bits) or "refusal changed"))
        for n in names:
            p = data[n][0].get(qid)
            if p:
                lines.append(f"- *{n}:* {p['answer'][:400]}")
        lines.append("")
    lines.insert(summary_at, f"{n_changed} of {len(qs)} questions changed somewhere along the way: {n_driven} gained or lost a "
                             f"citation of a document the release touched (release-driven), {n_changed - n_driven} do not "
                             f"(run-to-run variation in wording or in which supporting documents are cited).\n")
    out = ROOT / "store" / "runs" / "release_diff.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:summary_at + 1]))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
