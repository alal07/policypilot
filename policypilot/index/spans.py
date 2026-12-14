"""Blocks -> sections (context) and spans (the unit of retrieval and citation).

span     one sentence of a paragraph, or one whole list item / table row / heading /
         e-mail header / slide title. `raw_text` keeps the exact characters, because
         citations are verified against it word for word.
section  consecutive blocks of one file under the same heading path. It is the
         "big" context handed to the LLM around a matched span (small-to-big).
"""
from __future__ import annotations

import re
import unicodedata

ABBREV = {
    "n.a", "u.s", "e.g", "i.e", "etc", "vs", "no", "inc", "co", "corp", "mr", "ms", "mrs", "dr",
    "st", "jr", "sr", "reg", "sec", "approx", "dept", "jan", "feb", "mar", "apr", "jun", "jul",
    "aug", "sep", "sept", "oct", "nov", "dec", "fig", "p", "pp", "cf", "al", "a.m", "p.m", "v",
}
# a sentence ends at . ! ? (optionally followed by a closing quote/bracket) + space + a likely sentence start
SENT_END = re.compile(r"""(?<=[.!?])["”’)\]]?\s+(?=[A-Z0-9“"'(\[$§•])""")


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return (start, end) offsets of sentences in `text`."""
    spans, start = [], 0
    for m in SENT_END.finditer(text):
        cut = m.start()
        # the word before the period: skip abbreviations ("N.A.", "e.g.") and initials ("J.")
        before = text[start:cut].rstrip("\"”’)]")
        w = re.search(r"([A-Za-z][A-Za-z.]*)\.$", before)
        if w and (w.group(1).lower() in ABBREV or len(w.group(1)) == 1):
            continue
        # numbered references like "Section 4." or "1005.11." are sentence ends; "v1." too
        end = m.start() + len(m.group(0).rstrip())
        seg = text[start:end].strip()
        if len(seg) >= 3:
            spans.append((start, start + len(text[start:end].rstrip())))
            start = m.end()
    if text[start:].strip():
        spans.append((start, len(text.rstrip())))
    # leading whitespace trim
    out = []
    for s, e in spans:
        while s < e and text[s].isspace():
            s += 1
        out.append((s, e))
    return out


FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
                      "—": "-", "−": "-", " ": " ", "·": " ", "•": " "})


def norm(text: str) -> str:
    """Lower-cased, quote/dash-folded, whitespace-collapsed form for matching and hashing."""
    t = unicodedata.normalize("NFKC", text).translate(FOLD)
    return re.sub(r"\s+", " ", t).strip().lower()


# tokens: compound identifiers stay whole AND are also indexed by their parts
TOKEN = re.compile(r"\$?\d[\d,]*(?:\.\d+)*(?:\([a-z0-9]+\))*%?|[a-z][a-z0-9]*(?:[-'/.][a-z0-9]+)*(?:\([a-z0-9]+\))*")
STOP = set("""a an and are as at be been but by for from has have how if in into is it its of on or
that the their then there these this to was were what when where which who whom why will with would
does did do doesn't can could should shall may might must our we you your they them i me my he she
his her about after before than any all also only not no yes so such per under over between""".split())


def tokens(text: str, *, parts: bool = True) -> list[str]:
    out = []
    for m in TOKEN.finditer(norm(text)):
        t = m.group(0).rstrip(".,")
        if not t:
            continue
        out.append(t)
        if parts and re.search(r"[-/.()'$,%]", t):
            out.extend(p for p in re.split(r"[-/.()'$,%]+", t) if p and p != t)
    return out


def build(blocks: list[dict]) -> tuple[list[dict], list[dict]]:
    """blocks of ONE file (in order) -> (sections, spans)."""
    sections: list[dict] = []
    spans: list[dict] = []
    cur = None
    for b in blocks:
        path = b.get("path") or []
        key = tuple(path + [b["text"]]) if b["kind"] in ("heading", "slide_title") else tuple(path)
        if b["kind"] in ("heading", "slide_title") or cur is None or cur["key"] != key:
            cur = {"key": tuple(path + [b["text"]]) if b["kind"] in ("heading", "slide_title") else key,
                   "section_ord": len(sections), "heading_path": path + ([b["text"]] if b["kind"] in ("heading", "slide_title") else []),
                   "first_block": b["block_id"], "texts": [], "loc": b.get("loc", "")}
            sections.append(cur)
        cur["texts"].append(b["text"])
        sec_ord = cur["section_ord"]
        if b["kind"] == "meta":
            continue
        if b["kind"] == "para":
            offs = split_sentences(b["text"])
            kind = "sentence"
        else:
            offs = [(0, len(b["text"]))]
            kind = b["kind"]
        for i, (s, e) in enumerate(offs):
            raw = b["text"][s:e]
            if not raw.strip():
                continue
            spans.append({
                "block_id": b["block_id"], "section_ord": sec_ord, "kind": kind, "raw_text": raw,
                "char_start": s, "char_end": e, "sent_no": i, "loc": b.get("loc", ""),
                "ocr": bool(b.get("ocr")), "cells": b.get("cells"), "header": b.get("header"),
            })
    for s in sections:
        s["text"] = "\n".join(s.pop("texts"))
        s.pop("key")
    return sections, spans
