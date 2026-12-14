"""The tools the agent may call, and the code that runs them.

Every tool returns compact JSON. Text the agent may cite always comes with its span_id: the
answer cites span_ids, and the quote checker (verify.py) takes doc_id, version and quote from the
index, never from the model's own typing.
"""
from __future__ import annotations

import json
import re

from ..index.search import Searcher
from ..tools import business_days as bd
from ..tools import casedb
from ..tools import regulation

MODES = ["rule", "known", "record", "scheduled"]


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS = [
    {"name": "search",
     "description": (
         "Keyword search (BM25) over every sentence, list item and table row of the document corpus. "
         "Write queries in the words a policy would use, not the question's words: try 2-3 rephrasings "
         "and specific terms (IDs like CPS-SOP-211, amounts like $500, regulation cites like 1005.11). "
         "Date modes: 'rule' = versions in force on as_of (default; use for what applies/applied on a date); "
         "'known' = everything issued up to as_of; 'record' = all history, no date filter (use for which "
         "document did X, who decided, audits, minutes, emails, anything dated after as_of); "
         "'scheduled' = announced by as_of but not yet in force. Each hit has span_id, the document, "
         "version, validity dates, authority tier (1 policy/agreement > 2 procedure > 3 memo/bulletin > "
         "4 job aid/FAQ/wiki > 5 records > 6 email/training) and the text."),
     "input_schema": _obj({
         "query": {"type": "string"},
         "mode": {"type": "string", "enum": MODES},
         "as_of": {"type": "string", "description": "YYYY-MM-DD; defaults to the question's date"},
         "doc_ids": {"type": "array", "items": {"type": "string"}, "description": "restrict to these doc IDs"},
         "k": {"type": "integer", "description": "number of hits, default 10, max 25"},
     }, ["query"])},
    {"name": "read_section",
     "description": "The full section around a span (all its sentences, each with its own span_id), "
                    "for context or to find the exact sentence to cite.",
     "input_schema": _obj({"span_id": {"type": "string"}}, ["span_id"])},
    {"name": "document_info",
     "description": (
         "Look up a document by ID (e.g. CPS-SOP-211, DOP-211, WI-031) or by words of its title or file "
         "name (e.g. 'Provisional Credit Procedure FINAL'). Returns every version with its validity "
         "dates, which version is in force on as_of, supersedes/replaced-by links (DOP-2xx were renumbered "
         "to CPS-SOP-2xx), owner, status, corrections, retirements, unofficial copies and deleted files."),
     "input_schema": _obj({"doc": {"type": "string"},
                           "as_of": {"type": "string", "description": "YYYY-MM-DD; defaults to the question's date"}},
                          ["doc"])},
    {"name": "business_days",
     "description": (
         "Exact date arithmetic for dispute deadlines (business day = Mon-Fri excluding Federal Reserve "
         "holidays; counting starts the day after the trigger). Operations: "
         "'deadline' (rule + date) with rule one of " + ", ".join(sorted(bd.RULES)) + "; "
         "'add_business_days' (date + n); 'add_calendar_days' (date + n); "
         "'between' (date + end_date: business and calendar days after date); "
         "'notice_timely' (date = statement sent, end_date = notice received, regulation REG_E or REG_Z). "
         "Results include the policy sentence to cite."),
     "input_schema": _obj({
         "operation": {"type": "string", "enum": ["deadline", "add_business_days", "add_calendar_days",
                                                   "between", "notice_timely"]},
         "date": {"type": "string"},
         "end_date": {"type": "string"},
         "n": {"type": "integer"},
         "rule": {"type": "string", "enum": sorted(bd.RULES) + [""], "description": "for 'deadline' only"},
         "regulation": {"type": "string", "enum": ["REG_E", "REG_Z", ""], "description": "for 'notice_timely' only"},
     }, ["operation", "date"])},
    {"name": "check_case",
     "description": (
         "Look up a dispute case (ID like HL-2021-005253) in the case database and recompute its facts: "
         "classification vs. the transaction (Fedwire wires are not Reg E), notice timeliness, new-account "
         "and point-of-sale periods, business days to provisional credit and to determination. "
         "Each check carries the policy sentence it applies."),
     "input_schema": _obj({"case_id": {"type": "string"}}, ["case_id"])},
    {"name": "query_cases",
     "description": "Read-only SQL (one SELECT) over the case database for counts and lists. Tables: "
                    "dispute_cases, case_events, accounts, transactions, statements, letters, chargebacks, "
                    "cards, customers, analysts, holidays. At most 50 rows.",
     "input_schema": _obj({"sql": {"type": "string"}}, ["sql"])},
    {"name": "regulation",
     "description": (
         "Regulation E (12 CFR 1005) and Regulation Z (1026.2, 1026.12, 1026.13) text by paragraph, as in effect "
         "on as_of, each paragraph with its exact cite (e.g. 1005.11(c)(2)(i)). Use it to find the paragraph a bank "
         "rule implements, for reg_refs. Give section (e.g. 1005.11) and/or query (words of the rule, e.g. "
         "'provisional credit within 10 business days'); with a section and no query you get its whole outline. "
         "This is not a bank document: never cite it in citations; the bank's own documents remain the source."),
     "input_schema": _obj({
         "section": {"type": "string", "description": "e.g. 1005.6; empty = search all sections"},
         "query": {"type": "string"},
         "as_of": {"type": "string", "description": "YYYY-MM-DD; defaults to the question's date"},
     }, ["query"])},
    {"name": "submit_answer",
     "description": (
         "Finish: give the final answer. Call exactly once, when you have the evidence. "
         "answer: 1-3 sentences, the direct answer first (a date, yes/no, number or name), then the key "
         "reason; name the governing document and version when it matters. "
         "citations: span_ids of the sentences that support the answer (from search/read_section results), "
         "each optionally with the exact sub-quote of that span you rely on. Cite every in-force document "
         "that states the rule, prefer the most authoritative. "
         "reg_refs: at most one cite (rarely two), the regulation paragraph the answer's rule comes from, exactly as "
         "the regulation tool writes it. Level: the numbered paragraph that carries the rule's heading (e.g. "
         "1005.11(c)(2) 'Forty-five day period', 1005.11(d)(2) 'Debiting provisional credit', 1005.6(b)(1)); go down to "
         "an (i)/(ii) item only when that item sets its own distinct limit or requirement that the question is about "
         "(e.g. 1005.11(b)(1)(i) the 60-day notice window, 1005.11(c)(3)(ii) the 90-day period); use the bare "
         "section (e.g. 1005.13) when the section has no headed paragraph for it. Empty when the question is about "
         "documents, memos, reports, decisions, history, delivery channels, routing, staffing or other internal "
         "practice rather than a regulatory requirement. "
         "refused: true when the documents do not answer the question; then say you could not find it and "
         "do not guess."),
     "input_schema": _obj({
         "answer": {"type": "string"},
         "citations": {"type": "array", "items": _obj({
             "span_id": {"type": "string"},
             "quote": {"type": "string", "description": "exact substring of the span's text; empty = whole span"},
         }, ["span_id", "quote"])},
         "reg_refs": {"type": "array", "items": {"type": "string"}},
         "refused": {"type": "boolean"},
     }, ["answer", "citations", "reg_refs", "refused"])},
]
for t in TOOLS:
    t["strict"] = True
# strict schemas need every property listed as required; optional fields are passed as "" / 0 / []
for t in TOOLS:
    s = t["input_schema"]
    s["required"] = list(s["properties"])


def _clip(s: str, n: int = 420) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n] + " …"


class Toolbox:
    """Runs tool calls for one question; remembers every span shown, for the quote checker."""

    def __init__(self, searcher: Searcher, as_of: str, mode: str = "rule"):
        self.s, self.as_of, self.mode = searcher, as_of, mode
        self.seen: dict[str, dict] = {}
        self.calls: list[dict] = []

    # -------------------------------------------------------------------------------- dispatch
    def run(self, name: str, args: dict) -> tuple[str, bool]:
        try:
            fn = getattr(self, "t_" + name)
            out = fn(**{k: v for k, v in args.items() if v not in ("", None, [], 0) or k in ("n",)})
            ok = True
        except Exception as e:  # the model sees the error and can correct its call
            out, ok = {"error": f"{type(e).__name__}: {e}"}, False
        self.calls.append({"tool": name, "args": args, "ok": ok})
        return json.dumps(out, ensure_ascii=False, default=str), not ok

    def _hit(self, h) -> dict:
        self.seen[h.span_id] = {"version_id": h.version_id, "text": h.raw_text}
        d = {"span_id": h.span_id, "doc": h.version_id, "title": _clip(h.title or "", 80), "type": h.doc_type,
             "tier": h.authority_tier, "valid": f"{h.valid_from} → {h.valid_to or 'open'}",
             "section": _clip(h.heading_path or "", 100), "text": _clip(h.raw_text)}
        if h.ocr:
            d["ocr"] = True
        return d

    # ----------------------------------------------------------------------------------- tools
    def t_search(self, query: str, mode: str | None = None, as_of: str | None = None,
                 doc_ids: list[str] | None = None, k: int | None = None) -> dict:
        mode = mode or self.mode
        as_of = as_of or self.as_of
        k = max(1, min(int(k or 10), 25))
        hits = self.s.search(query, as_of=as_of, mode=mode, k=k, doc_ids=doc_ids or None)
        return {"mode": mode, "as_of": as_of, "n": len(hits), "hits": [self._hit(h) for h in hits]}

    def t_read_section(self, span_id: str) -> dict:
        r = self.s.con.execute("SELECT section_id, version_id FROM spans WHERE span_id = ?", (span_id,)).fetchone()
        if not r:
            raise KeyError(f"unknown span_id {span_id}")
        sec = self.s.section(r["section_id"])
        rows = self.s.con.execute("SELECT span_id, raw_text FROM spans WHERE section_id = ? ORDER BY rowid",
                                  (r["section_id"],)).fetchall()
        v = self.s.version(r["version_id"])
        spans = []
        for x in rows[:60]:
            self.seen[x["span_id"]] = {"version_id": r["version_id"], "text": x["raw_text"]}
            spans.append({"span_id": x["span_id"], "text": _clip(x["raw_text"], 600)})
        return {"doc": r["version_id"], "title": v.get("title"), "valid": f"{v.get('valid_from')} → {v.get('valid_to') or 'open'}",
                "section": sec.get("heading_path"), "spans": spans, "truncated": len(rows) > 60}

    def t_document_info(self, doc: str, as_of: str | None = None) -> dict:
        as_of = as_of or self.as_of
        con = self.s.con
        d = doc.strip()
        rows = con.execute("SELECT json FROM versions WHERE doc_id = ? OR doc_key = ? OR version_id = ?",
                           (d.upper(), d.upper(), d)).fetchall()
        if rows:
            keys = {json.loads(r["json"])["doc_key"] for r in rows}
            rows = con.execute(f"SELECT json FROM versions WHERE doc_key IN ({','.join('?' * len(keys))}) "
                               "ORDER BY valid_from, version", tuple(keys)).fetchall()
        else:
            like = f"%{d.lower()}%"
            rows = con.execute("SELECT json FROM versions WHERE lower(title) LIKE ? OR lower(primary_path) LIKE ? "
                               "OR lower(json) LIKE ? ORDER BY valid_from LIMIT 12", (like, like, like)).fetchall()
        out = []
        for r in rows[:15]:
            v = json.loads(r["json"])
            in_force = (v.get("valid_from") or "9") <= as_of and (not v.get("valid_to") or as_of < v["valid_to"]) \
                and not v.get("known_to")
            e = {"version_id": v["version_id"], "title": v.get("title"), "type": v.get("doc_type"),
                 "tier": v.get("authority_tier"), "valid_from": v.get("valid_from"), "valid_to": v.get("valid_to"),
                 "valid_to_reason": v.get("valid_to_reason"), "in_force_on_as_of": in_force,
                 "status_in_doc": v.get("status_in_doc"), "owner": (v.get("owner") or {}).get("raw"),
                 "path": v.get("primary_path"), "repo": v.get("source_system"),
                 "lifecycle": v.get("lifecycle_flag")}
            for f in ("rule_effective", "known_from", "known_to", "known_to_reason", "corrects", "retired_by",
                      "issue_date", "predecessor", "successor"):
                if v.get(f):
                    e[f] = v[f]
            if v.get("supersedes"):
                e["supersedes"] = [f"{x.get('doc_id')} v{x.get('version')}" for x in v["supersedes"]]
            if v.get("copies"):
                e["copies"] = [{"path": c["path"], "flags": c.get("flags"), "text_identical": c.get("text_identical")}
                               for c in v["copies"]]
            if v.get("deleted_copies"):
                e["deleted_copies"] = v["deleted_copies"]
            out.append(e)
        tomb = self.s.tombstones(d) if len(d) >= 4 else []
        return {"as_of": as_of, "versions": out, "deleted_files": tomb,
                "note": None if out or tomb else "no document matches; try search"}

    def t_business_days(self, operation: str, date: str, end_date: str | None = None, n: int | None = None,
                        rule: str | None = None, regulation: str | None = None) -> dict:
        if operation == "deadline":
            return bd.deadline(rule, date)
        if operation == "add_business_days":
            return bd.add_business_days(date, int(n))
        if operation == "add_calendar_days":
            return bd.add_calendar_days(date, int(n))
        if operation == "between":
            return bd.business_days_between(date, end_date)
        if operation == "notice_timely":
            return bd.notice_timely(date, end_date, regulation or "REG_E")
        raise ValueError(operation)

    def t_check_case(self, case_id: str) -> dict:
        r = casedb.check_case(case_id.strip().upper())
        if r.get("found"):
            r["case"] = {k: v for k, v in r["case"].items() if v not in (None, "")}
        return r

    def t_query_cases(self, sql: str) -> dict:
        return casedb.query(sql, limit=50)

    def t_regulation(self, query: str = "", section: str | None = None, as_of: str | None = None) -> dict:
        as_of = as_of or self.as_of
        if section and not query:
            d = regulation.section(section, as_of)
            return {"section": d["section"], "title": d["title"], "effective": d["effective"],
                    "paragraphs": [{"cite": p["cite"], "text": _clip(p["text"], 160)} for p in d["paragraphs"]][:80]}
        r = regulation.lookup(query, section or "", as_of, k=8)
        for p in r["paragraphs"]:
            p["text"] = _clip(p["text"], 500)
        return r

    def t_submit_answer(self, **kw) -> dict:   # handled by the loop; kept so dispatch never fails
        return {"ok": True}
