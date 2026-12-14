"""One adapter per file format. Each returns a `Parsed` (blocks + native metadata).

docx  python-docx, body order (paragraphs and tables interleaved), page header/footer
pdf   pdfplumber: fonts give headings, ruled tables give rows, line gaps give paragraphs;
      image-only PDFs go to OCR (ocr.py + ocr_layout.py)
html  BeautifulSoup: OpsWiki crumbs/.meta/.content, <br>-separated lines kept apart
eml   stdlib email: headers + text body split into paragraphs
xlsx  openpyxl: one row block per sheet row; the "About" sheet is native metadata
pptx  python-pptx: slide title, text frames, tables, speaker notes
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import re
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from .blocks import Block, Parsed, clean, one_line, row_block

BULLET = re.compile(r"^(?P<m>[•●▪◦○■□\-–•\uf0a7\uf0b7\uf076\uf0d8\uf0fc]|\(?\d{1,2}[.)]|\(?[a-z][.)]|[ivx]{1,4}[.)])\s+(?=\S)")
HEADER_RX = re.compile(r"Internal Use Only", re.I)
FOOTER_RX = re.compile(r"Uncontrolled when printed|^Page \d+( of \d+)?$", re.I)


def parse(path: Path) -> Parsed:
    ext = path.suffix.lower()
    fn = {".docx": parse_docx, ".pdf": parse_pdf, ".html": parse_html, ".htm": parse_html,
          ".eml": parse_eml, ".xlsx": parse_xlsx, ".pptx": parse_pptx}.get(ext)
    if fn is None:
        raise ValueError(f"unsupported format: {path}")
    return fn(path)


# ----------------------------------------------------------------- docx
def parse_docx(path: Path) -> Parsed:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    blocks: list[Block] = []
    tno = 0
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            text = clean(p.text)
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            m = re.match(r"Heading (\d)", style)
            if m or style == "Title":
                blocks.append(Block("heading", one_line(text), level=int(m.group(1)) if m else 1, loc="body"))
            elif "List" in style or el.find(".//{*}numPr") is not None:
                blocks.append(Block("list_item", one_line(text), loc="body",
                                    marker="1." if "Number" in style else "•"))
            else:
                for line in text.split("\n"):          # soft line breaks separate key: value lines
                    if line.strip():
                        blocks.append(Block("para", clean(line), loc="body"))
        elif tag == "tbl":
            tno += 1
            tbl = Table(el, d)
            header = None
            for i, row in enumerate(tbl.rows):
                cells, seen = [], set()
                for c in row.cells:                    # merged cells repeat: keep each once
                    if id(c._tc) in seen:
                        continue
                    seen.add(id(c._tc))
                    cells.append(c.text)
                if not any(one_line(c) for c in cells):
                    continue
                b = row_block(cells, header=header, table=tno, loc="body",
                              is_header=(i == 0 and len(tbl.rows) > 1))
                if b.kind == "table_header":
                    header = b.cells
                blocks.append(b)
    hdr, ftr = [], []
    for s in d.sections:
        for part, out in ((s.header, hdr), (s.footer, ftr)):
            for p in part.paragraphs:
                t = one_line(p.text)
                if t and t not in out:
                    out.append(t)
    cp = d.core_properties
    native = {"core": {k: (v.isoformat() if isinstance(v, dt.datetime) else v)
                       for k, v in {"title": cp.title, "author": cp.author, "created": cp.created,
                                    "modified": cp.modified, "last_modified_by": cp.last_modified_by,
                                    "revision": cp.revision, "comments": cp.comments,
                                    "subject": cp.subject, "keywords": cp.keywords}.items() if v}}
    return Parsed("docx", blocks, "python-docx", hdr, ftr, native)


# ----------------------------------------------------------------- pdf
def _is_bold(chars) -> bool:
    letters = [c for c in chars if c["text"].strip()]
    return bool(letters) and sum("Bold" in c["fontname"] for c in letters) > len(letters) / 2


def parse_pdf(path: Path) -> Parsed:
    import pdfplumber
    import pypdf

    from .ocr import needs_ocr

    reader = pypdf.PdfReader(str(path))
    meta = {k.lstrip("/"): str(v) for k, v in (reader.metadata or {}).items()}
    if needs_ocr(reader):
        from .ocr_layout import parse_scanned_pdf
        p = parse_scanned_pdf(path)
        p.native["pdf"] = meta
        return p

    blocks: list[Block] = []
    hdr, ftr, warnings = [], [], []
    tno = 0
    with pdfplumber.open(str(path)) as pdf:
        npages = len(pdf.pages)
        for pno, page in enumerate(pdf.pages, start=1):
            loc = f"p{pno}"
            tables = page.find_tables()
            items = []  # (top, kind, payload)
            for t in tables:
                items.append((t.bbox[1], "table", t))
            tboxes = [t.bbox for t in tables]
            for ln in page.extract_text_lines(return_chars=True):
                mid = (ln["top"] + ln["bottom"]) / 2
                if any(x0 - 1 <= ln["x0"] <= x1 + 1 and top - 1 <= mid <= bot + 1
                       for x0, top, x1, bot in tboxes):
                    continue
                text = clean(ln["text"])
                if not text:
                    continue
                if ln["top"] < 60 and (HEADER_RX.search(text) or text in hdr):
                    if text not in hdr:
                        hdr.append(text)
                    continue
                if ln["top"] < 80 and FOOTER_RX.search(text) or ln["bottom"] > page.height - 50 and FOOTER_RX.search(text):
                    if text not in ftr:
                        ftr.append(text)
                    continue
                size = max((c["size"] for c in ln["chars"]), default=0)
                items.append((ln["top"], "line", {"text": text, "x0": ln["x0"], "top": ln["top"],
                                                  "bottom": ln["bottom"], "size": size,
                                                  "bold": _is_bold(ln["chars"])}))
            items.sort(key=lambda it: it[0])
            prev = None  # previous text line on this page (for gap measurement)
            for _, kind, it in items:
                if kind == "table":
                    tno += 1
                    rows = it.extract()
                    first_bold = False
                    try:   # header row = every non-empty cell of the first row is bold
                        pchars = page.chars

                        def cell_chars(bb):
                            x0, top, x1, bot = bb
                            return [ch for ch in pchars if x0 <= (ch["x0"] + ch["x1"]) / 2 <= x1
                                    and top <= (ch["top"] + ch["bottom"]) / 2 <= bot]
                        cb = [cell_chars(c) for c in it.rows[0].cells if c]
                        cb = [ch for ch in cb if any(x["text"].strip() for x in ch)]
                        first_bold = bool(cb) and all(_is_bold(ch) for ch in cb)
                        # key/value tables bold their whole label column: then row 0 is data
                        if first_bold and len(it.rows) > 1 and len(it.rows[0].cells) == 2 and all(it.rows[1].cells):
                            if _is_bold(cell_chars(it.rows[1].cells[0])) and not _is_bold(cell_chars(it.rows[1].cells[1])):
                                first_bold = False
                    except Exception:
                        pass
                    header = None
                    for i, row in enumerate(rows):
                        cells = [c or "" for c in row]
                        if not any(one_line(c) for c in cells):
                            continue
                        b = row_block(cells, header=header, table=tno, loc=loc,
                                      is_header=(i == 0 and first_bold and len(rows) > 1))
                        if b.kind == "table_header":
                            header = b.cells
                        blocks.append(b)
                    prev = None
                    continue
                ln = it
                heading = ln["bold"] and ln["size"] >= 11.5 and len(ln["text"]) < 160
                if heading:
                    lvl = 1 if ln["size"] >= 13.5 else 2 if ln["size"] >= 12.5 else 3
                    if re.match(r"^\d+\.\d+", ln["text"]):
                        lvl = max(lvl, 3)
                    last = blocks[-1] if blocks else None
                    if (last is not None and last.kind == "heading" and prev is not None and prev["bold"]
                            and abs(prev["size"] - ln["size"]) < 0.3 and ln["top"] - prev["bottom"] < 8):
                        last.text = f"{last.text} {ln['text']}"        # wrapped heading
                    else:
                        blocks.append(Block("heading", ln["text"], level=lvl, loc=loc))
                    prev = ln
                    continue
                m = BULLET.match(ln["text"])
                gap = (ln["top"] - prev["bottom"]) if prev is not None else 99
                cont = prev is not None and gap < 0.75 * ln["size"]   # bold body text (key rules) continues too
                last = blocks[-1] if blocks else None
                if m:
                    blocks.append(Block("list_item", ln["text"][m.end():], loc=loc, marker=m.group("m")))
                elif cont and last is not None and last.kind in ("para", "list_item") and last.loc == loc:
                    last.text = f"{last.text} {ln['text']}"
                else:
                    blocks.append(Block("para", ln["text"], loc=loc))
                prev = ln
    _merge_across_pages(blocks)
    _merge_split_rows(blocks)
    return Parsed("pdf", blocks, "pdfplumber", hdr, ftr, {"pdf": meta}, warnings=warnings, pages=npages)


def _merge_split_rows(blocks: list[Block]) -> None:
    """A table row cut by a page break continues on the next page as a row whose
    first cell is empty: append its cells to the row it continues."""
    i = 1
    while i < len(blocks):
        a, b = blocks[i - 1], blocks[i]
        if (a.kind == "table_row" and b.kind == "table_row" and a.loc != b.loc and a.cells and b.cells
                and not b.cells[0] and len(b.cells) <= len(a.cells)):
            for k, c in enumerate(b.cells):
                if c:
                    a.cells[k] = f"{a.cells[k]} {c}".strip()
            a.text = " | ".join(a.cells)
            del blocks[i]
            continue
        i += 1


def _merge_across_pages(blocks: list[Block]) -> None:
    """A paragraph cut by a page break continues as the first paragraph of the next page."""
    i = 1
    while i < len(blocks):
        a, b = blocks[i - 1], blocks[i]
        if (a.kind in ("para", "list_item") and b.kind == "para" and a.loc != b.loc
                and not re.search(r"[.:;?!)\]”\"]$", a.text) and b.text[:1].islower()):
            a.text = f"{a.text} {b.text}"
            del blocks[i]
            continue
        i += 1


# ----------------------------------------------------------------- html
def parse_html(path: Path) -> Parsed:
    from bs4 import BeautifulSoup, NavigableString, Tag

    soup = BeautifulSoup(path.read_bytes(), "lxml")
    for t in soup(["style", "script"]):
        t.decompose()
    native: dict = {}
    if soup.title:
        native["html_title"] = one_line(soup.title.get_text())
    blocks: list[Block] = []
    crumbs = soup.select_one(".crumbs")
    meta = soup.select_one(".meta")
    if crumbs:
        native["crumbs"] = one_line(crumbs.get_text())
        blocks.append(Block("meta", native["crumbs"], loc="crumbs"))
    if meta:
        native["wiki_meta"] = one_line(meta.get_text())
        blocks.append(Block("meta", native["wiki_meta"], loc="meta"))
    tno = 0

    def lines_of(el: Tag) -> list[str]:
        """Text of an element, split at <br>, excluding nested lists."""
        parts, cur = [], []
        for node in el.descendants:
            if isinstance(node, Tag):
                if node.name == "br":
                    parts.append("".join(cur)); cur = []
            elif isinstance(node, NavigableString):
                if any(p.name in ("ul", "ol") for p in node.parents if p is not el and el in p.parents) :
                    continue
                cur.append(str(node))
        parts.append("".join(cur))
        return [one_line(p) for p in parts if one_line(p)]

    def walk(el: Tag) -> None:
        nonlocal tno
        for ch in el.children:
            if not isinstance(ch, Tag) or ch in (crumbs, meta):
                continue
            name = ch.name
            if name and re.fullmatch(r"h[1-6]", name):
                t = one_line(ch.get_text(" "))
                if t:
                    blocks.append(Block("heading", t, level=int(name[1]), loc="body"))
            elif name in ("p", "pre", "dt", "dd", "figcaption", "caption"):
                for line in lines_of(ch):
                    blocks.append(Block("para", line, loc="body"))
            elif name in ("ul", "ol"):
                for i, li in enumerate(ch.find_all("li", recursive=False), start=1):
                    for j, line in enumerate(lines_of(li)):
                        blocks.append(Block("list_item" if j == 0 else "para", line, loc="body",
                                            marker=(f"{i}." if name == "ol" else "•") if j == 0 else None))
                    for sub in li.find_all(["ul", "ol"], recursive=False):
                        walk_list(sub)
            elif name == "table":
                tno += 1
                header = None
                for i, tr in enumerate(ch.find_all("tr")):
                    cells = [c.get_text(" ") for c in tr.find_all(["th", "td"])]
                    if not any(one_line(c) for c in cells):
                        continue
                    is_h = bool(tr.find("th")) and not tr.find("td")
                    b = row_block(cells, header=header, table=tno, loc="body", is_header=is_h)
                    if is_h:
                        header = b.cells
                    blocks.append(b)
            else:
                walk(ch)
                # loose text directly inside a container div
                for s in ch.find_all(string=True, recursive=False):
                    if one_line(s):
                        blocks.append(Block("para", one_line(s), loc="body"))

    def walk_list(lst: Tag) -> None:
        for i, li in enumerate(lst.find_all("li", recursive=False), start=1):
            ls = lines_of(li)
            for j, line in enumerate(ls):
                blocks.append(Block("list_item" if j == 0 else "para", line, level=2, loc="body",
                                    marker=(f"{i}." if lst.name == "ol" else "•") if j == 0 else None))
            for sub in li.find_all(["ul", "ol"], recursive=False):
                walk_list(sub)

    walk(soup.body or soup)
    links = [a.get("href") for a in soup.find_all("a") if a.get("href")]
    return Parsed("html", blocks, "beautifulsoup/lxml", native=native, links=links)


# ----------------------------------------------------------------- eml
KV_LINE = re.compile(r"^(From|To|Cc|Bcc|Sent|Date|Subject|Attachments?)\s*:\s*\S")


def parse_eml(path: Path) -> Parsed:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    hdrs = {}
    for k in ("From", "To", "Cc", "Date", "Subject", "Message-ID", "In-Reply-To", "References"):
        if msg[k]:
            hdrs[k.lower()] = one_line(str(msg[k]))
    native = {"email": hdrs}
    try:
        native["email"]["date_iso"] = parsedate_to_datetime(msg["Date"]).isoformat()
    except Exception:
        pass
    for k in ("from", "to", "cc"):
        if msg[k]:
            native["email"][f"{k}_addrs"] = [{"name": n, "addr": a} for n, a in getaddresses([str(msg[k])])]
    blocks = [Block("email_header", f"{k}: {hdrs[k.lower()]}", loc="headers")
              for k in ("From", "To", "Cc", "Date", "Subject") if k.lower() in hdrs]
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part is not None else ""
    if part is not None and part.get_content_type() == "text/html":
        from bs4 import BeautifulSoup
        body = BeautifulSoup(body, "lxml").get_text("\n")
    attachments = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
    if attachments:
        native["email"]["attachments"] = attachments
    for para in re.split(r"\n\s*\n", body.replace("\r\n", "\n")):
        lines = [l.rstrip() for l in para.split("\n") if l.strip()]
        if not lines:
            continue
        if all(KV_LINE.match(l.strip()) for l in lines) or re.match(r"^-{2,}.*(Original|Forwarded).*-{2,}$", lines[0].strip()):
            for l in lines:
                blocks.append(Block("email_header" if KV_LINE.match(l.strip()) else "para", clean(l), loc="body"))
            continue
        quoted = all(l.lstrip().startswith(">") for l in lines)
        if quoted:
            lines = [re.sub(r"^\s*>+\s?", "", l) for l in lines]
        cur: Block | None = None
        for l in lines:                 # a paragraph may lead into "- item" lines
            l = l.strip()
            m = BULLET.match(l)
            if m:
                cur = Block("list_item", clean(l[m.end():]), loc="body", marker=m.group("m"))
                blocks.append(cur)
            elif cur is not None:
                cur.text = clean(f"{cur.text} {l}")
            else:
                cur = Block("para", clean(l), loc="body")
                blocks.append(cur)
            if not m and cur.kind == "list_item":
                pass
    return Parsed("eml", blocks, "email(stdlib)", native=native)


# ----------------------------------------------------------------- xlsx
def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def parse_xlsx(path: Path) -> Parsed:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    blocks: list[Block] = []
    native: dict = {"sheets": wb.sheetnames}
    tno = 0
    for ws in wb.worksheets:
        tno += 1
        rows = [[_cell(v) for v in r] for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(c.strip() for c in r)]
        if ws.title.strip().lower() == "about":
            about = {}
            for r in rows:
                vals = [c for c in r if c.strip()]
                if len(vals) >= 2 and vals[0] not in about:
                    about[vals[0].strip()] = " ".join(vals[1:]).strip()
                elif len(vals) == 1 and vals[0] not in about:
                    about[vals[0].strip()] = ""
            native["about"] = about
        width = max((max(i for i, c in enumerate(r) if c.strip()) + 1 for r in rows), default=0)
        blocks.append(Block("heading", ws.title, level=1, loc=f"sheet {ws.title}"))
        header = None
        for i, r in enumerate(rows, start=1):
            cells = r[:width]
            while cells and not cells[-1].strip():
                cells.pop()
            is_h = header is None and ws.title.strip().lower() != "about" and len(rows) > 1
            b = row_block(cells, header=header, table=tno, loc=f"sheet {ws.title} r{i}", is_header=is_h)
            if is_h:
                header = b.cells
            blocks.append(b)
    p = wb.properties
    native["core"] = {k: (v.isoformat() if isinstance(v, dt.datetime) else v)
                      for k, v in {"title": p.title, "creator": p.creator, "created": p.created,
                                   "modified": p.modified}.items() if v}
    return Parsed("xlsx", blocks, "openpyxl", native=native)


# ----------------------------------------------------------------- pptx
def parse_pptx(path: Path) -> Parsed:
    from pptx import Presentation

    prs = Presentation(str(path))
    blocks: list[Block] = []
    tno = 0
    for sno, slide in enumerate(prs.slides, start=1):
        loc = f"slide {sno}"
        title_shape = slide.shapes.title
        title = one_line(title_shape.text_frame.text) if title_shape is not None and title_shape.has_text_frame else ""
        blocks.append(Block("slide_title", title or f"Slide {sno}", level=1, loc=loc))
        for sh in slide.shapes:
            if title_shape is not None and sh.shape_id == title_shape.shape_id:
                continue
            if sh.has_text_frame:
                for para in sh.text_frame.paragraphs:
                    t = one_line("".join(r.text for r in para.runs) or para.text if hasattr(para, "text") else "")
                    if t:
                        blocks.append(Block("list_item" if para.level or len(sh.text_frame.paragraphs) > 1 else "para",
                                            t, level=para.level, loc=loc,
                                            marker="•" if para.level or len(sh.text_frame.paragraphs) > 1 else None))
            if getattr(sh, "has_table", False) and sh.has_table:
                tno += 1
                header = None
                for i, row in enumerate(sh.table.rows):
                    b = row_block([c.text for c in row.cells], header=header, table=tno, loc=loc, is_header=(i == 0))
                    if i == 0:
                        header = b.cells
                    blocks.append(b)
        if slide.has_notes_slide:
            for line in slide.notes_slide.notes_text_frame.text.split("\n"):
                if line.strip():
                    blocks.append(Block("notes", clean(line), loc=loc))
    cp = prs.core_properties
    native = {"core": {k: (v.isoformat() if isinstance(v, dt.datetime) else v)
                       for k, v in {"title": cp.title, "author": cp.author, "created": cp.created,
                                    "modified": cp.modified, "revision": cp.revision}.items() if v},
              "slides": len(prs.slides)}
    return Parsed("pptx", blocks, "python-pptx", native=native, pages=len(prs.slides))
