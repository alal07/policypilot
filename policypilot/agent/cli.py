"""Command line.

    python -m policypilot.agent ask "question" --as-of 2026-11-23
    python -m policypilot.agent run                      # all public questions -> submission/predictions.jsonl
    python -m policypilot.agent run --ids Q001 Q049      # a few questions
    python -m policypilot.agent run --stage base         # against a snapshot index (base, release-01_..., ...)
    python -m policypilot.agent run --questions hidden.jsonl --out hidden_predictions.jsonl

Traces (router decision, every tool call, citation problems, tokens, cost) go to
store/runs/<stage>/traces/<id>.json. Responses are cached in store/llm_cache, so a re-run of
unchanged questions costs nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..paths import ROOT, STORE
from . import llm
from .loop import answer

sys.stdout.reconfigure(encoding="utf-8")


def _db(stage: str | None):
    if not stage or stage == "live":
        return None
    p = STORE / "snapshots" / stage / "index.sqlite"
    if not p.exists():
        matches = sorted((STORE / "snapshots").glob(f"{stage}*/index.sqlite"))
        if not matches:
            raise SystemExit(f"no index for stage {stage!r}")
        p = matches[0]
    return p


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m policypilot.agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("ask")
    a1.add_argument("question")
    a1.add_argument("--as-of", default="2026-11-23")
    a1.add_argument("--stage")
    a1.add_argument("--trace", action="store_true")
    a2 = sub.add_parser("run")
    a2.add_argument("--ids", nargs="*")
    a2.add_argument("--stage", default="live", help="live (latest store) or a snapshot name")
    a2.add_argument("--workers", type=int, default=4)
    a2.add_argument("--out", help="predictions file (default: submission/predictions.jsonl for the live stage)")
    a2.add_argument("--questions", help="JSONL with id, question, as_of per line (default: eval/questions_public.jsonl)")
    a = ap.parse_args(argv)

    if a.cmd == "ask":
        p = answer(a.question, a.as_of, db=_db(a.stage))
        tr = p.pop("trace")
        print(json.dumps(p, ensure_ascii=False, indent=1))
        if a.trace:
            print(json.dumps(tr, ensure_ascii=False, indent=1))
        print(f"\n[{tr['turns']} turns, {len(tr['tool_calls'])} tool calls, ${tr['cost_usd']}, {tr['seconds']}s]")
        return

    qfile = Path(a.questions) if a.questions else ROOT / "eval" / "questions_public.jsonl"
    qs = [json.loads(l) for l in open(qfile, encoding="utf-8") if l.strip()]
    for n, q in enumerate(qs, 1):          # a question set without ids or dates still runs
        q.setdefault("id", f"H{n:03d}")
        q["as_of"] = q.get("as_of") or "2026-11-23"
    if a.ids:
        qs = [q for q in qs if q["id"] in set(a.ids)]
    stage = a.stage or "live"
    run_dir = STORE / "runs" / stage
    (run_dir / "traces").mkdir(parents=True, exist_ok=True)
    out = a.out or (ROOT / "submission" / "predictions.jsonl" if stage == "live" and not a.ids and not a.questions
                    else run_dir / "predictions.jsonl")
    db = _db(stage)
    preds: dict[str, dict] = {}

    def one(q):
        return q["id"], answer(q["question"], q["as_of"], db=db, qid=q["id"])

    def keep(qid, p, i, n):
        tr = p.pop("trace")
        (run_dir / "traces" / f"{qid}.json").write_text(json.dumps(tr, ensure_ascii=False, indent=1),
                                                         encoding="utf-8")
        preds[qid] = p
        print(f"[{i}/{n}] {qid} {tr['status']} refused={p['refused']} cites={len(p['citations'])} "
              f"turns={tr['turns']} ${tr['cost_usd']}  {p['answer'][:90]}", flush=True)

    todo = qs
    for attempt in range(1, 4):          # failed questions (e.g. a network outage) are retried after a pause;
        failed = []                      # every finished API call is cached, so a retry resumes where it stopped
        with ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(one, q): q for q in todo}
            for i, f in enumerate(as_completed(futs), 1):
                try:
                    keep(*f.result(), i, len(todo))
                except Exception as e:
                    failed.append(futs[f])
                    print(f"  error on {futs[f]['id']}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        if not failed:
            break
        todo = failed
        if attempt < 3:
            print(f"retrying {len(failed)} failed question(s) in {60 * attempt} s", flush=True)
            time.sleep(60 * attempt)
    missing = [q["id"] for q in qs if q["id"] not in preds]
    if missing:
        print(f"FAILED after retries: {' '.join(missing)}")
    order = [q["id"] for q in qs if q["id"] in preds]
    with open(out, "w", encoding="utf-8") as fh:
        for qid in order:
            fh.write(json.dumps(preds[qid], ensure_ascii=False) + "\n")
    print(f"\nwrote {len(order)} predictions to {out}")
    print(f"API: {llm.USAGE['requests']} requests ({llm.USAGE['cached']} from cache), "
          f"cost this run ≈ ${llm.cost_usd()}")


if __name__ == "__main__":
    main()
