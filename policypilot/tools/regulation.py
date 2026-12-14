"""Regulation text by paragraph, with canonical cites such as 1005.11(c)(2)(i).

Source: data/real/regulations/ (eCFR point-in-time text of Reg E, 12 CFR 1005, and Reg Z 1026.2/.12/.13), one
markdown file per section version, named by its effective date. Used to fill reg_refs with the exact paragraph a
bank rule rests on. This text is not part of the bank's document corpus and is never cited as a source.

eCFR paragraph levels: (a) lowercase letter, (1) digit, (i) lowercase roman, (A) uppercase, (*1*) italic digit.
A line can open several levels at once: "(b) *Notice of error*—(1) *Timing; contents.* A financial institution...".
"""
from __future__ import annotations

import re
from functools import lru_cache

from ..paths import ROOT
from ..index.spans import tokens

REG_DIR = ROOT / "data" / "real" / "regulations"
_ROMAN = {r: i for i, r in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), 1)}
_MARK = re.compile(r"\((\*?[0-9]+\*?|[a-z]{1,5}|[A-Z])\)")
_HEAD = re.compile(r"\s*\*[^*]+\*\s*(?:—|-)?\s*")       # an italic paragraph heading between two markers


def _level(m: str, stack: list[tuple[int, str]]) -> int:
    if m.startswith("*"):
        return 5
    if m.isdigit():
        return 2
    if m.isupper():
        return 4
    if m in _ROMAN:
        # roman (level 3) when it continues a roman sequence, or starts one under a digit paragraph;
        # otherwise it is the next letter (level 1), e.g. 1005.2(i) after 1005.2(h)
        last3 = next((x for lv, x in reversed(stack) if lv == 3), None)
        under2 = any(lv == 2 for lv, _ in stack)
        last1 = next((x for lv, x in stack if lv == 1), None)
        next_letter = chr(ord(last1) + 1) if last1 and len(last1) == 1 else None
        deepest = stack[-1][0] if stack else 0
        if deepest >= 3 and last3 is not None and _ROMAN.get(last3, 0) + 1 == _ROMAN[m]:
            return 3
        if under2 and m == "i" and deepest == 2:
            return 3
        if m != next_letter and (under2 or deepest >= 2):
            return 3
        if m == next_letter:
            return 1
        return 3 if len(m) > 1 else 1
    return 1


def _parse(section: str, text: str) -> tuple[str, list[dict]]:
    body = text.split("---", 2)[-1] if text.startswith("---") else text
    title, paras, stack = section, [], []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            title = s[2:].strip()
            continue
        marks, pos = [], 0
        while True:
            m = _MARK.match(s, pos)
            if not m:
                break
            marks.append(m.group(1))
            pos = m.end()
            h = _HEAD.match(s, pos)
            if h and _MARK.match(s, h.end()):
                pos = h.end()
            elif _MARK.match(s, pos):
                continue
            else:
                break
        if not marks:
            if paras:                       # continuation text, tables, notes
                paras[-1]["text"] += " " + s
            continue
        for mk in marks:
            lv = _level(mk, stack)
            stack = [x for x in stack if x[0] < lv] + [(lv, mk)]
        label = section + "".join(f"({x.strip('*')})" for _, x in stack)
        paras.append({"cite": label, "text": s})
    return title, paras


@lru_cache(maxsize=None)
def _versions(section: str) -> list[tuple[str, str]]:
    for reg in ("reg-e", "reg-z", "reg-cc"):
        d = REG_DIR / reg / section
        if d.is_dir():
            return sorted((p.stem, str(p)) for p in d.glob("*.md"))
    return []


@lru_cache(maxsize=None)
def _load(path: str, section: str) -> tuple[str, tuple]:
    title, paras = _parse(section, open(path, encoding="utf-8").read())
    return title, tuple((p["cite"], p["text"]) for p in paras)


def sections() -> list[str]:
    out = []
    for reg in ("reg-e", "reg-z"):
        d = REG_DIR / reg
        if d.is_dir():
            out += sorted(p.name for p in d.iterdir() if p.is_dir() and re.match(r"^10\d\d\.\d+$", p.name))
    return out


def section(sec: str, as_of: str = "9999-12-31") -> dict:
    """The version of a section in effect on as_of: title, effective date, paragraphs with cites."""
    sec = re.sub(r"^(§|12 CFR|CFR)\s*", "", sec.strip()).split("(")[0].strip()
    vs = [v for v in _versions(sec) if v[0] <= as_of] or _versions(sec)[:1]
    if not vs:
        raise KeyError(f"no regulation text for {sec!r}; available: Reg E 1005.1-1005.36, Reg Z 1026.2/.12/.13")
    eff, path = vs[-1]
    title, paras = _load(path, sec)
    return {"section": sec, "title": title, "effective": eff, "paragraphs": [{"cite": c, "text": t} for c, t in paras]}


def lookup(query: str = "", sec: str = "", as_of: str = "9999-12-31", k: int = 8) -> dict:
    """Paragraphs best matching `query` (token overlap), in one section or all of Reg E and Reg Z 1026.12/.13."""
    secs = [sec] if sec else sections()
    q = set(tokens(query)) if query else set()
    found, titles = [], {}
    for s in secs:
        try:
            d = section(s, as_of)
        except KeyError:
            if sec:
                raise
            continue
        titles[d["section"]] = (d["title"], d["effective"])
        for p in d["paragraphs"]:
            if q:
                t = set(tokens(p["text"]))
                score = len(q & t) / (len(q) ** 0.5 * max(len(t), 1) ** 0.25)
            else:
                score = 0.0
            found.append((score, p["cite"], p["text"], d["section"]))
    if q:
        found = sorted([f for f in found if f[0] > 0], key=lambda x: -x[0])[:k]
    return {"as_of": as_of,
            "sections": {s: {"title": t, "effective": e} for s, (t, e) in titles.items()
                         if any(f[3] == s for f in found)},
            "paragraphs": [{"cite": c, "text": t} for _, c, t, _ in found]}
