"""Extract metadata candidates from every source a file offers, then resolve them.

Sources, in the order they are trusted (first valid value wins, see DATA_MODEL §4):
  control_table  the "Document Control" / report-control table (Field | Value)
  kv_lines       "Key: value" lines at the top (memos, minutes, letters, wiki pages, TERMS)
  heading        first heading "ID — Title" / slide 1 "ID | Title" / memo heading "MEMO-2021-08"
  page_header    "Harborline Bank, N.A. — Internal Use Only — {ID} — Version N" on every page
  page_footer    "{ID} vN — Uncontrolled when printed — Owner: X"
  wiki_meta      "Created by X · Last updated D · Version N"
  version_line   TERMS: "Version 4 — Effective January 1, 2025"
  about_sheet    xlsx "About" sheet
  email          RFC 822 headers
  revision_hist  "v1 | 2017-01-01 | Initial release." rows
  registry       data/registry/dms_export.csv (one or more rows per path)
  filename       ID prefix, " vN", "-vN", "(vN)", "(YYYY-MM-DD)"
  file_props     docx/pptx core properties, PDF info (weak: generator-stamped)

Every value from every source is kept in `sources`, so disagreements are visible.
"""
from __future__ import annotations

import datetime as dt
import re
from email.utils import parsedate_to_datetime

from .blocks import Block, Parsed

# ------------------------------------------------------------------ grammar
ID_PATTERNS = [
    r"CPS-SOP-\d{3}", r"DOP-\d{3}", r"POL-\d{3}", r"JA-\d{3}", r"WI-\d{3}",
    r"MEMO-\d{4}-\d{2}", r"OB-\d{4}-\d{2}", r"EML-\d{3}", r"LTR-\d{2}", r"SCR-\d{2}",
    r"TRN-\d{2}", r"FAQ-[A-Z]{2,4}-\d{2}", r"CCC-MIN-\d{4}-\d{2}", r"IA-\d{4}-\d{2}",
    r"CT-\d{4}-\d{2}", r"QA-RPT-\d{4}", r"RCSA-\d{4}", r"VDD-[A-Z]+-\d{4}",
    r"TERMS-[A-Z]+(?:-[A-Z]+)*", r"XLS-[A-Z]+(?:-[A-Z]+)*", r"PAGE-[A-Z]+",
]
ID_RX = re.compile(r"(?<![A-Z0-9-])(" + "|".join(ID_PATTERNS) + r")(?![A-Za-z0-9])")
ID_FULL = re.compile(r"^(?:" + "|".join(ID_PATTERNS) + r")$")

DOC_TYPES = [  # (prefix, doc_type, authority_tier)  1 = highest
    ("POL-", "policy", 1), ("TERMS-", "agreement", 1),
    ("CPS-SOP-", "procedure", 2), ("DOP-", "procedure", 2),
    ("OB-", "bulletin", 3), ("MEMO-", "memo", 3),
    ("JA-", "job_aid", 4), ("WI-", "work_instruction", 4), ("FAQ-", "faq", 4),
    ("SCR-", "call_script", 4), ("LTR-", "letter_template", 4), ("XLS-", "reference_table", 4),
    ("CCC-MIN-", "minutes", 5), ("IA-", "audit_report", 5), ("CT-", "compliance_test", 5),
    ("QA-RPT-", "qa_report", 5), ("RCSA-", "risk_assessment", 5), ("VDD-", "vendor_review", 5),
    ("TRN-", "training", 6), ("EML-", "email", 6), ("PAGE-", "landing_page", 4),
]

ALIASES = {
    "doc_id": ["document id", "doc id", "memo id", "bulletin id", "report number", "report id",
               "minutes id", "page id", "document number", "template id", "script id"],
    "next_review": ["next review", "next review cycle", "review cycle"],
    "title": ["title", "subject", "document title", "re"],
    "doc_type_label": ["document type", "type", "report type"],
    "version": ["version", "version number", "revision"],
    "status": ["status", "status (at issue)", "status at issue", "document status"],
    "effective_date": ["effective date", "effective", "effective/issued", "effective/issued date",
                       "effective from", "effective on"],
    "issue_date": ["issue date", "issued date", "issued", "date", "meeting date", "date issued", "report date"],
    "owner": ["owner", "policy owner", "report owner", "document owner", "procedure owner", "from",
              "prepared by", "author"],
    "supersedes": ["supersedes", "replaces"],
    "approved": ["approved by", "approved under", "approved", "approval"],
    "related": ["related procedures", "related policy", "related policies", "related documents",
                "related", "related procedure"],
    "last_updated": ["last updated"],
    "distribution": ["to", "distribution", "audience", "cc"],
    "business_unit": ["business unit"],
    "primary_system": ["primary system", "primary system impact", "primary system(s)", "primary systems",
                       "system", "system(s)"],
}
_ALIAS = {a: f for f, al in ALIASES.items() for a in al}


def canon_key(k: str) -> str | None:
    k = re.sub(r"\s+", " ", k.strip().strip(":").strip().lower())
    k = re.sub(r"\s*/\s*", "/", k)
    return _ALIAS.get(k)


# ------------------------------------------------------------------ value parsers
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE_RX = [
    (re.compile(r"\b(20\d{2}|19\d{2})-(\d{2})-(\d{2})\b"), "iso"),
    (re.compile(rf"\b({MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})\b"), "mdy"),
    (re.compile(rf"\b(\d{{1,2}})\s+({MONTHS})\s+(\d{{4}})\b"), "dmy"),
]


def parse_date(s) -> str | None:
    if s is None:
        return None
    if isinstance(s, (dt.date, dt.datetime)):
        return (s.date() if isinstance(s, dt.datetime) else s).isoformat()
    s = str(s)
    best = None
    for rx, kind in DATE_RX:
        m = rx.search(s)
        if not m or (best and m.start() > best[0]):
            continue
        try:
            if kind == "iso":
                d = dt.date(int(m[1]), int(m[2]), int(m[3]))
            elif kind == "mdy":
                d = dt.datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%B %d %Y").date()
            else:
                d = dt.datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%d %B %Y").date()
        except ValueError:
            continue
        best = (m.start(), d)
    if best is None:
        try:   # RFC 822 e-mail dates
            return parsedate_to_datetime(s).date().isoformat()
        except Exception:
            return None
    d = best[1]
    return d.isoformat() if 2010 <= d.year <= 2030 else None


def parse_version(s) -> int | None:
    if s is None:
        return None
    m = re.search(r"(?:^|\b[vV](?:ersion)?\s*|^\s*)(\d{1,2})(?:\.0+)?\b", str(s).strip())
    if not m:
        return None
    v = int(m.group(1))
    return v if v >= 1 else None


def parse_owner(s: str | None) -> dict | None:
    if not s:
        return None
    s = re.sub(r"<[^>]+>", "", s).strip().strip(",")
    name, _, role = s.partition(",")
    return {"name": name.strip(), "role": role.strip() or None, "raw": s}


def parse_refs(s: str | None) -> list[dict]:
    """'POL-001 v1.0, effective 2017-03-01' -> [{'doc_id': 'POL-001', 'version': 1}]"""
    out = []
    if not s or s.strip().lower() in ("none", "n/a", "—", "-", "new"):
        return out
    for m in ID_RX.finditer(s):
        tail = s[m.end(): m.end() + 14]
        vm = re.match(r"\s*(?:v|version\s*)(\d{1,2})(?:\.0+)?", tail, re.I)
        out.append({"doc_id": m.group(1), "version": int(vm.group(1)) if vm else None})
    return out


def doc_type_of(doc_id: str | None) -> tuple[str, int]:
    if doc_id:
        for prefix, t, tier in DOC_TYPES:
            if doc_id.startswith(prefix):
                return t, tier
    return "unidentified", 6


# ------------------------------------------------------------------ source extractors
HDR_RX = re.compile(r"Internal Use Only\s*[·•—–-]\s*(?P<id>[A-Z][A-Z0-9-]+)\s*[·•—–-]\s*Version\s*(?P<v>\d+)", re.I)
FTR_RX = re.compile(r"^(?P<id>[A-Z][A-Z0-9-]+)\s+v(?P<v>\d+)\s*[·•—–-]\s*Uncontrolled when printed\s*[·•—–-]\s*Owner:\s*(?P<owner>.+)$", re.I)
KV_RX = re.compile(r"^(?P<k>[A-Z][A-Za-z /&()\-]{0,38}?)\s*:\s*(?P<v>\S.*)$")
HEAD_ID_RX = re.compile(r"^(?P<id>[A-Z][A-Z0-9-]+)\s*(?:[—–|:-]\s*(?P<title>.+))?$")
WIKI_META_RX = re.compile(r"Created by (?P<by>.+?)\s*[·•|]\s*Last updated (?P<upd>[\d-]+)\s*[·•|]\s*Version (?P<v>\d+)")
VERSION_LINE_RX = re.compile(r"^Version\s+(?P<v>\d+)\s*[—–·,-]\s*Effective\s+(?P<d>.+)$", re.I)


def _put(d: dict, field: str, value, raw_key: str | None = None) -> None:
    if value in (None, "", []):
        return
    if field not in d:
        d[field] = value
    if raw_key:
        d.setdefault("_raw", {}).setdefault(raw_key, value)


def from_pairs(pairs: list[tuple[str, str]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        f = canon_key(k)
        if f is None:
            out.setdefault("_raw", {}).setdefault(k.strip(), v)
            continue
        _put(out, f, v.strip(), k.strip())
    return out


def control_table(blocks: list[Block]) -> dict:
    """Rows of the first two-column table whose labels are metadata keys."""
    by_table: dict[int, list[Block]] = {}
    for b in blocks[:80]:
        if b.kind in ("table_row", "table_header") and b.cells and len(b.cells) >= 2 and b.table is not None:
            by_table.setdefault(b.table, []).append(b)
    for t, rows in sorted(by_table.items()):
        pairs = [(r.cells[0], " | ".join(c for c in r.cells[1:] if c)) for r in rows
                 if not (r.cells[0].lower() == "field" and r.cells[1].lower() in ("value", "detail"))]
        pairs = [(k, v) for k, v in pairs if v]
        hits = sum(1 for k, _ in pairs if canon_key(k))
        if hits >= 3:
            d = from_pairs(pairs)
            d["_table"] = t
            return d
    return {}


def kv_lines(blocks: list[Block]) -> dict:
    pairs = []
    for b in blocks[:45]:
        if b.kind in ("para", "list_item", "email_header") and len(b.text) < 400:
            m = KV_RX.match(b.text)
            if m and canon_key(m["k"]):
                pairs.append((m["k"], m["v"]))
    return from_pairs(pairs)


def heading_src(p: Parsed) -> dict:
    for b in p.blocks[:12]:
        if b.kind in ("heading", "slide_title"):
            m = HEAD_ID_RX.match(b.text)
            if m and ID_FULL.match(m["id"]):
                return {"doc_id": m["id"], "title": (m["title"] or "").strip() or None, "_text": b.text}
    return {}


def header_footer(p: Parsed) -> tuple[dict, dict]:
    h, f = {}, {}
    for line in p.page_headers:
        m = HDR_RX.search(line)
        if m and not h:
            h = {"doc_id": m["id"], "version": int(m["v"])}
        if re.search(r"ARCHIVE\s*[—–-]\s*DO NOT USE", line, re.I):
            h["archive_banner"] = True
    for line in p.page_footers:
        m = FTR_RX.search(line)
        if m:
            f = {"doc_id": m["id"], "version": int(m["v"]), "owner": m["owner"].strip()}
            break
    return h, f


def revision_history(blocks: list[Block]) -> list[dict]:
    out = []
    for b in blocks:
        if b.kind == "table_row" and b.cells and len(b.cells) >= 2:
            m = re.fullmatch(r"v(?:ersion)?\s*(\d{1,2})(?:\.0)?", b.cells[0].strip(), re.I)
            d = parse_date(b.cells[1])
            if m and d:
                out.append({"version": int(m.group(1)), "date": d,
                            "summary": b.cells[2] if len(b.cells) > 2 else None})
    return out


FN_ID = re.compile(r"^(?P<id>" + "|".join(ID_PATTERNS) + r")(?![A-Za-z0-9])")


def filename_src(relpath: str) -> dict:
    name = relpath.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    out: dict = {"_name": name}
    m = FN_ID.match(stem)
    if m:
        out["doc_id"] = m["id"]
        rest = stem[m.end():].strip(" —–-")
        out["title"] = re.sub(r"\s+v\d+$|\s*\((?:v\d+|\d{4}-\d{2}-\d{2})\)$", "", rest).strip() or None
    v = re.search(r"(?:\s|-|\()v(\d{1,2})\)?$", stem)
    if v:
        out["version"] = int(v.group(1))
    d = re.search(r"\((\d{4}-\d{2}-\d{2})\)", stem)
    if d:
        out["date"] = d.group(1)
    return out


BODY_EFF_RX = re.compile(
    r"\b(?:this (?:bulletin|memo|memorandum|change|update|notice|guidance) (?:is|becomes|will be|takes) effective"
    r"(?: (?:on|as of|from))?"
    r"|(?:corrected )?effective date (?:for|of) this (?:bulletin|memo|memorandum|change|update|notice) is)\s+(?P<rest>.{6,40})",
    re.I)


def body_effective(blocks: list[Block]) -> dict:
    """'This bulletin is effective December 1, 2026.' -> when the rule the memo announces takes
    effect. Kept apart from the document's own validity (a bulletin issued 2026-11-25 is in
    force as a document from then, while the threshold it announces starts 2026-12-01)."""
    for b in blocks[:120]:
        if b.kind in ("para", "list_item"):
            m = BODY_EFF_RX.search(b.text)
            if m and (d := parse_date(m["rest"])):
                return {"effective_date": d, "_text": b.text[:200]}
    return {}


def file_props(p: Parsed) -> dict:
    core = p.native.get("core") or {}
    pdf = p.native.get("pdf") or {}
    return {k: v for k, v in {"title": core.get("title") or pdf.get("Title"),
                              "author": core.get("author") or core.get("creator") or pdf.get("Author")}.items() if v}


def extract(p: Parsed, relpath: str) -> dict:
    """All metadata candidates for one file, keyed by source."""
    src: dict = {}
    ct = control_table(p.blocks)
    if ct:
        src["control_table"] = ct
    kv = kv_lines(p.blocks)
    if kv:
        src["kv_lines"] = kv
    hd = heading_src(p)
    if hd:
        src["heading"] = hd
    h, f = header_footer(p)
    if h:
        src["page_header"] = h
    if f:
        src["page_footer"] = f
    wm = p.native.get("wiki_meta")
    if wm and (m := WIKI_META_RX.search(wm)):
        src["wiki_meta"] = {"owner": m["by"], "last_updated": m["upd"], "version": int(m["v"])}
    for b in p.blocks[:15]:
        if b.kind == "para" and (m := VERSION_LINE_RX.match(b.text)):
            src["version_line"] = {"version": int(m["v"]), "effective_date": parse_date(m["d"])}
            break
    if "about" in p.native:
        src["about_sheet"] = from_pairs(list(p.native["about"].items()))
    if "email" in p.native:
        e = p.native["email"]
        src["email"] = {"title": e.get("subject"), "issue_date": e.get("date"), "owner": e.get("from"),
                        "distribution": e.get("to"), "message_id": e.get("message-id")}
    be = body_effective(p.blocks)
    if be:
        src["body_effective"] = be
    rh = revision_history(p.blocks)
    if rh:
        src["revision_hist"] = rh
    fp = file_props(p)
    if fp:
        src["file_props"] = fp
    src["filename"] = filename_src(relpath)
    return src


# ------------------------------------------------------------------ resolution
PRECEDENCE = {   # "change_event" = the release event that delivered the file (DATA_MODEL §4: after the document, before the registry)
    "doc_id": ["control_table", "kv_lines", "heading", "page_header", "page_footer", "about_sheet",
               "change_event", "registry", "filename"],
    "version": ["control_table", "kv_lines", "wiki_meta", "page_header", "page_footer", "version_line",
                "about_sheet", "change_event", "registry", "filename"],
    "title": ["control_table", "kv_lines", "heading", "about_sheet", "email", "change_event", "registry",
              "file_props", "filename"],
    "effective_date": ["control_table", "kv_lines", "version_line", "about_sheet",
                       "change_event", "registry", "filename"],
    "issue_date": ["control_table", "kv_lines", "email", "wiki_meta"],
    "owner": ["control_table", "kv_lines", "page_footer", "about_sheet", "wiki_meta", "email", "registry", "file_props"],
    "status": ["control_table", "kv_lines"],
    "doc_type_label": ["control_table", "kv_lines"],
    "supersedes": ["control_table", "kv_lines"],
    "approved": ["control_table", "kv_lines"],
    "related": ["control_table", "kv_lines"],
    "distribution": ["control_table", "kv_lines", "email"],
}
VALIDATE = {
    "doc_id": lambda v: (v.strip() if isinstance(v, str) and ID_FULL.match(v.strip()) else None),
    "version": parse_version,
    "effective_date": parse_date,
    "issue_date": parse_date,
}


def candidates(src: dict, field: str, registry: dict | None) -> list[tuple[str, object, object]]:
    """[(source, raw, validated)] for a field, in precedence order."""
    out = []
    for s in PRECEDENCE[field]:
        if s == "registry":
            raw = (registry or {}).get({"effective_date": "effective_date"}.get(field, field))
        elif s == "filename" and field == "effective_date":
            raw = src.get("filename", {}).get("date")
        elif s == "file_props" and field == "owner":
            raw = src.get("file_props", {}).get("author")
        elif s == "wiki_meta" and field == "issue_date":
            raw = src.get("wiki_meta", {}).get("last_updated")
        else:
            raw = src.get(s, {}).get(field) if isinstance(src.get(s), dict) else None
        if raw in (None, ""):
            continue
        fn = VALIDATE.get(field)
        val = fn(raw) if fn else (str(raw).strip() or None)
        out.append((s, raw, val))
    return out


def resolve(src: dict, registry: dict | None) -> tuple[dict, dict, list[dict]]:
    """Return (resolved values, provenance per field, disagreements)."""
    res, prov, disc = {}, {}, []
    for field in PRECEDENCE:
        cands = candidates(src, field, registry)
        valid = [(s, r, v) for s, r, v in cands if v not in (None, "")]
        if not valid:
            continue
        s0, r0, v0 = valid[0]
        res[field], prov[field] = v0, s0
        if field in ("doc_id", "version", "effective_date", "issue_date"):
            others = {s: v for s, _, v in valid[1:] if v != v0}
            if others:
                disc.append({"field": field, "chosen": v0, "chosen_from": s0, "others": others})
    return res, prov, disc
