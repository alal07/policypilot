"""Score predictions against the public reference answers (docs/architecture/EVAL_PLAN.md §2).

    python scripts/score.py                                   # submission/predictions.jsonl, live index
    python scripts/score.py --pred store/runs/base/predictions.jsonl --stage base
    python scripts/score.py --no-judge                        # deterministic metrics only (free)

Answer correctness (35% of the grade)
  - deadline_calc / database: exact match on the key value (ISO date, or yes/no from the first clause).
  - unanswerable: refused == true.
  - everything else: an LLM judge (Claude, fixed rubric, cached) grades correct / partial / incorrect
    against the reference answer. It sees the question, reference and prediction, not the citations.
  - answered questions that should have been refused, and refusals of answerable ones, are counted apart.
Citation quality (15%)
  - quote validity: every predicted quote is an exact substring of a span of the cited doc version (target 100%)
  - doc recall / doc+version recall: share of reference (doc_id[, version]) pairs among the predicted ones
  - precision: share of predicted (doc_id, version) pairs that are in the reference
  - quote overlap: token F1 between reference and predicted quotes of matched pairs
  - "no expansion" variant: the same metrics without the same-sentence citations added by the quote checker
Dates & versions (20%): accuracy on as_of questions and on questions dated before the snapshot; temporal
  leakage = share of citations on rule-type questions whose version was not in force on as_of.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from policypilot.index.build import DB  # noqa: E402
from policypilot.index.spans import tokens  # noqa: E402

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
DATE_RX = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                     r" (\d{1,2}), (\d{4})|(\d{4})-(\d{2})-(\d{2})")
EXACT_TYPES = {"deadline_calc", "database"}
RULE_TYPES = {"fact", "as_of", "deadline_calc", "conflict"}
KNOWN_KEY_ISSUES = {"Q085"}   # reference contradicts itself (see scripts/check_tools.py)

JUDGE_SYSTEM = """You grade answers from a bank-policy question-answering system against a reference answer.
Grade only the substance: are the reference's key facts (values, dates, names, verdict, governing document
or version when the reference names one) present in the prediction, and does the prediction state anything
that contradicts the reference? Extra correct detail is fine. Wording, length and citations do not matter.
- correct: every key fact of the reference is present and nothing contradicts it.
- partial: the main fact is right but a secondary key fact is missing or vague.
- incorrect: the main fact is missing or wrong, or something contradicts the reference.
For a reference that says the question is not covered by the documents: correct = the prediction says it could
not find the answer and states no invented specifics; incorrect otherwise."""
JUDGE_SCHEMA = {"type": "object", "properties": {
    "grade": {"type": "string", "enum": ["correct", "partial", "incorrect"]},
    "reason": {"type": "string"}}, "required": ["grade", "reason"], "additionalProperties": False}


def key_value(ans: str):
    m = DATE_RX.search(ans)
    if m:
        if m.group(1):
            return f"{m.group(3)}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
        return f"{m.group(4)}-{m.group(5)}-{m.group(6)}"
    return None


def yes_no(ans: str):
    a = ans.strip().lower()
    if re.match(r"^(yes|it was timely|timely|correct|it was|within)\b", a):
        return True
    if re.match(r"^(no|not|it was not|it was late|late|untimely)\b", a):
        return False
    return None


def exact_ok(q: dict, p: dict) -> bool | None:
    ref = q["answer"]
    if ref.lower().startswith(("yes", "no")):
        return yes_no(p["answer"]) == ref.lower().startswith("yes")
    rv = key_value(ref)
    return (rv in {key_value(s) for s in re.split(r"(?<=[.;])\s", p["answer"])} or rv == key_value(p["answer"])) \
        if rv else None


def judge(q: dict, p: dict) -> dict:
    from policypilot.agent import llm
    resp = llm.create(
        max_tokens=3000, system=JUDGE_SYSTEM,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
        messages=[{"role": "user", "content": f"Question: {q['question']}\n\nReference answer: {q['answer']}\n\n"
                                              f"Prediction: {p['answer']}"}])
    return json.loads(next(b["text"] for b in resp["content"] if b["type"] == "text"))


def f1(a: str, b: str) -> float:
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return 0.0 if not inter else 2 * inter / (len(ta) + len(tb))


def cite_metrics(con, q: dict, cites: list[dict]) -> dict:
    ref = q["citations"]
    ref_dv = {(c["doc_id"], c["version"]) for c in ref}
    ref_d = {c["doc_id"] for c in ref}
    got_dv = {(c["doc_id"], c["version"]) for c in cites}
    got_d = {c["doc_id"] for c in cites}
    valid = 0
    for c in cites:
        r = con.execute("SELECT 1 FROM spans s JOIN versions v USING(version_id) WHERE v.doc_id = ? AND v.version = ? "
                        "AND instr(s.raw_text, ?) > 0 LIMIT 1", (c["doc_id"], c["version"], c["quote"])).fetchone()
        valid += bool(r)
    overl = [max((f1(rc["quote"], c["quote"]) for c in cites if (c["doc_id"], c["version"]) == (rc["doc_id"], rc["version"])),
                 default=None) for rc in ref]
    overl = [x for x in overl if x is not None]
    return {"n_pred": len(cites), "n_ref": len(ref), "valid": valid,
            "doc_recall": len(ref_d & got_d) / len(ref_d) if ref_d else None,
            "dv_recall": len(ref_dv & got_dv) / len(ref_dv) if ref_dv else None,
            "precision": len(ref_dv & got_dv) / len(got_dv) if got_dv and ref_dv else None,
            "quote_f1": sum(overl) / len(overl) if overl else None}


def leakage(con, q: dict, cites: list[dict]) -> tuple[int, int]:
    if q["qtype"] not in RULE_TYPES:
        return 0, 0
    bad = 0
    for c in cites:
        r = con.execute("SELECT valid_from, valid_to, temporal_role FROM versions WHERE doc_id = ? AND version = ?",
                        (c["doc_id"], c["version"])).fetchone()
        if r and r[2] in ("rule", "overlay") and not ((r[0] or "9") <= q["as_of"] and (not r[1] or q["as_of"] < r[1])):
            bad += 1
    return bad, len(cites)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def pct(x):
    return "  –" if x is None else f"{100 * x:4.0f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred", default=str(ROOT / "submission" / "predictions.jsonl"))
    ap.add_argument("--stage", default="live")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--show", choices=["wrong", "all", "none"], default="wrong")
    a = ap.parse_args(argv)

    db = DB if a.stage == "live" else ROOT / "store" / "snapshots" / a.stage / "index.sqlite"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    qs = {json.loads(l)["id"]: json.loads(l) for l in open(ROOT / "eval" / "questions_public.jsonl", encoding="utf-8")}
    preds = {json.loads(l)["id"]: json.loads(l) for l in open(a.pred, encoding="utf-8")}
    trace_dir = Path(a.pred).parent / "traces" if (Path(a.pred).parent / "traces").exists() \
        else ROOT / "store" / "runs" / a.stage / "traces"

    rows = []
    for qid, q in qs.items():
        p = preds.get(qid)
        if p is None:
            rows.append({"id": qid, "qtype": q["qtype"], "score": 0.0, "grade": "missing", "reason": "no prediction"})
            continue
        should_refuse = q["qtype"] == "unanswerable"
        row = {"id": qid, "qtype": q["qtype"], "refused": p["refused"], "should_refuse": should_refuse}
        if should_refuse:
            row["grade"] = "correct" if p["refused"] else "incorrect"
            row["reason"] = "refused" if p["refused"] else "answered an unanswerable question"
            if p["refused"] and not a.no_judge:
                j = judge(q, p)          # a refusal must also not invent specifics
                if j["grade"] != "correct":
                    row["grade"], row["reason"] = "partial", "refused but " + j["reason"]
        elif p["refused"]:
            row["grade"], row["reason"] = "incorrect", "false refusal"
        elif q["qtype"] in EXACT_TYPES:
            ok = exact_ok(q, p)
            row["grade"] = "correct" if ok else "incorrect"
            row["reason"] = "key value matches" if ok else f"key value differs (ref {q['answer'][:60]!r})"
            if qid in KNOWN_KEY_ISSUES and not ok:
                row["grade"], row["reason"] = "key_issue", "reference contradicts itself; excluded"
        elif a.no_judge:
            row["grade"], row["reason"] = "unjudged", ""
        else:
            j = judge(q, p)
            row["grade"], row["reason"] = j["grade"], j["reason"]
        row["score"] = {"correct": 1.0, "partial": 0.5}.get(row["grade"], 0.0)
        row["cites"] = cite_metrics(con, q, p["citations"]) if not should_refuse else None
        tr_path = trace_dir / f"{qid}.json"
        if tr_path.exists() and not should_refuse:
            tr = json.loads(tr_path.read_text(encoding="utf-8"))
            own = [c for c in tr.get("citations_verified", []) if "expanded_from" not in c]
            row["cites_noexp"] = cite_metrics(con, q, own) if not p["refused"] else None
            row["cost"] = tr.get("cost_usd")
            row["turns"] = tr.get("turns")
            row["mode"] = tr.get("router", {}).get("mode")
        row["leak"] = leakage(con, q, p["citations"])
        row["reg_ok"] = (set(q["reg_refs"]) <= set(p.get("reg_refs") or [])) if q["reg_refs"] else None
        row["reg_exact"] = set(q["reg_refs"]) == set(p.get("reg_refs") or [])
        rows.append(row)

    # ----------------------------------------------------------------------------------- tables
    by = defaultdict(list)
    for r in rows:
        by[r["qtype"]].append(r)
    by["ALL"] = [r for r in rows]
    print(f"predictions: {a.pred}   index: {a.stage}\n")
    hdr = (f"{'qtype':16s} {'n':>3s} {'score':>5s} {'corr':>4s} {'part':>4s} {'wrong':>5s} │ {'docR':>4s} {'dvR':>4s} "
           f"{'prec':>4s} {'qF1':>4s} {'valid':>5s} │ {'dvR*':>4s} {'prec*':>5s} │ {'cost':>6s}")
    print(hdr)
    print("─" * len(hdr))
    for t in sorted(by, key=lambda t: (t == "ALL", t)):
        rs = [r for r in by[t] if r["grade"] != "key_issue"]
        cs = [r["cites"] for r in rs if r.get("cites")]
        ce = [r["cites_noexp"] for r in rs if r.get("cites_noexp")]
        nv = sum(c["n_pred"] for c in cs)
        print(f"{t:16s} {len(rs):3d} {pct(mean([r['score'] for r in rs]))}% "
              f"{sum(r['grade'] == 'correct' for r in rs):4d} {sum(r['grade'] == 'partial' for r in rs):4d} "
              f"{sum(r['grade'] in ('incorrect', 'missing') for r in rs):5d} │ "
              f"{pct(mean([c['doc_recall'] for c in cs]))} {pct(mean([c['dv_recall'] for c in cs]))} "
              f"{pct(mean([c['precision'] for c in cs]))} {pct(mean([c['quote_f1'] for c in cs]))} "
              f"{pct(sum(c['valid'] for c in cs) / nv if nv else None)}% │ "
              f"{pct(mean([c['dv_recall'] for c in ce]))} {pct(mean([c['precision'] for c in ce]))}  │ "
              f"${sum(r.get('cost') or 0 for r in rs):5.2f}")
    print("\ndocR / dvR = reference documents (/ document+version) found among the citations; prec = predicted "
          "citations that are in the reference;\nqF1 = quote token overlap; valid = quotes found verbatim in the "
          "cited version; * = without same-sentence expansion.")
    refuse = [r for r in rows if r.get("should_refuse")]
    answerable = [r for r in rows if r.get("should_refuse") is False]
    lk = [r["leak"] for r in rows if r.get("leak")]
    print(f"\nrefusals: {sum(r['refused'] for r in refuse)}/{len(refuse)} unanswerable refused; "
          f"{sum(r['refused'] for r in answerable)} false refusals of {len(answerable)} answerable")
    print(f"temporal leakage (rule-type questions): {sum(x[0] for x in lk)} of {sum(x[1] for x in lk)} citations "
          f"cite a rule version not in force on as_of")
    regs = [r["reg_ok"] for r in rows if r.get("reg_ok") is not None]
    print(f"reg_refs: {sum(regs)}/{len(regs)} questions with reference reg_refs have them all; "
          f"{sum(r.get('reg_exact', False) for r in rows)}/{len(rows)} questions match the reference exactly "
          f"(incl. both empty); {sum(1 for r in rows if not qs[r['id']]['reg_refs'] and preds.get(r['id'], {}).get('reg_refs'))} "
          f"give reg_refs where the reference has none")
    early = [r for r in rows if qs[r["id"]]["as_of"] != "2026-11-23" and r["grade"] != "key_issue"]
    print(f"questions dated other than the snapshot (2026-11-23): {pct(mean([r['score'] for r in early]))}% "
          f"of {len(early)}")
    if a.show != "none":
        print()
        for r in rows:
            if a.show == "all" or r["grade"] not in ("correct",):
                c = r.get("cites") or {}
                print(f"{r['grade']:9s} {r['id']} {r['qtype']:15s} {r.get('mode') or '':6s} "
                      f"dvR={pct(c.get('dv_recall'))} │ {r['reason'][:150]}")
    out = Path(a.pred).with_name("score.json")
    out.write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    print(f"\nper-question scores: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
