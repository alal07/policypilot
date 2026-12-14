"""Keyword search over spans, filtered by date before ranking.

    from policypilot.index.search import Searcher
    s = Searcher()
    hits = s.search("internal target provisional credit decision", as_of="2019-06-15")

mode="rule"    only versions in force on `as_of`: valid_from <= as_of < valid_to
               (the default: "what must we do / by when / how much")
mode="record"  every version known in the base snapshot, including superseded and
               future-dated ones ("which document changed X", "what did the audit find")
mode="known"   versions whose valid_from <= as_of (in force then or earlier, not later):
               for "what had been decided by D" questions

Stage 1 (recall): FTS5 BM25 over spans (sentence / heading path / doc ID+title, weighted
1.0 / 0.35 / 0.25), plus every span of the best-matching sections (section_fts).
Stage 2 (precision, "small-to-big"): rerank the pool by
    0.35 * share of the question's IDF mass the span covers
  + 0.35 * share its whole section covers
  + 0.30 * BM25 normalised to the pool's best
Coverage is not length-normalised, so a 6-word list item no longer beats the full
sentence that states the rule.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field

from .build import DB
from .spans import STOP, tokens

WEIGHTS = (1.0, 0.35, 0.25)
# second stage: final = A*span coverage + B*section coverage + C*normalised BM25
RERANK = (0.35, 0.35, 0.30)
POOL_SPANS, POOL_SECTIONS, PER_SECTION = 300, 40, 80


@dataclass
class Hit:
    span_id: str
    version_id: str
    doc_id: str | None
    version: int | None
    title: str | None
    doc_type: str
    kind: str
    raw_text: str
    score: float
    section_id: int
    heading_path: str
    loc: str
    valid_from: str | None
    valid_to: str | None
    authority_tier: int
    repo_tier: int | None
    ocr: bool
    meta: dict = field(default_factory=dict)

    def cite(self) -> dict:
        return {"doc_id": self.doc_id, "version": self.version, "quote": self.raw_text}


def build_query(text: str) -> str:
    seen, terms = set(), []
    for t in tokens(text):
        if t in STOP or t in seen or len(t) < 2 and not t.isdigit():
            continue
        seen.add(t)
        terms.append('"' + t.replace('"', '""') + '"')
    return " OR ".join(terms)


# default knowledge: the latest. A version replaced by a correction gets known_to and drops out,
# so corrections apply backwards in time (ARCHITECTURE §7.3)
KNOWLEDGE_NOW = "AND v.known_to IS NULL"


# "what did we know at <time>": versions published by then and not yet corrected by then
KNOWLEDGE_AT = ("AND v.known_from <= :known_at AND (v.known_to IS NULL OR :known_at < v.known_to)")


def known_at_param(known_at: str | None) -> str | None:
    """A bare date means the end of that day (events carry full timestamps)."""
    if known_at and len(known_at) == 10:
        return known_at + "T23:59:59"
    return known_at


def temporal_sql(mode: str, known_at: str | None = None) -> str:
    know = KNOWLEDGE_AT if known_at else KNOWLEDGE_NOW
    if mode == "rule":
        return ("AND v.valid_from <= :as_of AND (v.valid_to IS NULL OR :as_of < v.valid_to) "
                f"AND v.lifecycle_flag <> 'deleted' {know}")
    if mode == "known":
        return f"AND v.valid_from <= :as_of AND v.lifecycle_flag <> 'deleted' {know}"
    if mode == "scheduled":     # announced by as_of but not yet in force (e.g. CPS-SOP-211 v3 on 2026-11-26)
        return f"AND v.valid_from > :as_of AND v.known_from <= :as_of || 'T23:59:59' {know}"
    if mode == "record":
        return f"{KNOWLEDGE_AT}" if known_at else ""
    raise ValueError(mode)


class Searcher:
    def __init__(self, db=DB):
        self.con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        self.con.row_factory = sqlite3.Row

    def _filters(self, mode, doc_types, doc_ids, version_ids, params) -> str:
        where = [temporal_sql(mode, params.get("known_at"))]
        for name, vals, col in (("dt", doc_types, "v.doc_type"), ("di", doc_ids, "v.doc_id"),
                                ("vi", version_ids, "v.version_id")):
            if vals:
                keys = [f":{name}{i}" for i in range(len(vals))]
                where.append(f"AND {col} IN ({','.join(keys)})")
                params.update({f"{name}{i}": x for i, x in enumerate(vals)})
        return " ".join(where)

    def idf(self, terms: list[str]) -> dict[str, float]:
        if not hasattr(self, "_n"):
            self._n = self.con.execute("SELECT count(*) FROM spans").fetchone()[0]
            self._idf: dict[str, float] = {}
        miss = [t for t in terms if t not in self._idf]
        if miss:
            ph = ",".join("?" * len(miss))
            df = dict(self.con.execute(f"SELECT term, doc FROM span_vocab WHERE term IN ({ph})", miss).fetchall())
            for t in miss:
                d = df.get(t, 0)
                self._idf[t] = math.log((self._n - d + 0.5) / (d + 0.5) + 1.0) if d else 0.0
        return {t: self._idf[t] for t in terms}

    SELECT = """SELECT s.rowid AS rid, s.span_id, s.version_id, s.kind, s.raw_text, s.section_id, s.loc, s.ocr, s.meta,
                   v.doc_id, v.version, v.title, v.doc_type, v.valid_from, v.valid_to,
                   v.authority_tier, v.repo_tier, sec.heading_path, sec.text AS section_text"""

    def search(self, text: str, *, as_of: str | None = None, mode: str = "rule", k: int = 20,
               doc_types: list[str] | None = None, doc_ids: list[str] | None = None,
               version_ids: list[str] | None = None, rerank: bool = True,
               known_at: str | None = None) -> list[Hit]:
        q = build_query(text)
        if not q:
            return []
        if as_of is None and mode != "record":
            mode = "record"
        params: dict = {"q": q, "as_of": as_of, "known_at": known_at_param(known_at)}
        where = self._filters(mode, doc_types, doc_ids, version_ids, params)
        base = f"""FROM spans s JOIN versions v ON v.version_id = s.version_id
                   JOIN sections sec ON sec.section_id = s.section_id"""
        pool: dict[int, dict] = {}
        for r in self.con.execute(f"""{self.SELECT}, bm25(span_fts, {WEIGHTS[0]}, {WEIGHTS[1]}, {WEIGHTS[2]}) AS bm
                FROM span_fts JOIN spans s ON s.rowid = span_fts.rowid
                JOIN versions v ON v.version_id = s.version_id JOIN sections sec ON sec.section_id = s.section_id
                WHERE span_fts MATCH :q {where} ORDER BY bm LIMIT {POOL_SPANS if rerank else k}""", params):
            pool[r["rid"]] = dict(r) | {"bm": -r["bm"]}
        if rerank:
            secs = [r[0] for r in self.con.execute(f"""SELECT sec.section_id FROM section_fts
                    JOIN sections sec ON sec.section_id = section_fts.rowid
                    JOIN versions v ON v.version_id = sec.version_id
                    WHERE section_fts MATCH :q {where}
                    ORDER BY bm25(section_fts, 1.0, 0.5, 0.3) LIMIT {POOL_SECTIONS}""", params)]
            if secs:
                ph = ",".join(str(int(x)) for x in secs)
                for r in self.con.execute(f"""{self.SELECT} {base} WHERE s.section_id IN ({ph})"""):
                    pool.setdefault(r["rid"], dict(r) | {"bm": 0.0})
            terms = [t.strip('"').replace('""', '"') for t in q.split(" OR ")]
            idf = self.idf(terms)
            total = sum(idf.values()) or 1.0
            top_bm = max((c["bm"] for c in pool.values()), default=1.0) or 1.0
            sec_cov: dict[int, float] = {}
            for c in pool.values():
                st = set(tokens(c["raw_text"]))
                cov = sum(w for t, w in idf.items() if t in st) / total
                if c["section_id"] not in sec_cov:
                    tt = set(tokens(c["section_text"] + " " + (c["heading_path"] or "")))
                    sec_cov[c["section_id"]] = sum(w for t, w in idf.items() if t in tt) / total
                c["score"] = RERANK[0] * cov + RERANK[1] * sec_cov[c["section_id"]] + RERANK[2] * c["bm"] / top_bm
        else:
            for c in pool.values():
                c["score"] = c["bm"]
        ranked = sorted(pool.values(), key=lambda c: -c["score"])[:k]
        return [Hit(span_id=r["span_id"], version_id=r["version_id"], doc_id=r["doc_id"], version=r["version"],
                    title=r["title"], doc_type=r["doc_type"], kind=r["kind"], raw_text=r["raw_text"],
                    score=round(r["score"], 4), section_id=r["section_id"], heading_path=r["heading_path"],
                    loc=r["loc"], valid_from=r["valid_from"], valid_to=r["valid_to"],
                    authority_tier=r["authority_tier"], repo_tier=r["repo_tier"], ocr=bool(r["ocr"]),
                    meta=json.loads(r["meta"]) if r["meta"] else {})
                for r in ranked]

    def section(self, section_id: int) -> dict:
        r = self.con.execute("SELECT * FROM sections WHERE section_id = ?", (section_id,)).fetchone()
        return dict(r) if r else {}

    def version(self, version_id: str) -> dict:
        r = self.con.execute("SELECT json FROM versions WHERE version_id = ?", (version_id,)).fetchone()
        return json.loads(r["json"]) if r else {}

    def tombstones(self, text: str = "") -> list[dict]:
        """Files removed by a DELETE event whose path contains `text` (case-insensitive)."""
        rows = self.con.execute("SELECT json FROM tombstones WHERE lower(path) LIKE ?",
                                (f"%{text.lower()}%",)).fetchall()
        return [json.loads(r["json"]) for r in rows]

    def in_force(self, as_of: str, doc_key: str) -> list[dict]:
        """The version(s) of a lineage in force on a date."""
        rows = self.con.execute(
            "SELECT json FROM versions WHERE doc_key = ? AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to) "
            "AND known_to IS NULL",
            (doc_key, as_of, as_of)).fetchall()
        return [json.loads(r["json"]) for r in rows]
