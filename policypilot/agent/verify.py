"""Stage 4, the quote checker. Plain code, no LLM.

A citation from the model is a span_id plus an optional sub-quote. For each:
  - the span must exist in the index (an invented span_id is dropped);
  - doc_id and version come from the index, never from the model;
  - the quote must be an exact substring of the span's text (whitespace and quote marks folded
    for the comparison only); otherwise the whole span text is used;
  - duplicates are merged.
Then, optionally, the same sentence is cited in every other document version that states it word
for word and passes the same date filter (policies, procedures and job aids often repeat a rule
verbatim; citing every authoritative statement of it is what a careful analyst does).
"""
from __future__ import annotations

import re

from ..index.search import Searcher, temporal_sql

_FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                       " ": " "})


def _fold(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").translate(_FOLD)).strip()


def _locate(quote: str, text: str) -> str | None:
    """The exact substring of `text` that matches `quote` after folding, or None."""
    fq, ft = _fold(quote), _fold(text)
    if not fq or fq not in ft:
        return None
    if quote in text:
        return quote
    # map folded match back onto the raw text by scanning token boundaries
    words = fq.split(" ")
    pat = r"\s+".join(re.escape(w) for w in words)
    m = re.search(pat, text.translate(_FOLD))
    return text[m.start():m.end()] if m else None


def check(searcher: Searcher, citations: list[dict], *, as_of: str, mode: str, expand: bool = True,
          max_per_text: int = 2, max_total: int = 8) -> tuple[list[dict], list[dict]]:
    """Returns (verified citations, problems)."""
    con = searcher.con
    out, problems, seen = [], [], set()
    for c in citations:
        sid = (c.get("span_id") or "").strip()
        r = con.execute("SELECT s.span_id, s.raw_text, s.text_hash, s.kind, v.doc_id, v.version, v.version_id "
                        "FROM spans s JOIN versions v USING(version_id) WHERE s.span_id = ?", (sid,)).fetchone()
        if not r:
            problems.append({"span_id": sid, "problem": "unknown span_id: dropped"})
            continue
        quote = (c.get("quote") or "").strip()
        exact = _locate(quote, r["raw_text"]) if quote else None
        if quote and exact is None:
            problems.append({"span_id": sid, "problem": "quote not in span text: whole span used instead",
                             "given": quote[:200]})
        q = exact or r["raw_text"]
        key = (r["doc_id"], r["version"], q)
        if key in seen:
            continue
        seen.add(key)
        out.append({"doc_id": r["doc_id"], "version": r["version"], "quote": q, "span_id": sid})
        # only full statements are expanded: a table row such as "Owner | <name>" or a heading repeated in
        # another document is not the same fact there
        if expand and r["text_hash"] and r["kind"] in ("sentence", "list_item") and len(r["raw_text"].split()) >= 8:
            sql = (f"SELECT s.span_id, s.raw_text, v.doc_id, v.version FROM spans s JOIN versions v USING(version_id) "
                   f"WHERE s.text_hash = :h AND v.version_id <> :vid {temporal_sql(mode)} "
                   f"ORDER BY v.authority_tier, v.doc_id LIMIT {max_per_text}")
            for x in con.execute(sql, {"h": r["text_hash"], "vid": r["version_id"], "as_of": as_of}):
                xq = q if q in x["raw_text"] else x["raw_text"]
                k2 = (x["doc_id"], x["version"], xq)
                if k2 not in seen and x["doc_id"]:
                    seen.add(k2)
                    out.append({"doc_id": x["doc_id"], "version": x["version"], "quote": xq,
                                "span_id": x["span_id"], "expanded_from": sid})
    if len(out) > max_total:   # keep every citation the model chose, then the expansions by authority
        own = [c for c in out if "expanded_from" not in c]
        out = own + [c for c in out if "expanded_from" in c][:max(0, max_total - len(own))]
    return out, problems


_CITE = re.compile(r"(10(?:05|26)\.\d+)((?:\([A-Za-z0-9]+\))*)")


def check_reg_refs(refs: list[str], as_of: str) -> tuple[list[str], list[dict]]:
    """Normalise to the bare cite ("§ 1005.11(c)(1)" -> "1005.11(c)(1)") and keep only cites that exist in the
    regulation text in effect on as_of (a section number alone is accepted)."""
    from ..tools import regulation
    out, problems = [], []
    for raw in refs:
        m = _CITE.search(raw or "")
        if not m:
            problems.append({"reg_ref": raw, "problem": "not a Reg E/Z cite: dropped"})
            continue
        cite = m.group(1) + m.group(2)
        try:
            known = {p["cite"] for p in regulation.section(m.group(1), as_of)["paragraphs"]} | {m.group(1)}
        except KeyError:
            known = None                        # section not in the local text: keep as given
        if known is not None and cite not in known:
            problems.append({"reg_ref": raw, "problem": "no such paragraph: dropped"})
            continue
        if cite not in out:
            out.append(cite)
    return out, problems
