"""Retrieval-only evaluation on eval/questions_public.jsonl (no LLM).

    python scripts/eval_retrieval.py [--mode rule|record|known|auto] [--k 50] [--show-misses]

For every reference citation we look for a retrieved span from the *cited version*
that matches the quote (containment either way after normalisation, or >= 80% token
overlap). Reported per question type:

  cite@k   share of citations found in the top k
  q@k      share of questions with at least one citation found in the top k
  version  share of citations whose cited version passes the date filter at all
           (if not, no ranking can find it in that mode)
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from policypilot.index.build import DB  # noqa: E402
from policypilot.index.search import Searcher, temporal_sql  # noqa: E402
from policypilot.index.spans import norm  # noqa: E402

KS = (1, 5, 10, 20, 50)


def clean_quote(q: str) -> str:
    q = q.replace("**", "").replace("`", "")
    q = re.sub(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?", " ", q)
    q = re.sub(r"(?m)^\s*(?:[-*]|\d{1,2}\.)\s+", " ", q)
    q = re.sub(r"\s*\|\s*", " | ", q).strip(" |")
    return norm(q)


def words(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9$%]+", t))


def matches(quote_n: str, span_n: str) -> bool:
    span_n = re.sub(r"\s*\|\s*", " | ", span_n).strip(" |")
    if len(span_n) >= 15 and (span_n in quote_n or quote_n in span_n):
        return True
    a, b = words(quote_n), words(span_n)
    return bool(a) and len(a & b) / len(a) >= 0.8 and len(a & b) / max(1, len(b)) >= 0.5


def passes_filter(con, version_id: str, as_of: str, mode: str) -> bool:
    sql = f"SELECT 1 FROM versions v WHERE v.version_id = :vid {temporal_sql(mode)}"
    return con.execute(sql, {"vid": version_id, "as_of": as_of}).fetchone() is not None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="rule", choices=["rule", "record", "known"])
    ap.add_argument("--k", type=int, default=50)
    ap.add_argument("--show-misses", action="store_true")
    ap.add_argument("--with-answer", action="store_true",
                    help="query = question + reference answer: a ceiling for LLM-rewritten queries")
    ap.add_argument("--db", default=str(DB), help="index to search (e.g. store/snapshots/base/index.sqlite)")
    ap.add_argument("--universe", help="index whose versions decide which citations count (default: --db); "
                    "pass the latest index to compare states on the same citation set")
    a = ap.parse_args(argv)

    s = Searcher(a.db)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    uni = sqlite3.connect(f"file:{a.universe or a.db}?mode=ro", uri=True)
    have = {r[0] for r in uni.execute("SELECT version_id FROM versions")}
    in_db = {r[0] for r in con.execute("SELECT version_id FROM versions")}
    qs = [json.loads(l) for l in open(ROOT / "eval/questions_public.jsonl", encoding="utf-8")]

    by_type = defaultdict(lambda: {"cites": 0, "q": 0, "filter_ok": 0, **{f"c{k}": 0 for k in KS}, **{f"q{k}": 0 for k in KS}})
    misses = []
    for q in qs:
        cites = [c for c in q["citations"] if f"{c['doc_id']}@v{c['version']}" in have]
        if not cites:
            continue
        query = q["question"] + (" " + q["answer"] if a.with_answer else "")
        hits = s.search(query, as_of=q["as_of"], mode=a.mode, k=a.k)
        t = by_type[q["qtype"]]
        t["q"] += 1
        best_q = None
        for c in cites:
            vid = f"{c['doc_id']}@v{c['version']}"
            qn = clean_quote(c["quote"])
            t["cites"] += 1
            ok = vid in in_db and passes_filter(con, vid, q["as_of"], a.mode)
            t["filter_ok"] += ok
            rank = next((i + 1 for i, h in enumerate(hits) if h.version_id == vid and matches(qn, norm(h.raw_text))), None)
            for k in KS:
                t[f"c{k}"] += bool(rank and rank <= k)
            if rank and (best_q is None or rank < best_q):
                best_q = rank
            if not rank:
                why = "not in this state" if vid not in in_db else "filtered" if not ok else "not ranked"
                misses.append((q["id"], q["qtype"], vid, why, q["question"][:90], c["quote"][:90]))
        for k in KS:
            t[f"q{k}"] += bool(best_q and best_q <= k)

    tot = defaultdict(int)
    for t in by_type.values():
        for key, v in t.items():
            tot[key] += v
    print(f"db={Path(a.db).parent.name if a.db != str(DB) else 'store'}  mode={a.mode}{'  query=question+answer' if a.with_answer else ''}  questions={tot['q']}  citations={tot['cites']}")
    head = "qtype".ljust(16) + "  n_q  n_c  filt%  " + "  ".join(f"c@{k:<2}" for k in KS) + "   " + "  ".join(f"q@{k:<2}" for k in KS)
    print(head)
    for name, t in sorted(by_type.items()) + [("ALL", tot)]:
        c = t["cites"] or 1
        n = t["q"] or 1
        print(name.ljust(16) + f"  {t['q']:3d}  {t['cites']:3d}  {100 * t['filter_ok'] / c:4.0f}  "
              + "  ".join(f"{100 * t[f'c{k}'] / c:4.0f}" for k in KS) + "   "
              + "  ".join(f"{100 * t[f'q{k}'] / n:4.0f}" for k in KS))
    if a.show_misses:
        for m in misses:
            print("  MISS", *m, sep=" | ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
