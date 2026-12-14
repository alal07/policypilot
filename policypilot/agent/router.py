"""Stage 1, the router: one small structured call that decides how to approach a question.

It picks the default date mode for search (the most consequential choice: a rule question searched
with no date filter cites superseded text; a "which memo retired X" question searched in rule mode
cannot see a memo dated after the question), names the kind of question, and which tools it needs.
The loop can still override the mode per search; the router only sets the starting point.
"""
from __future__ import annotations

import json

from . import llm

ROUTER_SYSTEM = """You plan how to answer questions about Harborline Bank's dispute-handling policies and records.
The corpus holds versioned policies, procedures, memos, bulletins, job aids, FAQs, wiki pages, emails,
committee minutes, audit and QA reports; plus a case database and a business-day calculator.
Every question comes with an as_of date: the day the question is asked from.

Choose the default search mode:
- rule: what applies / applied on a date (current rules, "as of <date>", "in <year>", deadlines, thresholds, owners of a procedure).
- record: facts about specific documents, decisions or events wherever they sit in time: who decided, which
  memo retired/replaced X, what an audit/QA report/minutes/email said, why something changed, history of a
  document. Also any question about an event that may be dated after as_of.
- known: everything issued up to as_of, including superseded versions (comparisons over time, "has X ever").
- scheduled: changes announced by as_of but not yet in force ("what is changing", "upcoming").
A question that tests a claim ("X says ..., is that right?") is kind=conflict and uses rule mode for the
governing rule.

needs: which tools are likely needed beyond search: business_days for deadline / date-count / timeliness
questions; case_db when a case ID (HL-YYYY-NNNNNN) or case statistics appear."""

SCHEMA = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["rule", "record", "known", "scheduled"]},
        "kind": {"type": "string", "enum": ["fact", "as_of", "document_detail", "report_detail", "decision_detail",
                                            "multi_hop", "conflict", "deadline_calc", "database", "out_of_scope"]},
        "needs": {"type": "array", "items": {"type": "string", "enum": ["business_days", "case_db"]}},
        "plan": {"type": "string", "description": "one or two sentences: what to look for first"},
    },
    "required": ["mode", "kind", "needs", "plan"],
    "additionalProperties": False,
}


def route(question: str, as_of: str) -> dict:
    resp = llm.create(
        max_tokens=2000,
        system=ROUTER_SYSTEM,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": f"as_of: {as_of}\nquestion: {question}"}],
    )
    text = next((b["text"] for b in resp["content"] if b["type"] == "text"), "{}")
    try:
        r = json.loads(text)
    except json.JSONDecodeError:
        r = {"mode": "rule", "kind": "fact", "needs": [], "plan": ""}
    r["_usage"] = resp.get("usage")
    return r
