"""Stages 2-4 for one question: the search-and-tools loop, the answer (submit_answer), the quote checker.

    answer(question, as_of) -> {"id"?, "as_of", "answer", "citations", "reg_refs", "refused", "trace"}

The loop is a plain Messages API tool loop on Claude Opus 5.5: Claude calls search / read_section /
document_info / business_days / check_case / query_cases as often as it needs (up to MAX_TURNS
requests) and finishes by calling submit_answer. The history is append-only, so the prompt cache
holds across turns.
"""
from __future__ import annotations

import json
import time

from ..index.search import Searcher
from . import llm, verify
from .router import route
from .tools import TOOLS, Toolbox

MAX_TURNS = 14
EFFORT = "medium"

SYSTEM = """You answer questions from Harborline Bank's disputes operations staff, using only the bank's own documents,
its case database, a business-day calculator and the text of Regulations E and Z, all reached through your tools.
You never answer from memory.

How to work:
- Search before answering, in the vocabulary of a policy or procedure. One search is rarely enough: rephrase,
  use specific terms, follow references (a memo that changes a procedure, a procedure that implements a policy).
- Mind the date. Every question has an as_of date. For "what applies" questions the answer is the rule in force
  on as_of: check versions with document_info when several exist. Procedure IDs were renumbered DOP-2xx ->
  CPS-SOP-2xx in 2023. Memos and bulletins can override a procedure for a period; temporary exceptions expire.
- Weigh sources by authority: policy/agreement > procedure > memo/bulletin > job aid/FAQ/wiki > records > email/training.
  Wiki pages, job aids, shared-drive copies and emails can be outdated or wrong. When a question quotes such a
  source, say whether it is right, which document governs, and why the other one is wrong (superseded version,
  unofficial copy, retired page...).
- Use business_days for every date calculation and timeliness check, and check_case for every case ID: never count
  days yourself.
- Corrections: when a later version corrects an earlier one, the corrected text is what the bank holds now.
- When the answer rests on a rule that implements Regulation E or Z (deadlines, notice periods, liability limits,
  provisional credit, notices to the customer, definitions, coverage, record retention), look up the paragraph with
  the regulation tool and put its exact cite in reg_refs. The bank's documents stay the source you cite and answer from.
- If the documents do not cover the question (a product, vendor, target or code they never mention), say so and
  set refused=true. Do not guess, and do not fill gaps from general knowledge of Regulation E/Z.

Answer with submit_answer, at most three sentences: the direct answer first (date, yes/no, amount, name), then the
decisive reason (and, for date or conflict questions, which version or source governs and why). Answer every part
of the question (which document AND why; what AND when; the rule AND what replaced it), with the specifics the
documents give (names, dates, numbers, causes). State only what the documents support; no background, history or
side notes unless the question asks for them. Cite the span_ids of the sentences that state the facts
in your answer, from the governing documents: the sentence that states the rule, not headings, and nothing that
supports only a side remark."""


def _user_prompt(question: str, as_of: str, r: dict) -> str:
    needs = ", ".join(r.get("needs") or []) or "search only"
    return (f"Question: {question}\nas_of: {as_of}\n\n"
            f"Router: default search mode '{r.get('mode')}', kind '{r.get('kind')}', tools likely needed: {needs}.\n"
            f"Plan: {r.get('plan', '')}")


def answer(question: str, as_of: str, *, db=None, qid: str | None = None, expand: bool = True) -> dict:
    t0 = time.time()
    searcher = Searcher(db) if db else Searcher()
    r = route(question, as_of)
    mode = r.get("mode") if r.get("mode") in ("rule", "record", "known", "scheduled") else "rule"
    box = Toolbox(searcher, as_of, mode)
    messages = [{"role": "user", "content": _user_prompt(question, as_of, r)}]
    submitted, turns, usage, stop = None, 0, [], None
    nudged = False
    while turns < MAX_TURNS:
        turns += 1
        resp = llm.create(max_tokens=16000, system=SYSTEM, tools=TOOLS, messages=messages,
                          output_config={"effort": EFFORT})
        usage.append(resp.get("usage"))
        stop = resp.get("stop_reason")
        content = resp["content"]
        messages.append({"role": "assistant", "content": content})
        if stop == "refusal":
            break
        uses = [b for b in content if b["type"] == "tool_use"]
        if not uses:
            if nudged:
                break
            nudged = True
            messages.append({"role": "user", "content": "Finish by calling submit_answer."})
            continue
        results = []
        for b in uses:
            if b["name"] == "submit_answer":
                submitted = b["input"]
                results.append({"type": "tool_result", "tool_use_id": b["id"], "content": "recorded"})
                continue
            out, err = box.run(b["name"], b["input"])
            results.append({"type": "tool_result", "tool_use_id": b["id"], "content": out, "is_error": err})
        if submitted is not None:
            break
        if turns == MAX_TURNS - 1:
            results.append({"type": "text", "text": "Turn limit reached: call submit_answer now with what you have."})
        messages.append({"role": "user", "content": results})

    if submitted is None:
        submitted = {"answer": "I could not complete the search for this question.", "citations": [],
                     "reg_refs": [], "refused": True}
        status = "no_submit" if stop != "refusal" else "model_refusal"
    else:
        status = "ok"
    cites, problems = verify.check(searcher, submitted.get("citations") or [], as_of=as_of, mode=mode, expand=expand)
    reg_refs, reg_problems = verify.check_reg_refs(submitted.get("reg_refs") or [], as_of)
    problems += reg_problems
    if submitted.get("refused"):
        cites, reg_refs = [], []
    pred = {
        "id": qid, "as_of": as_of,
        "answer": (submitted.get("answer") or "").strip(),
        "citations": [{"doc_id": c["doc_id"], "version": c["version"], "quote": c["quote"]} for c in cites],
        "reg_refs": reg_refs,
        "refused": bool(submitted.get("refused")),
    }
    tot = {k: sum((u or {}).get(k) or 0 for u in usage + [r.get("_usage")])
           for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
    pred["trace"] = {
        "status": status, "router": {k: v for k, v in r.items() if not k.startswith("_")}, "turns": turns,
        "tool_calls": box.calls, "citations_verified": cites, "citation_problems": problems,
        "model_citations": submitted.get("citations"), "usage": tot,
        "cost_usd": llm.cost_usd({"input": tot["input_tokens"], "output": tot["output_tokens"],
                                  "cache_read": tot["cache_read_input_tokens"],
                                  "cache_write": tot["cache_creation_input_tokens"]}),
        "seconds": round(time.time() - t0, 1),
    }
    return pred
