"""Can every eval reference quote be found in the ingested blocks of the cited version?

    python scripts/check_eval_quotes.py

Levels: block = inside one block (after whitespace/quote/dash folding);
        doc = across adjacent blocks of the version; fuzzy = >= 90% token overlap
        with some block (OCR); missing = not found.
"""
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
                      "—": "-", " ": " ", "·": " ", "•": " "})


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).translate(FOLD).replace("**", "").replace("`", "")
    t = re.sub(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?", " ", t)    # markdown table rules
    t = re.sub(r"(?m)^\s*(?:[-*]|\d{1,2}\.)\s+", " ", t)                   # markdown list markers
    t = re.sub(r"\s*\|\s*", " | ", t).strip(" |")
    return re.sub(r"\s+", " ", t).strip().lower()


def toks(t):
    return re.findall(r"[a-z0-9$%.]+", t)


def main():
    blocks = defaultdict(list)
    for line in open(ROOT / "store/blocks.jsonl", encoding="utf-8"):
        b = json.loads(line)
        if b["is_primary"]:
            blocks[b["version_id"]].append(norm(b["text"]))
    qs = [json.loads(l) for l in open(ROOT / "eval/questions_public.jsonl", encoding="utf-8")]
    res = defaultdict(list)
    for q in qs:
        for c in q["citations"]:
            vid = f"{c['doc_id']}@v{c['version']}"
            qt = norm(c["quote"])
            bl = blocks.get(vid)
            if bl is None:
                res["version_not_in_base_corpus"].append((q["id"], vid, c["quote"][:90]))
                continue
            if any(qt in b for b in bl):
                res["block"].append((q["id"], vid)); continue
            if qt in " ".join(bl):
                res["doc"].append((q["id"], vid, c["quote"][:90])); continue
            qtk = set(toks(qt))
            best = max((len(qtk & set(toks(b))) / max(1, len(qtk)) for b in bl), default=0)
            res["fuzzy" if best >= 0.9 else "missing"].append((q["id"], vid, round(best, 2), c["quote"][:110]))
    total = sum(len(v) for v in res.values())
    print(f"{total} citations")
    for k in ["block", "doc", "fuzzy", "missing", "version_not_in_base_corpus"]:
        print(f"  {k:28s} {len(res[k])}")
    for k in ["doc", "fuzzy", "missing", "version_not_in_base_corpus"]:
        for r in res[k]:
            print(f"   [{k}]", *r)
    return 0 if not res["missing"] else 1


if __name__ == "__main__":
    sys.exit(main())
