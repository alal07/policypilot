"""Hand-check of the LLM judge (EVAL_PLAN: agreement >= 85% before its scores are quoted).

    python scripts/grader_sheet.py make     # -> store/review/grader_check.md (30 judged answers)
    python scripts/grader_sheet.py tally    # reads your marks back and reports agreement

Takes every answer the judge graded partial or incorrect, then fills up to 30 with a fixed-seed random sample of
judged-correct answers spread over question types. Deadline / database answers are left out: they are scored by
exact match, not by the judge. For each item, mark the line "Your grade:" with correct / partial / incorrect.
The sheet holds the course's reference answers, so it lives in store/ (git-ignored).
"""
from __future__ import annotations

import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
SHEET = ROOT / "store" / "review" / "grader_check.md"
N = 30


def make() -> None:
    qs = {json.loads(l)["id"]: json.loads(l) for l in open(ROOT / "eval" / "questions_public.jsonl", encoding="utf-8")}
    preds = {json.loads(l)["id"]: json.loads(l) for l in open(ROOT / "submission" / "predictions.jsonl", encoding="utf-8")}
    rows = json.load(open(ROOT / "submission" / "score.json", encoding="utf-8"))
    judged = [r for r in rows if r["qtype"] not in ("deadline_calc", "database") and r["grade"] in
              ("correct", "partial", "incorrect")]
    pick = [r for r in judged if r["grade"] != "correct"]
    by = defaultdict(list)
    for r in judged:
        if r["grade"] == "correct":
            by[r["qtype"]].append(r)
    rng = random.Random(7)
    pool = []
    for t in sorted(by):
        rng.shuffle(by[t])
    while len(pick) + len(pool) < N and any(by.values()):
        for t in sorted(by):
            if by[t] and len(pick) + len(pool) < N:
                pool.append(by[t].pop())
    pick = sorted(pick + pool, key=lambda r: r["id"])
    rng.shuffle(pick)            # so the judge's partials are not grouped together

    out = ["# Grader check", "",
           f"{len(pick)} answers graded by the Claude judge. For each, read the reference and the prediction and write "
           "your own grade after **Your grade:** (correct / partial / incorrect), using the same rubric:",
           "", "- **correct**: every key fact of the reference is present and nothing contradicts it (extra correct "
           "detail is fine)", "- **partial**: the main fact is right but a secondary key fact is missing or vague",
           "- **incorrect**: the main fact is missing or wrong, or something contradicts the reference", "",
           "The judge's grade is at the end of each item; cover it if you want a blind check. Then run "
           "`python scripts/grader_sheet.py tally`.", ""]
    for k, r in enumerate(pick, 1):
        q, p = qs[r["id"]], preds[r["id"]]
        out += ["---", "", f"## {k}. {r['id']} · {q['qtype']} · as of {q['as_of']}", "",
                f"**Question:** {q['question']}", "", f"**Reference:** {q['answer']}", "",
                f"**Prediction:** {p['answer']}", "", "**Your grade:** ", "",
                f"<sub>Judge: {r['grade']}. {r['reason']}</sub>", ""]
    SHEET.parent.mkdir(parents=True, exist_ok=True)
    SHEET.write_text("\n".join(out), encoding="utf-8")
    print(f"wrote {len(pick)} items to {SHEET}")


def tally() -> None:
    text = SHEET.read_text(encoding="utf-8")
    items = re.findall(r"## \d+\. (Q\d+).*?\*\*Your grade:\*\*\s*([a-zA-Z]*).*?Judge: (\w+)\.", text, re.S)
    marked = [(i, y.lower(), j) for i, y, j in items if y.lower() in ("correct", "partial", "incorrect")]
    if not marked:
        print("no grades marked yet")
        return
    agree = [m for m in marked if m[1] == m[2]]
    print(f"marked {len(marked)}/{len(items)}; exact agreement {len(agree)}/{len(marked)} "
          f"= {100 * len(agree) / len(marked):.0f}% (target >= 85%)")
    for i, y, j in marked:
        if y != j:
            print(f"  {i}: you {y}, judge {j}")


if __name__ == "__main__":
    {"make": make, "tally": tally}[sys.argv[1] if len(sys.argv) > 1 else "make"]()
