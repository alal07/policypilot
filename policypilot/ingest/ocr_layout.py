"""Turn cached OCR boxes into Blocks, and restore the spaces RapidOCR drops.

Layout: boxes are grouped into visual rows by vertical overlap. A row with two or
more horizontally separated boxes is a table row (the report-control table on
page 1 is "label | value"). A row holding one box in a table's value column
continues that cell. Remaining rows become paragraphs, split where the vertical
gap is larger than normal line spacing, or where a list marker starts a line.
Tall short lines are headings.

Spaces: each OCR line is segmented with a unigram word model learned from the
357 documents that have a real text layer (Viterbi, as in word-ninja), plus
punctuation rules (space after , ; : and between words and numbers).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from .blocks import Block, Parsed, clean, row_block
from .ocr import ocr_pdf

_VOCAB: "WordModel | None" = None


class WordModel:
    def __init__(self, counts: Counter):
        self.counts = counts
        total = sum(counts.values()) or 1
        self.cost = {w: math.log(total / c) for w, c in counts.items()}
        self.maxlen = max((len(w) for w in counts), default=1)
        self.unknown_base = math.log(total) + 4.0

    @classmethod
    def from_texts(cls, texts) -> "WordModel":
        c: Counter = Counter()
        for t in texts:
            t = re.sub(r"\S+@\S+|https?://\S+|\b[\w.-]+\.(?:com|org|gov|net)\b\S*", " ", t)  # no domains
            c.update(w.lower() for w in re.findall(r"[A-Za-z]+(?:'[a-z]+)?", t))
        return cls(c)

    def word_cost(self, w: str) -> float:
        c = self.cost.get(w)
        if c is not None:
            return c
        return self.unknown_base + 3.0 * len(w)

    def split_alpha(self, s: str) -> list[str]:
        """Viterbi segmentation of a run of letters (original case kept)."""
        low = s.lower()
        n = len(low)
        best = [0.0] + [math.inf] * n
        back = [0] * (n + 1)
        for i in range(1, n + 1):
            for j in range(max(0, i - self.maxlen), i):
                c = best[j] + self.word_cost(low[j:i])
                # CamelCase boundary in the original is strong evidence for a break:
                # reward breaking there, penalise a word that spans one
                if j > 0 and s[j].isupper() and s[j - 1].islower():
                    c -= 2.0
                if any(s[k].isupper() and s[k - 1].islower() for k in range(j + 1, i)):
                    c += 8.0
                if c < best[i]:
                    best[i], back[i] = c, j
        out, i = [], n
        while i > 0:
            out.append(s[back[i]:i])
            i = back[i]
        return out[::-1]


def set_vocab(model: WordModel) -> None:
    global _VOCAB
    _VOCAB = model


TOKEN = re.compile(r"[A-Za-z]+|\d+(?:[.,]\d+)*|\s+|.", re.S)
ORD_SUFFIX = {"st", "nd", "rd", "th", "s"}


ID_FIX = re.compile(r"\b(CPS-SOP|DOP|POL|JA|WI|LTR|SCR|TRN)\s*-\s*([0-9oOlI]\s?[0-9oOlI]\s?[0-9oOlI]?)\b", re.I)


def fix_ids(text: str) -> str:
    """OCR misreads in document IDs: 'Dop-210' -> 'DOP-210', 'POL-oo 1' -> 'POL-001'."""
    def sub(m):
        digits = m.group(2).replace(" ", "").translate(str.maketrans("oOlI", "0011"))
        return f"{m.group(1).upper()}-{digits}"
    return ID_FIX.sub(sub, text)


def respace(text: str, model: WordModel | None = None) -> str:
    model = model or _VOCAB
    text = unicodedata.normalize("NFKC", text)        # full-width （ ） ， -> ASCII
    if model is None:
        return fix_ids(text)
    toks = TOKEN.findall(text)
    out: list[str] = []
    for t in toks:
        if t.isalpha() and len(t) > 1:
            words = model.split_alpha(t)
        else:
            words = [t]
        for w in words:
            if out and not out[-1].isspace() and not w.isspace():
                prev = out[-1]
                need = False
                if prev[-1].isalpha() and w[0].isalpha():
                    need = True                                  # word | word
                elif prev[-1] in ",;:" and (w[0].isalpha() or w[0] in "$("):
                    need = not (prev == ":" and len(out) > 1 and out[-2].isdigit())
                elif prev[-1].isdigit() and w[0].isalpha():
                    need = w.lower() not in ORD_SUFFIX and not (len(w) == 1 and w.isupper())
                elif prev[-1].isalpha() and w[0].isdigit():
                    need = len(prev) >= 2 and prev.lower() in model.cost and not prev.isupper()
                elif prev[-1] in ".)" and w[0].isupper() and len(out) > 1 and out[-2][-1:].islower():
                    need = True                                  # sentence end
                elif prev == "." and w[0].isupper() and len(out) > 1 and out[-2][:1].isdigit() and len(out[-2]) >= 2:
                    need = True                                  # "2018-09-30.Compliance"
                elif prev == "." and w[0].islower() and len(out) > 1 and out[-2].isalpha() and len(out[-2]) >= 3:
                    need = True                                  # comma misread as period mid-sentence
                elif prev[-1] == ")" and w[0].isalpha():
                    need = True
                elif w[0] in "(&$" and prev[-1].isalnum():
                    need = True
                elif prev[-1] == "&" and w[0].isalnum():
                    need = True
                if need:
                    out.append(" ")
            out.append(w)
    return fix_ids(clean("".join(out)))


LIST_START = re.compile(r"^(\d{1,2}\.|[•●▪\-–]|[a-z]\))\s*(?=\S)")


def _rows(lines: list[dict]) -> list[list[dict]]:
    rows: list[list[dict]] = []
    for ln in sorted(lines, key=lambda l: (l["y0"], l["x0"])):
        cy = (ln["y0"] + ln["y1"]) / 2
        h = ln["y1"] - ln["y0"]
        if rows:
            r = rows[-1]
            ry0 = min(l["y0"] for l in r); ry1 = max(l["y1"] for l in r)
            if ry0 <= cy <= ry1 or abs(cy - (ry0 + ry1) / 2) < 0.45 * h:
                r.append(ln)
                continue
        rows.append([ln])
    for r in rows:
        r.sort(key=lambda l: l["x0"])
    return rows


def parse_scanned_pdf(path: Path) -> Parsed:
    res = ocr_pdf(path)
    blocks: list[Block] = []
    hdr, ftr = [], []
    tno = 0
    confs: list[float] = []
    heights = sorted(l["y1"] - l["y0"] for p in res["pages"] for l in p["lines"])
    med_h = heights[len(heights) // 2] if heights else 12
    for page in res["pages"]:
        loc = f"p{page['page']}"
        H = page["height"] or 1210
        rows = _rows(page["lines"])
        cols: list[float] | None = None      # x positions of the current table's columns
        prev_bottom = None
        spacing = None
        for r in rows:
            texts = [respace(l["text"]) for l in r]
            joined = " ".join(texts)
            y0 = min(l["y0"] for l in r); y1 = max(l["y1"] for l in r)
            conf = sum(l["conf"] for l in r) / len(r)
            confs.append(conf)
            if y0 < 0.07 * H and re.search(r"Internal\s*Use\s*Only|Harborline", joined, re.I):
                hdr.append(joined) if joined not in hdr else None
                continue
            if y1 > 0.9 * H and re.search(r"Uncontrolled|printed|Owner", joined, re.I):
                ftr.append(joined) if joined not in ftr else None
                continue
            gap = (y0 - prev_bottom) if prev_bottom is not None else 999
            prev_bottom = y1
            # --- table detection: >= 2 boxes separated by a wide gap
            wide = len(r) >= 2 and any(r[i + 1]["x0"] - r[i]["x1"] > 40 for i in range(len(r) - 1))
            if wide:
                if cols is None or abs(cols[0] - r[0]["x0"]) > 25:
                    tno += 1
                    cols = [l["x0"] for l in r]
                cells = _cells(r, cols, texts)
                b = row_block(cells, header=None, table=tno, loc=loc)
                b.ocr, b.conf = True, round(conf, 3)
                blocks.append(b)
                continue
            if cols is not None and len(r) == 1 and len(cols) > 1 and any(abs(r[0]["x0"] - c) < 25 for c in cols[1:]):
                last = blocks[-1]
                if last.kind == "table_row" and last.cells:
                    k = min(range(1, len(cols)), key=lambda i: abs(cols[i] - r[0]["x0"]))
                    k = min(k, len(last.cells) - 1)
                    last.cells[k] = clean(f"{last.cells[k]} {texts[0]}")
                    last.text = " | ".join(last.cells)
                    continue
            cols = None
            h = y1 - y0
            width = max(l["x1"] for l in r) - min(l["x0"] for l in r)
            if h > 1.25 * med_h and len(joined) < 100 and width < 0.6 * (page["width"] or 935) \
                    and not re.search(r"[.,;]$", joined):
                b = Block("heading", joined, level=1 if h > 1.6 * med_h else 2, loc=loc, ocr=True, conf=round(conf, 3))
                blocks.append(b)
                continue
            if spacing is None and gap < 3 * med_h:
                spacing = gap
            m = LIST_START.match(joined)
            last = blocks[-1] if blocks else None
            same_para = (last is not None and last.kind in ("para", "list_item") and last.loc == loc
                         and gap < max(0.9 * med_h, (spacing or med_h) * 1.4) and not m)
            if same_para:
                if last.text.endswith("-") and not last.text.endswith(" -"):
                    last.text = last.text + joined           # keep hyphenated compounds joined
                else:
                    last.text = f"{last.text} {joined}"
            elif m:
                blocks.append(Block("list_item", clean(joined[m.end():]), loc=loc, marker=m.group(1),
                                    ocr=True, conf=round(conf, 3)))
            else:
                blocks.append(Block("para", joined, loc=loc, ocr=True, conf=round(conf, 3)))
    for b in blocks:
        b.ocr = True
    mean_conf = round(sum(confs) / len(confs), 3) if confs else None
    warnings = ["ocr: image-only PDF; text is machine-read and may contain errors"]
    if _VOCAB is None:
        warnings.append("ocr: no word model loaded; spaces between words are missing")
    return Parsed("pdf", blocks, f"ocr:{res['engine']}", hdr, ftr,
                  native={"ocr": {"engine": res["engine"], "mean_conf": mean_conf, "pages": len(res["pages"])}},
                  warnings=warnings, pages=len(res["pages"]))


def _cells(r: list[dict], cols: list[float], texts: list[str]) -> list[str]:
    cells = [""] * len(cols)
    for l, t in zip(r, texts):
        k = min(range(len(cols)), key=lambda i: abs(cols[i] - l["x0"]))
        cells[k] = clean(f"{cells[k]} {t}")
    return cells
