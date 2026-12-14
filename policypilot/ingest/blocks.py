"""Format-neutral parse result.

Every adapter turns a file into an ordered list of `Block`s plus the
format-native metadata it found. A block is the smallest unit that keeps
its own text form: a heading, a paragraph, a list item, one table row,
one slide's speaker notes paragraph, one e-mail header line.
Sentence splitting (spans) happens later, at index time.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field

KINDS = {
    "heading",        # section heading; `level` 1..6
    "para",           # paragraph of running text
    "list_item",      # bullet / numbered item, marker stripped into `marker`
    "table_header",   # first row of a table
    "table_row",      # one table row; `cells` holds the cells, `text` joins them with " | "
    "slide_title",    # pptx title placeholder
    "notes",          # pptx speaker notes paragraph
    "email_header",   # From / To / Cc / Date / Subject line
    "meta",           # page chrome kept for search but not for citation (wiki crumbs, .meta line)
}


@dataclass
class Block:
    kind: str
    text: str
    level: int = 0
    loc: str = ""                      # "p3", "slide 2", "sheet About r4", "body"
    cells: list[str] | None = None
    header: list[str] | None = None    # the table's header cells, for rows
    table: int | None = None           # table ordinal within the file
    marker: str | None = None          # list marker that was stripped ("1.", "•")
    ocr: bool = False
    conf: float | None = None          # mean OCR confidence
    path: list[str] = field(default_factory=list)  # heading path, filled by `assign_paths`

    def to_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if v not in (None, False, [], "")}
        d["kind"], d["text"] = self.kind, self.text
        return d


@dataclass
class Parsed:
    fmt: str
    blocks: list[Block]
    method: str
    page_headers: list[str] = field(default_factory=list)
    page_footers: list[str] = field(default_factory=list)
    native: dict = field(default_factory=dict)
    links: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pages: int | None = None


_WS = re.compile(r"[ \t\r\f\v   ]+")


def clean(text: str | None) -> str:
    """Collapse runs of horizontal whitespace and trim. Characters are otherwise kept
    exactly (curly quotes, dashes, $, §) because citations are verified verbatim."""
    if text is None:
        return ""
    text = unicodedata.normalize("NFC", str(text))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _WS.sub(" ", text).strip()


def one_line(text: str | None) -> str:
    return clean((text or "").replace("\n", " "))


def row_block(cells: list[str], *, header: list[str] | None, table: int, loc: str,
              is_header: bool = False) -> Block:
    cells = [one_line(c) for c in cells]
    while len(cells) > 1 and not cells[-1]:      # grid columns with nothing in them
        cells.pop()
    return Block(kind="table_header" if is_header else "table_row",
                 text=" | ".join(cells), cells=cells, header=header, table=table, loc=loc)


def assign_paths(blocks: list[Block]) -> None:
    """Fill each block's heading path from the headings that precede it."""
    stack: list[tuple[int, str]] = []
    for b in blocks:
        if b.kind == "heading":
            lvl = b.level or 1
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            b.path = [t for _, t in stack]
            stack.append((lvl, b.text))
        elif b.kind == "slide_title":
            stack = [(1, b.text)]
            b.path = []
        else:
            b.path = [t for _, t in stack]
