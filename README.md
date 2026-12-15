# PolicyPilot

**An agentic RAG assistant for bank dispute rules (Regulation E and Regulation Z).** It answers with the rule that
applied **on a given date**, and proves each answer with a **verbatim quote from the exact document version** it relied on.

**Demo video:** *(link to be added)*

| Result on the 117 public questions (corpus after all change releases) | |
|:--|:--|
| Answers | **97%** (109 correct, 7 partial, 0 wrong); mentor review: all 117 correct |
| Unanswerable questions | 7 / 7 refused, no answerable question refused |
| Quotes found word for word in the cited version | **100%** |
| Reference document versions cited | 91% |
| Cost and speed | ≈ $0.07 and ≈ 12 s per question |

Details, per question type and per change release, are in the [evaluation report](submission/EVAL_REPORT.md).

---

## The problem

A bank's disputes team works under federal deadlines: provisional credit within 10 business days, investigations within
45 or 90 days, and so on. The rules analysts actually follow are spread across hundreds of policies, procedures, wiki
pages, memos and emails. Many are outdated, contradict each other, or changed last week. A plain "chunk, embed and chat"
bot finds a matching sentence, but often from the **wrong version** of the **wrong document**.

PolicyPilot:

- answers for **any date**, using only the document versions in force on that date
- cites every claim with **document ID, version and an exact quote**, each checked in code against the stored text
- tells **active, superseded, corrected, retired and deleted** documents apart, and applies change releases incrementally
- explains **conflicts** between sources: which one governs and why the other is wrong
- uses **tools, not guesses**, for business-day deadlines, case-database checks and regulation paragraphs
- says **"not covered"** instead of inventing an answer

## How it works

```mermaid
flowchart LR
    Q["Question + as-of date"] --> R["Router<br/>(date mode, question kind)"]
    R --> L["Agent loop · Claude Opus 5.5"]
    L <--> T1["search: BM25 over sentence spans,<br/>filtered by validity on the date"]
    L <--> T2["document_info / read_section:<br/>versions, lineage, corrections, tombstones"]
    L <--> T3["business_days · check_case · query_cases<br/>(deterministic, read-only)"]
    L <--> T4["regulation: Reg E / Reg Z<br/>paragraph lookup"]
    L --> S["submit_answer<br/>(span ids, not quotes)"]
    S --> V["Verifier: quotes and versions taken<br/>from the index, regulation cites checked"]
    V --> O["Answer + exact citations"]
    CF["Change releases"] -.-> I[("Versioned index<br/>base · r1 · r2 · r3")]
    I -.-> T1
```

1. **Ingest** (`policypilot/ingest`): parses 364 files in 6 formats (Word, PDF with OCR for scans, Excel, PowerPoint,
   email, wiki pages), reads each document's control block, reconciles it with the registry, links versions into
   lineages (including the 2023 renumbering DOP-2xx → CPS-SOP-2xx) and gives every version a validity interval.
2. **Index** (`policypilot/index`): splits text into sentence, list-item and table-row spans with their section, and
   stores them in SQLite FTS5. Search filters by date **before** ranking, in four modes: in force on a date, known by a
   date, all history, or announced but not yet in force.
3. **Change feed** (`policypilot/changes`): applies each release as events: new versions (with a checksum check and an
   archive of what they replace), corrections (the replaced version stays for "as known on" questions), retirements and
   deletions (with a tombstone). One snapshot and index per state. Log: [`changes_applied.md`](submission/changes_applied.md).
4. **Agent** (`policypilot/agent`): a router picks the default date mode; Claude then searches, reads, looks up versions,
   counts business days and checks cases until it can answer, and submits span IDs. The verifier takes document ID,
   version and quote from the index, never from the model.

The full design, with the alternatives considered, is in the [architecture write-up](submission/ARCHITECTURE.md).

## Setup

Requires Python 3.12 and an Anthropic API key.

```bash
git clone https://github.com/alal07/policypilot.git
cd policypilot
python -m venv .venv
.venv/Scripts/activate            # Windows (PowerShell: .venv\Scripts\Activate.ps1)
source .venv/bin/activate         # macOS / Linux
pip install -r requirements.txt
cp .env.example .env              # then put your key after ANTHROPIC_API_KEY=
```

Get the course data (bank documents, case database, change releases, public questions). It belongs to the programme
and is **not included** in this repository; the script copies `data/`, `changes/` and `eval/questions_public.jsonl`
from the [course repository](https://github.com/fnusatvik07/p1-policypilot) (all git-ignored):

```bash
./scripts/get_data.sh             # macOS / Linux
./scripts/get_data.ps1            # Windows
```

## Run

**Ingest everything (one command, about a minute):** parse the corpus, apply the three change releases, build every index.

```bash
python -m policypilot build
python -m policypilot build --through release-01    # stop after a given release
python -m policypilot build --through none          # base corpus only, no change releases
```

**Ask a question** (default date 2026-11-23; `--stage base` answers from the corpus before any release):

```bash
python -m policypilot ask "As of December 2, 2026, what is the auto-provisional credit threshold for debit card claims?" --as-of 2026-12-02
python -m policypilot ask "The Deadline Cheat Sheet on OpsWiki says customers must report within 60 days of the transaction date. Is that right?"
python -m policypilot ask "A customer reports an unauthorized debit card purchase in writing on Wednesday, November 25, 2026. By what date must Harborline either finish the investigation or provisionally credit the account?"
python -m policypilot ask "Was provisional credit on case HL-2021-005253 posted within the Regulation E deadline?" --as-of 2021-02-01
python -m policypilot ask "What is the internal target for resolving disputes on Harborline's Apple Card?"
```

Add `--trace` to see the router's decision, every tool call, the citation checks, tokens and cost.

**Answer a whole question file** and score it:

```bash
python -m policypilot run                                         # public questions -> submission/predictions.jsonl
python -m policypilot run --questions hidden.jsonl --out hidden_predictions.jsonl
python -m policypilot run --stage base                            # the same questions on an earlier corpus state
python scripts/score.py                                           # scores by question type, citations, refusals
python scripts/release_diff.py                                    # answers that changed between corpus states
python scripts/report_tables.py                                   # every table of the evaluation report
```

API responses are cached in `store/llm_cache/`, so re-running unchanged questions costs nothing.

**Checks and tests** (no API calls):

```bash
python -m pytest -q tests                 # 70 tests: ingest, index, change feed, tools, agent, verifier
python scripts/check_changes.py           # 37 checks on the store after each release
python scripts/check_tools.py             # deadline and case-database answers vs. the public set
python scripts/eval_retrieval.py          # retrieval recall without the LLM
```

## Repository

| Path | Contents |
|:--|:--|
| `policypilot/ingest/` | Format adapters, OCR, metadata extraction and precedence, registry reconciliation, lineage, validity |
| `policypilot/index/` | Span splitter, SQLite FTS5 index, date-filtered search and rerank |
| `policypilot/changes/` | Change-release processor and the generated change log |
| `policypilot/tools/` | Business-day calculator (Fed holiday calendar), read-only case database, Reg E / Reg Z paragraphs |
| `policypilot/agent/` | Router, tools, agent loop, verifier, cached Claude client, command line |
| `scripts/` | Data fetch, scoring, release diff, grader spot-check, check scripts |
| `tests/` | Unit and integration tests |
| `submission/` | [Predictions](submission/predictions.jsonl), [evaluation report](submission/EVAL_REPORT.md), [architecture](submission/ARCHITECTURE.md), [change log](submission/changes_applied.md) |
| `docs/architecture/` | [Decisions](docs/architecture/DECISIONS.md), [data model](docs/architecture/DATA_MODEL.md), [runtime flows](docs/architecture/RUNTIME_FLOWS.md), [change-feed plan](docs/architecture/CHANGE_FEED_PLAN.md), [evaluation plan](docs/architecture/EVAL_PLAN.md) |

## Acknowledgements

Built for **Project 1 (P1-POLICYPILOT)** of a learning programme. The problem statement, the case-study bank (Harborline
Bank, N.A., a fictional bank created for the programme) and the dataset come from the
[course repository](https://github.com/fnusatvik07/p1-policypilot). The regulations, Federal Register rules and CFPB
material in that dataset are US government works.

## Licence

The code and documentation in this repository are released under the [MIT License](LICENSE). The licence does not cover
the course data fetched by `scripts/get_data`.
