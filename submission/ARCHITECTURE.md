# PolicyPilot — Architecture

> **Status:** implemented. [§0 As built](#0-as-built-december-2026) describes the system that was built and every place it differs from the design; [§18](#18-what-we-tried-and-dropped) records what we tried and dropped, with measurements. Sections 1–17 are the design baseline written before implementation, kept as written.

**Companion documents**

| Document | What it covers |
|:--|:--|
| [docs/architecture/DECISIONS.md](../docs/architecture/DECISIONS.md) | 16 architecture decision records (ADRs): options weighed, choice, consequences, when to revisit |
| [docs/architecture/DATA_MODEL.md](../docs/architecture/DATA_MODEL.md) | Store schema, document-version record, span model, knowledge-graph node and edge types, metadata precedence rules |
| [docs/architecture/RUNTIME_FLOWS.md](../docs/architecture/RUNTIME_FLOWS.md) | Sequence diagrams: ingest, ask, deadline, database, conflict, refusal, change release |
| [docs/architecture/CHANGE_FEED_PLAN.md](../docs/architecture/CHANGE_FEED_PLAN.md) | Event-by-event plan for the three releases, with the checks that prove each one applied |
| [docs/architecture/EVAL_PLAN.md](../docs/architecture/EVAL_PLAN.md) | Scoring method, per-type metrics, regression gates, before/after-release protocol |

---

## 0. As built (December 2026)

Sections 1–17 are the design written before implementation. This section records what was actually built, where it
differs from the design, and why. Measured experiments are in [§18.2](#182-experiments-log); scores are in the
[evaluation report](EVAL_REPORT.md).

### 0.1 The system as built

```mermaid
flowchart LR
    subgraph Build["python -m policypilot build (≈ 1 minute)"]
        IN["ingest<br/>6 format adapters + OCR,<br/>metadata, registry, lineage,<br/>validity intervals"] --> SN[("snapshot base")]
        SN --> CF["changes<br/>UPSERT · correction · RETIRE ·<br/>DELETE + tombstone"]
        CF --> S1[("r1")] --> S2[("r2")] --> S3[("r3 = live")]
        SN & S1 & S2 & S3 --> IX["index<br/>sentence spans → SQLite FTS5"]
    end
    subgraph Ask["python -m policypilot ask / run"]
        Q["question + as_of"] --> RT["router<br/>1 structured call:<br/>date mode, kind"]
        RT --> LP["agent loop · Claude Opus 5.5<br/>(≤ 14 requests)"]
        LP <--> TL["search · read_section · document_info ·<br/>business_days · check_case · query_cases · regulation"]
        LP --> SA["submit_answer<br/>(span ids)"] --> VF["verifier<br/>(plain code)"] --> OUT["answer + citations + reg_refs"]
    end
    IX -.-> TL
```

### 0.2 Module map

| Module | What it does |
|:--|:--|
| `policypilot/ingest/` | `adapters.py` (docx, pdf + `ocr.py` for 7 scans, xlsx, pptx, eml, html/wiki), `metadata.py` (13 sources with provenance and precedence), `registry.py`, `lineage.py` (version chains, DOP-2xx → CPS-SOP-2xx), `pipeline.py` (validity intervals, snapshot writer) |
| `policypilot/index/` | `spans.py` (sentence / list-item / table-row spans with section paths), `build.py` (SQLite FTS5, one index per corpus state), `search.py` (date filter in SQL before BM25, four modes, `known_at`, rerank) |
| `policypilot/changes/` | `apply.py` (release events in order, checksum check, archive of replaced bytes, corrections via `known_to`, retirements, deletions with tombstones, idempotent), `report.py` (writes `changes_applied.md`) |
| `policypilot/tools/` | `business_days.py` (Fed-observed holidays per CPS-SOP-231, 12 named deadlines each with the sentence to cite), `casedb.py` (read-only case DB: `mode=ro`, `query_only`, authorizer, SELECT-only, row cap; `check_case`), `regulation.py` (eCFR Reg E / Reg Z text by paragraph, point in time) |
| `policypilot/agent/` | `router.py`, `tools.py` (8 strict tool schemas + dispatch), `loop.py` (Messages API tool loop), `verify.py` (citation and reg_ref checks), `llm.py` (cached client, refusal fallback, cost), `cli.py` |
| `scripts/` | `score.py`, `report_tables.py`, `release_diff.py`, `grader_sheet.py`, `check_changes.py` (37 checks), `check_tools.py`, `eval_retrieval.py`, `get_data.*` |

### 0.3 Design versus build

| Component (design section) | Design | Built | Why |
|:--|:--|:--|:--|
| Store (§6, ADR-003) | One SQLite file `store/policypilot.db` with spans, FTS5, graph edges, rule facts, regulation versions | One SQLite file per corpus state (`store/policypilot.sqlite` for the live state, `store/snapshots/<state>/index.sqlite`): versions, files, sections, spans, FTS5, tombstones | **Changed.** A file per state makes every before/after-release run a simple `--stage` switch and keeps old states queryable |
| Validity and time model (§7, ADR-002, ADR-012, ADR-013) | Validity intervals at ingest; bitemporal `known_from` / `known_to`; rule vs. record questions | As designed, plus two more search modes: *known by a date* and *scheduled* (announced, not yet in force), and a `known_at` parameter | **Built**, extended: questions about announced changes ("v3 takes effect Dec 1") need the scheduled view |
| Retrieval (§9, ADR-006, ADR-007) | BM25 required, dense vectors optional; filter before rank; graph expansion | BM25 (FTS5) with filter-before-rank and a small-to-big rerank; the agent rewrites queries itself (median 3 searches) | **Vectors deferred.** See §18.2 #1 and #7: query rewriting closed most of the recall gap |
| Knowledge graph (§10, ADR-005) | Deterministic graph (`graph/` module, `networkx`) with `overrides`, `implements`, `superseded_by`, `cites_reg` edges and graph expansion at search time | **No separate graph.** Version lineage, supersession, corrections, retirements and deleted copies are fields of each version record, exposed by the `document_info` tool; regulation links come from the `regulation` tool; the agent follows references itself | **Dropped as a separate component.** Every graph-shaped question in the public set (renumbering, which memo retired a page, what replaced a procedure) is answered from the lineage fields and two tool calls; a general graph would add a build step with no measured gain |
| Regulations (§11) | `policypilot.regs`: regulation section versions in the store, `cites_reg` links | `tools/regulation.py`: parses the eCFR point-in-time text into paragraphs with canonical cites; used only for `reg_refs`, never cited as a source | **Changed**, added late: without it, 17 of the 29 questions with a reference cite missed it (§18.2 #4) |
| Tools (§12, ADR-016) | Business days with an explicit holiday calendar; read-only case SQL; optional live eCFR | Business days and case DB as designed; no live eCFR (the local eCFR copy is enough) | **Built**; live API not needed |
| Router (§13, ADR-008) | Router with deterministic paths: deadline and database questions bypass the LLM loop | One small structured LLM call sets the default date mode, question kind and likely tools; **every** question goes through the agent loop, which calls the deterministic tools | **Changed.** Deadline and database questions still need the governing sentence cited and the right version chosen; the tools guarantee the arithmetic, the loop finds the citation. All 14 scored deadline / database answers match (Q085 excluded as a label issue) |
| Composer (§13, ADR-011) | A composer stage producing structured output from the evidence | The loop ends with a `submit_answer` tool call (answer, span IDs with optional sub-quotes, reg_refs, refused); the verifier then builds the citations from the index | **Simplified.** One stage fewer; the model never types a document ID, version or quote, so citations cannot be invented |
| Authority ladder (§8, ADR-014) | Explicit override resolution before type rank | Authority tier (1 policy … 6 email) is a field on every search hit and in the system prompt; the model explains which source governs | **Changed.** Conflicts in the public set are explained correctly from the tiers plus version dates; no separate resolver was needed |
| Change feed (§14, ADR-015) | One transaction per release; time-scoped RETIRE; purging DELETE | As designed: each release produces a new snapshot; RETIRE ends validity, DELETE removes spans and keeps a tombstone; corrections hide the replaced version via `known_to` | **Built.** 37/37 checks in `scripts/check_changes.py` |
| Model settings (ADR-010) | Agent at effort `high` with streaming; router at `low`; offline `--no-llm` mode with an extractive composer | Agent at effort `medium`, no streaming (max 16k tokens per turn); router and judge at `low`; refusal fallback on; response cache keyed on the request hash. **No offline mode** | **Changed.** `medium` was accurate enough at about $0.07 per question; the cache gives free, exact re-runs, which covered the reproducibility goal of the offline mode |
| Interfaces (§15) | CLI, optional API | CLI only: `python -m policypilot build \| ask \| run` | API not needed for the submission |

### 0.4 Risks from §17, resolved

| # | Risk | Outcome |
|:--|:--|:--|
| 1 | Q085's reference answer | No grace or roll-forward rule exists in the corpus. The calculator follows POL-001 and agrees with the case database's `timely_notice` flag on all 7,865 cases; Q085 is reported as a label disagreement |
| 2 | Holiday calendar | CPS-SOP-231 prescribes the Federal Reserve calendar; the case database's own holiday table is not used |
| 4 | Router misclassifies rule vs. record | The router only sets the default; the agent switches modes per search (e.g. Q071 searches in record mode) |
| 6 | Unknown citation-matching rules | The verifier cites the chosen sentence and the same sentence in up to two other in-force versions (§18.2 #3) |
| 7 | Paraphrases that BM25 misses | The agent rewrites queries; dense retrieval stayed off (§18.2 #1, #7) |

---

## 1. Summary

PolicyPilot answers questions from Harborline's disputes analysts and compliance officers about the **rule that applied on a given date**, and proves each answer with a **verbatim quote from the exact document version** it relied on.

The design rests on one idea: **time and authority are data, not something the LLM is asked to figure out.** Every document version gets a validity interval and an authority rank during ingestion. Retrieval filters on those before any text reaches the model. The model's job is narrowed to reading pre-filtered evidence, choosing tools, and writing the answer. Every quote it emits is checked character-for-character against the stored span before the answer leaves the system.

```mermaid
flowchart LR
    subgraph Sources["5 source systems + real data"]
        S1[PolicyHub PDFs]
        S2[SharePoint DOCX/PPTX/XLSX]
        S3[OpsWiki HTML + page history]
        S4[Shared drive]
        S5[Email .eml]
        S6[eCFR Reg E / Z / CC<br/>versioned markdown]
        S7[(Case DB<br/>SQLite)]
        S8[Holiday calendars]
    end

    subgraph Ingest["Ingestion (offline, deterministic)"]
        P[Format adapters] --> M[Metadata extractor]
        M --> R[Registry reconciler]
        R --> L[Lineage resolver<br/>replaces / renumbering / page history]
        L --> T[Validity interval builder]
        T --> SEG[Segmenter<br/>section → sentence / table row]
    end

    subgraph Store["Store (single SQLite file)"]
        DV[(doc_version)]
        SP[(span + FTS5)]
        VE[(vectors - optional)]
        KG[(graph edges)]
        RF[(rule_fact)]
        RG[(reg_section_version)]
        CF[(change_log)]
    end

    subgraph Runtime["Ask-time"]
        RT[Router] --> AG[Agent loop<br/>Claude, tool use]
        AG --> RET[Temporal retriever]
        AG --> TL[Tools: business days, case SQL,<br/>reg lookup, doc lookup, live eCFR]
        AG --> CMP[Composer]
        CMP --> VER[Citation verifier<br/>+ refusal gate]
    end

    CH[changes/release-NN] --> CFP[Change-feed processor] --> Store
    Sources --> Ingest --> Store
    Store --> Runtime
    VER --> OUT["Answer + citations<br/>+ reg refs + as_of"]
```

---

## 2. What makes this problem hard (evidence from the data)

These observations from the repository drove the design. Each one is a failure that a "chunk, embed and chat" bot would hit.

| # | Observation in the data | Consequence for the design |
|:--|:--|:--|
| 1 | The registry has **51 rows with blank status, 71 with blank effective date, 29 with no doc_id, 44 with no version** (365 rows total). | The registry is one input to reconcile, not the truth. Metadata must be read from the documents themselves. |
| 2 | Current files usually **carry no version in their filename** (`CPS-SOP-211 Provisional Credit.docx` is v2); archived copies do (`… v1.docx`). | Never take the version from the filename alone. Read the in-document control block first. |
| 3 | DOP-211 became CPS-SOP-211 on 2023-06-05. The link exists **only** in the new document's control table (`Replaces: DOP-211`), not in the registry. | Lineage is a first-class graph, built from in-document evidence. An as-of query must walk across ID changes. |
| 4 | The **status inside a document** (`Status: Active`) is frozen at issue time, while the registry's status describes today. Neither describes the as-of date. | Status is never used as a filter. Validity is computed as an interval and evaluated at the question's date. |
| 5 | Documents stop applying in three ways: a successor takes over (DOP-211 v1 → v2), an **end date written in the text** (MEMO-2020-04 COVID exception "until June 30, 2021"), or a **RETIRE/DELETE event**. | The interval builder needs all three sources of end dates. |
| 6 | **WI-031 is retired on 2026-11-27, yet Q031 (as of 2020-11-16) expects it as a citation.** | RETIRE is time-scoped: hide from search after the retirement date, keep for earlier dates. |
| 7 | **Q071 has as_of 2026-11-23 but asks about MEMO-2026-11, issued 2026-11-27.** | "Which rule applied on date X" (filter by validity) is different from "what does the record say about document history" (search the full known record). The router has to tell these apart. |
| 8 | OB-2026-21 went v1 → v2 → v3 in three days. v2 corrected v1's scope; v3 corrected v2's date. **The document's own effective date (v3: 2026-11-28) differs from the rule date it announces ($500 from 2026-12-01).** | Two timelines: when a document version is in force, and when the rule it states takes effect. Corrections are treated as errata (see §7.3). |
| 9 | Three holiday sources **disagree**: the case DB's `holidays` table lists Saturday-holiday observed Fridays (e.g. 2026-07-03), while `data/real/calendar` marks those days `federal_reserve_closed = False`. Juneteenth 2021 (observed Friday 2021-06-18, the day after it became law) appears in the DB table. | The business-day calculator takes the calendar as an explicit, cited parameter, defaulting to the one CPS-SOP-231 prescribes. Tests pin the disagreeing days. |
| 10 | Emails are **quoted-printable** with soft line breaks (`dec=\nide`), and each `.eml` embeds earlier messages of the thread inline. | Decode the MIME transfer encoding before indexing, or exact-quote matching fails. Split threads into messages with their own dates and senders. |
| 11 | The same sentence appears verbatim in several documents (Q001's sentence is in CPS-SOP-201, CPS-SOP-225 and MEMO-2021-08). | Spans are deduplicated by a normalised-text hash, and the answer cites every in-force carrier, not just the top hit. |
| 12 | Old pages stay linked: the 2018 Deadline Cheat Sheet (JA-114 v1) is still reachable from Intake Basics (Q051). | Authority and freshness signals have to outrank similarity. An outdated hit becomes a **conflict to explain**, not just noise to discard. |
| 13 | Some questions are answered only by data (Q094–Q103 need the case DB), and some only by arithmetic (Q082–Q085). | Deterministic tools, not generation, produce these numbers. The LLM explains the result. |

---

## 3. Goals, non-goals and quality attributes

### 3.1 Goals

1. Answer for any as-of date using only the documents and regulation versions in force on that date. The default date is today, and it is configurable.
2. Cite every claim with doc_id, version and an exact quote that is checked before the answer is returned.
3. Detect conflicts between sources, and explain which source wins and why.
4. Absorb change releases incrementally: UPSERT, RETIRE, DELETE, and future effective dates.
5. Use tools for business-day arithmetic and case-database facts.
6. Refuse clearly when the corpus does not cover the question.
7. Be reproducible: one command to ingest, one to ask, one to evaluate, with results that can be reproduced offline.

### 3.2 Non-goals

- Making disputes decisions on a live case. PolicyPilot advises an analyst; it does not post credits or send letters.
- Legal interpretation beyond what the regulation text and the bank's own documents say.
- Real-time sync with SharePoint or Confluence. Changes arrive as release bundles.
- Multi-tenant serving, SSO, or horizontal scaling. The target is a single-machine deployment that runs from the repo.

### 3.3 Quality attributes, ranked

When two attributes pull in different directions, the higher-ranked one wins.

| Rank | Attribute | Why this rank | What it costs us |
|:--|:--|:--|:--|
| 1 | **Temporal and version correctness** | The brief's core failure: "the right answer hidden in the wrong version." | More ingestion logic; a stricter retriever that sometimes finds nothing. |
| 2 | **Citation exactness** | Citation quality is 15% of the grade, and auditors must be able to verify each quote. | Answers are built around quotable spans, so the prose is less fluent. |
| 3 | **Honest refusal** | "A confident wrong answer is the worst outcome." | Some answerable questions will be refused (a recall cost). Tune with the eval. |
| 4 | **Reproducibility** | Graders re-run the system, and hidden questions must be scored the same way. | An LLM response cache and pinned model IDs. |
| 5 | **Explainability** | Analysts must see why a source won. | Longer answers; a trace store. |
| 6 | Latency | Interactive use, but not real-time. Target p50 under 15 s, p95 under 45 s. | |
| 7 | Cost | Small corpus, small eval. | |

---

## 4. Logical architecture

### 4.1 Component view

```mermaid
flowchart TB
    subgraph ING["policypilot.ingest"]
        A1[docx adapter] & A2[pdf adapter] & A3[html adapter<br/>+ page-history] & A4[eml adapter<br/>MIME decode, thread split] & A5[xlsx adapter<br/>sheet → rows] & A6[pptx adapter<br/>slide + notes]
        A1 & A2 & A3 & A4 & A5 & A6 --> NRM[Normaliser<br/>unicode, whitespace, keep raw text]
    end

    subgraph META["policypilot.metadata"]
        X1[Control-block extractor] --> X2[Registry reconciler]
        X2 --> X3[Lineage resolver]
        X3 --> X4[Validity builder]
        X4 --> X5[Authority ranker]
    end

    subgraph IDX["policypilot.index"]
        I1[Segmenter] --> I2[FTS5 BM25]
        I1 --> I3[Dense vectors<br/>optional]
        I1 --> I4[Rule-fact extractor<br/>N business days, $N, N calendar days]
        I5[Graph builder]
    end

    subgraph REG["policypilot.regs"]
        RG1[eCFR version loader<br/>Reg E / Z / CC + commentary]
        RG2[Citation normaliser<br/>1005.11 c 2 i]
    end

    subgraph TOOLS["policypilot.tools"]
        T1[business_days]
        T2[case_db read-only SQL]
        T3[reg_lookup as-of]
        T4[doc_lookup id + version]
        T5[search_policy as-of]
        T6[live_ecfr optional, cached]
    end

    subgraph AGENT["policypilot.agent"]
        G1[Router / question classifier]
        G2[Loop controller<br/>Claude Messages API, tool use]
        G3[Conflict resolver]
        G4[Composer<br/>structured output]
        G5[Citation verifier]
        G6[Refusal gate]
    end

    subgraph CFEED["policypilot.changefeed"]
        C1[Release reader] --> C2[sha256 check] --> C3[Event applier<br/>UPSERT / RETIRE / DELETE] --> C4[Incremental re-index] --> C5[Change log]
    end

    subgraph IF["Interfaces"]
        U1[CLI: ingest / ask / apply-release / eval]
        U2[HTTP API: FastAPI]
        U3[Eval harness]
    end

    ING --> META --> IDX
    REG --> IDX
    IDX --> TOOLS
    TOOLS --> AGENT
    CFEED --> META
    IF --> AGENT
```

### 4.2 Proposed repository layout

```
policypilot/
  config.py                 # paths, model IDs, today/snapshot date, calendar choice
  ingest/                   # one adapter per format + normaliser
  metadata/                 # control-block extraction, reconciliation, lineage, validity, authority
  index/                    # segmenter, FTS5, optional vectors, rule facts
  graph/                    # schema + builder + traversal helpers
  regs/                     # eCFR versioned loader, citation normaliser
  tools/                    # business_days, case_db, reg_lookup, doc_lookup, search_policy, live_ecfr
  agent/                    # router, loop, prompts/, composer, verifier, refusal, conflicts
  changefeed/               # release reader + event applier
  cli.py  server.py
eval/run.py  eval/score.py  # harness (the public questions file stays where it is)
store/                      # GENERATED, git-ignored: policypilot.db, vectors, traces, llm_cache
tests/                      # unit + golden tests (see EVAL_PLAN.md §6)
submission/                 # deliverables
```

---

## 5. Ingestion pipeline

### 5.1 Format adapters

Every adapter outputs the same structure: a list of **blocks** (heading, paragraph, list item, table row, slide, email message). Each block keeps its raw text, its position, and its heading path. Exact-quote verification depends on keeping the raw text intact.

| Format | Count | Library (planned) | Specific handling |
|:--|--:|:--|:--|
| docx | 161 | `python-docx` | Read the **Document Control** table as key/value pairs, then the **Revision History** table. Tables become one block per row, with cells joined by ` \| `, because the reference quotes for CCC minutes and audit reports are whole table rows (Q104, Q122). Word lock files (`~$*.docx`) are skipped. |
| pdf | 66 | `pypdf`, with `pdfplumber` as a fallback for tables | Policies and audit reports. Join hyphenated line breaks. Remove repeated page headers and footers, detected as lines that recur on more than half the pages. Keep `**11 of 45**` as plain text while also storing the original characters: Q123's reference quote contains markdown-style bold, so the stored text must match the source's actual characters. |
| html | 98 | `beautifulsoup4` + `lxml` | Two metadata sources: the Confluence `.meta` line ("Last updated … Version 2") and the in-content header (`Type / Version / Effective/Issued / Status / Owner`). Pages in `_page-history/*-v1.html` are earlier versions of the live page with the same slug. Keep `<a href>` targets, because "still linked from Intake Basics" (Q051) is a graph edge. |
| eml | 20 | stdlib `email` with the `policy=default` parser | Decode quoted-printable and RFC 2047 subjects. Split the inline thread on `From: … Date: … Subject:` blocks. Each message becomes a block with its own date and sender. Doc version is 1. |
| xlsx | 13 | `openpyxl` (read-only, data only) | One block per row, with the header row prepended as `col=value` pairs. The sheet name and the file's "(v3)" or "(v4)" suffix feed the version. The escalation matrix v3 (shared drive) versus v4 (SharePoint) is a known conflict (Q055). |
| pptx | 8 | `python-pptx` | One block per slide, plus the speaker notes. Training decks (TRN-xx) are low authority but often repeat a rule verbatim (Q004 cites TRN-07). |

**Trade-off: unstructured parsers versus per-format adapters.** A generic "parse anything" library such as `unstructured` or `docling` would save code, but it re-flows text, merges table cells and normalises characters. All three break verbatim quotes. Six small adapters are about 600 lines of code in total and leave us fully in control of the exact characters stored.

### 5.2 Metadata extraction and reconciliation

Each candidate field (doc_id, version, effective date, status, owner, title, replaces) is collected from up to five evidence sources and resolved by precedence. The full table is in [DATA_MODEL.md §4](../docs/architecture/DATA_MODEL.md#4-metadata-precedence). In summary:

1. **In-document control block.** This is the document's own declaration of what it is. The brief says the documents are the source of truth.
2. **Change event**, for files that arrived through a release.
3. **Registry row** (`dms_export.csv`).
4. **Path conventions**: `_Archive/`, `Archive (do not use)/`, `_Versions/`, `_page-history/`, `Legacy/`, a year folder, a `vN` filename suffix.
5. **Inference**, for example from the successor's effective date, or from a matching normalised-text hash against a known version.

Every disagreement between sources is written to `metadata_discrepancy` (doc, field, value per source, winner, rule). This serves two purposes: (a) the architecture write-up can quantify the registry's unreliability, and (b) an answer can warn an analyst when the registry says something different from the document.

**Identifying documents with no ID.** "Provisional Credit Procedure FINAL.docx" has no doc_id, version or status in the registry. The reconciler compares its normalised-text hash and sentence-level Jaccard similarity against every known version. If similarity is at least 0.9, it records `copy_of → DOP-211 v2` with that score, and sets its authority to `unofficial_copy`. This produces the Q057 answer ("an unofficial copy of legacy DOP-211 v2") from evidence rather than from the filename.

### 5.3 Lineage resolution

The lineage graph links versions of the same logical document, including across renumbering. The evidence comes from four places, strongest first:

1. An explicit `Replaces:` field or "Replaces DOP-211" in the revision history.
2. A change event's `supersedes` field.
3. Two versions with the same doc_id and different version numbers.
4. Wiki page history (`slug-v1.html` precedes `slug.html`).

A **renumbering rule** (DOP-2xx → CPS-SOP-2xx, from POL-011 v2 and MEMO-2023-06) is applied only as a **fallback hypothesis**, and only when the title also matches. It never overrides explicit evidence. Each inferred edge carries `evidence = "inferred:renumbering"`, so it can be audited and turned off.

**Trade-off.** Hard-coding the renumbering would also link IDs that were renumbered *and* re-scoped. Not using the rule at all would break as-of questions for any CPS-SOP whose control table lacks a `Replaces` row. Keeping it as a low-confidence fallback, gated on a title match, falls between the two.

### 5.4 Segmentation: small-to-big spans

| Level | Unit | Used for |
|:--|:--|:--|
| **Section** | A heading plus its body, at most about 400 tokens | Context given to the LLM |
| **Span** | One sentence, one list item, or one table row | Retrieval scoring, quoting, citation verification |

Retrieval scores **spans**, then expands each hit to its parent **section** for the LLM. The LLM can only quote span text, and the verifier checks each quote against the span store.

**Why not fixed token windows.** Every reference quote in the eval is one sentence or one table row. A window boundary can cut a sentence in half, and once neighbouring text is mixed in, verbatim copying becomes unreliable. Pure sentence-level retrieval has the opposite problem: it loses context such as "Until June 30, 2021, …" being the first clause of the COVID memo. Small-to-big keeps the precision of sentences and the context of sections.

**Sentence splitting.** Use a rule-based splitter that is aware of legal abbreviations: `12 CFR 1005.11(c)(2)(i)`, `e.g.`, `No.`, `$5,000.00`, `U.S.`. A general NLP splitter breaks on `1005.11.` A test suite of 50 hand-picked tricky sentences from the corpus pins the behaviour.

### 5.5 Rule facts (structured extraction)

A regex extractor turns spans like "within **10 business days**", "**$250**", "**45 calendar days**", "**60 days** after we sent the periodic statement" into rows of `rule_fact(span_id, quantity, unit, qualifier, topic_key)`.

- `qualifier` captures modifiers that change meaning: *internal target* versus *regulatory deadline*, *new account*, *point-of-sale*, *foreign-initiated*, *over $25,000*.
- `topic_key` comes from a small curated vocabulary of about 40 keys, such as `provisional_credit.decision_deadline`, `notice.timeliness_window`, `auto_pc.threshold` and `approval.high_value`. It is assigned by keyword rules, with an LLM fallback that is cached.

Rule facts power conflict detection (§8). Two in-force spans with the same topic key and qualifier but **different quantities** are a candidate conflict.

**Why the qualifier matters.** The 7-business-day internal target and the 10-business-day regulatory limit are **not** in conflict. They are different attributes of the same topic. Without the qualifier, the detector would flag every provisional-credit document.

---

## 6. Store

**One SQLite file**, `store/policypilot.db`, holds everything: document versions, spans, the FTS5 index, graph edges, rule facts, regulation section versions, the change log, the discrepancy log, and the LLM response cache. Vectors, if enabled, live in a sidecar file keyed by span_id. The full schema is in [DATA_MODEL.md](../docs/architecture/DATA_MODEL.md).

| Decision driver | Why SQLite wins here |
|:--|:--|
| Atomic release application | Each release is applied in a single transaction. A failed sha256 check or parse error rolls the whole release back, so there are never half-applied releases. |
| Reproducibility | One file, no server. Graders run `policypilot ingest` and get the identical store. |
| Scale | About 364 documents, roughly 25–40k spans (estimated), plus about 130 regulation section versions. FTS5 BM25 over that takes milliseconds. |
| Graph | About 10–20k edges. Recursive CTEs handle lineage walks, and `networkx` loads the whole graph in memory for multi-hop work. |
| Familiarity | The case DB is already SQLite, so the SQL tool and the store share one dialect. |

Alternatives considered: Postgres + pgvector, Neo4j, Chroma/Qdrant, and LightRAG's default storage. See [ADR-003](../docs/architecture/DECISIONS.md#adr-003-single-sqlite-store) and [ADR-005](../docs/architecture/DECISIONS.md#adr-005-deterministic-knowledge-graph-instead-of-lightrag-extraction).

---

## 7. Time model: as-of dates, versions and change releases

### 7.1 Two timelines (bitemporal)

| Timeline | Field | Question it answers |
|:--|:--|:--|
| **Valid time** | `valid_from`, `valid_to` on each document version | "Which version was in force on date D?" |
| **Knowledge time** | `known_from` (ingest time or the event's `emitted_at`), `known_to` (when a correction replaced this knowledge) | "What did the bank's record say on date K?" |

**Default query mode: valid at the as-of date, known as of now.** We answer with the best current knowledge of what applied at the as-of date. Corrections that arrived later are therefore applied backward in time (§7.3).

A second mode, `--as-known-at K`, reproduces what an analyst could have found on date K, errors included. It supports audit questions such as "why did the analyst use $500 on November 26?". It is off by default.

### 7.2 Computing the validity interval

```
valid_from = effective date, by metadata precedence (§5.2)
valid_to   = earliest of:
               (a) valid_from of the next version in the lineage chain (§5.3), across renumbering
               (b) an end date stated in the text ("until June 30, 2021" → 2021-07-01, exclusive)
               (c) the effective_from of a RETIRE event for this document
               (d) the effective_from of a DELETE event for this file
             or open-ended
in_force(v, D) := valid_from ≤ D < valid_to
```

Worked example from the registry, with dates still to be confirmed against the document text:

| Version | valid_from | valid_to | In force on 2019-06-15? |
|:--|:--|:--|:--|
| DOP-211 v1 | 2017-03-01 | 2021-09-01 (from v2) | **yes**, so Q030's answer is "10th business day" |
| DOP-211 v2 | 2021-09-01 | 2023-06-05 (from CPS-SOP-211 v1, via `Replaces`) | no |
| CPS-SOP-211 v1 | 2023-06-05 | 2025-01-15 | no |
| CPS-SOP-211 v2 | 2025-01-15 | 2026-12-01 (from release 1, v3) | no |
| CPS-SOP-211 v3 | 2026-12-01 | open | no |

Overlay documents such as memos and bulletins sit **on top of** a procedure for a limited window. MEMO-2020-04 runs from 2020-04-15 to 2021-07-01, using an end date found in the text. On 2020-11-16, DOP-211 v1 and MEMO-2020-04 are both in force. The authority rules (§8) let the memo's explicit temporary override win, which gives Q031's answer: "15th business day under the COVID exception".

### 7.3 Corrections and future-dated changes (the OB-2026-21 case)

| Event | known_from | Document says | How it is modelled |
|:--|:--|:--|:--|
| CPS-SOP-211 v3 UPSERT | 2026-11-25 | Threshold $500 | valid_from **2026-12-01**. Before that date it is **scheduled**, not in force. |
| OB-2026-21 v1 | 2026-11-25 | $500 for debit, ATM **and QuickSend**, from Dec 1 | Bulletin valid from 2026-11-25. Its rule fact carries `rule_effective = 2026-12-01`. |
| OB-2026-21 v2 | 2026-11-27 | "Correction": **no QuickSend**; rule date restated as **Nov 25** | Marked `is_correction`. Retroactively replaces v1 in default mode. |
| OB-2026-21 v3 | 2026-11-28 | "Correction to the correction": rule date is **Dec 1** | Marked `is_correction`. Retroactively replaces v2. |

The resulting answers:
- **As of 2026-11-26 (Q048):** $250. CPS-SOP-211 v2 is in force. v3 is scheduled for Dec 1, and OB-2026-21 (current knowledge, v3) also says Dec 1. The answer **mentions the scheduled change**, because analysts need to know a change is coming.
- **As of 2026-12-02 (Q049):** $500, citing CPS-SOP-211 v3 and OB-2026-21 v3.

**Why corrections apply backward by default.** Version v2 was *wrong* about the date. If we treated v2 as prospective (in force from Nov 27 to Nov 28), an as-of-Nov-27 question would get "$500 since Nov 25", which the bank later declared an error. The tradeoff is that this mode cannot show "what the analyst saw on Nov 27". The `--as-known-at` mode exists for exactly that question.

**Detecting a correction.** A version is a correction if its event comment starts with "Correction", or its body contains "supersedes … in error", "correction", or "restated". The flag is stored with its evidence and can be overridden per event in a small YAML file if the heuristic misfires.

### 7.4 "Rule questions" versus "record questions"

Q071 asks "Which document retired WI-031?" with `as_of = 2026-11-23`, but the answer, MEMO-2026-11, is dated 2026-11-27. A strict validity filter would hide it.

The router therefore classifies each question into one of two kinds:

| Kind | Examples | Temporal filter |
|:--|:--|:--|
| **Rule question**: what must we do, by when, how much, who approves | Q002, Q030, Q048 | Valid-time filter at the as-of date (strict) |
| **Record question**: who decided, which document changed what, what an audit found, document history | Q061, Q071, Q104, Q122 | No validity filter. Searches the whole known record, including superseded, retired and future-dated versions. Answers state dates explicitly. |

The classifier is a cheap LLM call with a few-shot prompt, plus keyword features ("which document", "who was assigned", "when did … change", "audit"). Misclassification is visible in traces and measured in the eval.

**Trade-off.** One "smart" temporal filter would be simpler. But Q071-type questions prove that the as-of date in the eval file is sometimes simply the snapshot date, not a filter. Treating every as-of date as a hard filter would make these unanswerable.

---

## 8. Conflict resolution: the authority ladder

When two in-force sources disagree on the same `topic_key` and qualifier, the resolver applies these rules in order. The first rule that decides wins.

| Step | Rule | Example |
|:--|:--|:--|
| 0 | **Regulation is the floor.** A bank document may be stricter than Reg E or Reg Z, never looser. If a bank document is looser, the answer says so as a compliance issue rather than "resolving" it. | The FAQ's "90 days to dispute" versus Reg Z's 60 days (Q052) |
| 1 | **Not in force loses.** Superseded, expired, retired and scheduled versions lose to in-force ones. | JA-114 v1, the 2018 Cheat Sheet (Q051) |
| 2 | **An explicit override wins.** A document that names its target and an effective date beats the target from that date. | OB-2024-11 overrides CPS-SOP-230 from 2024-07-01 (Q054) |
| 3 | **Official repository beats unofficial copy.** PolicyHub and the SharePoint library beat OpsWiki, which beats the shared drive. Emails are evidence, not authority, unless they record an **approved exception**. | Escalation matrix v4 (SharePoint) over v3 (shared drive) (Q055); `FINAL.docx` (Q057) |
| 4 | **Document type rank.** Policy (POL) > procedure (CPS-SOP/DOP) > bulletin or memo (within its scope and window) > job aid / work instruction / FAQ > training deck. | POL-001 v4 over a wiki FAQ |
| 5 | **More specific scope beats more general.** | A new-account rule (20 business days) over the general 10-day rule (Q101) |
| 6 | **Later valid_from wins** within the same tier. | |
| 7 | Still unresolved: **report the conflict** and do not pick a winner. | |

Step 2 runs before step 4 on purpose. OB-2024-11 is "only" a bulletin, but the bank used it to change the procedure's behaviour and never updated CPS-SOP-230. Q054 and Q065 expect the bulletin to win.

**Customer agreements** (TERMS-*) are a special case. They state what the bank **promised** the customer. If an agreement is more generous than the regulation, the bank is bound by it, so the agreement is cited alongside the regulation rather than ranked below it.

The output of conflict handling is always explanatory: what each source says, which one wins, and which rule decided it. Q051–Q060 grade the explanation, not just the final value.

---

## 9. Retrieval

```mermaid
flowchart LR
    Q[question + as_of + kind] --> QE[Query expansion<br/>synonyms, doc-ID detection,<br/>CFR cite detection]
    QE --> B[BM25 over spans<br/>FTS5]
    QE --> D[Dense over spans<br/>optional]
    QE --> X[Direct hits<br/>doc_id mentioned → its spans<br/>CFR cite → reg section]
    B & D & X --> F{Temporal filter<br/>rule question: in_force at as_of<br/>record question: none}
    F --> G[Graph expansion<br/>lineage, overrides, implements, cites]
    G --> RR[Rerank<br/>RRF + authority prior + qualifier match]
    RR --> DD[Dedupe by text hash<br/>keep all carriers]
    DD --> S[Top-k spans → parent sections]
```

- **Filter before ranking, not after.** If we retrieved the top 20 and then dropped superseded versions, a popular old version could crowd every in-force hit out of the top 20. The filter is a SQL `WHERE` on `doc_version.valid_from ≤ :as_of < valid_to`, applied inside the FTS query.
- **BM25 is required; dense retrieval is optional** ([ADR-006](../docs/architecture/DECISIONS.md#adr-006-bm25-first-hybrid-retrieval)). The questions reuse the corpus's own vocabulary ("provisional credit", "notice of error"). Many candidate spans are near-duplicates, and the choice between them is made by time and authority, not by meaning. Dense retrieval goes in only if the eval shows a recall gap on paraphrased questions.
- **Graph expansion** adds spans that are linked by `overrides`, `implements`, `superseded_by` and `cites_reg`. That is how a question about CPS-SOP-230 pulls in OB-2024-11.
- **Reciprocal Rank Fusion** combines the ranked lists, using k = 60. Adding scores directly would require calibrating BM25 against cosine similarity. The authority prior is a small additive bonus *after* fusion.

---

## 10. Knowledge graph

The graph is built **deterministically** from metadata, lineage, links and regex-extracted references. The full schema is in [DATA_MODEL.md §3](../docs/architecture/DATA_MODEL.md#3-knowledge-graph).

```mermaid
graph LR
    DOC[Document<br/>logical ID] -- HAS_VERSION --> DV[DocVersion]
    DV -- SUPERSEDES --> DV2[DocVersion]
    DV -- REPLACES_ID --> DOC2[Document]
    DV -- "OVERRIDES (from a date)" --> DV3[DocVersion]
    DV -- CITES_REG --> RS[RegSection<br/>1005.11]
    RS -- HAS_VERSION --> RSV[RegSectionVersion<br/>eff 2019-04-01]
    DV -- MENTIONS_DOC --> DOC
    DV -- LINKS_TO --> DV4[wiki page]
    DV -- OWNED_BY --> P[Person / Role]
    DV -- USES_SYSTEM --> SYS[System<br/>ClaimTrack 2.0, Corvane]
    DV -- HAS_SECTION --> SEC[Section] -- HAS_SPAN --> SP[Span]
    SP -- STATES --> RF[RuleFact]
    RPT[Audit report] -- HAS_FINDING --> FN[Finding] -- ACTION_OWNER --> P
    FN -- REMEDIATED_BY --> DV
    MIN[CCC minutes] -- HAS_ACTION --> AI[ActionItem] -- ASSIGNED_TO --> P
    EV[ChangeEvent] -- AFFECTS --> DV
    DV -- COPY_OF --> DV5[DocVersion]
```

This graph is what answers the multi-hop questions:

- **Q061:** IA-2021-07 → `REMEDIATED_BY` → MEMO-2021-08 / DOP-211 v2 → `valid_from` 2021-09-01.
- **Q064:** CPS-SOP-211 → `MENTIONS_DOC` → LTR-03.
- **Q070:** POL-011 v2 → renumbering, with ClaimTrack 2.0 `USES_SYSTEM`, both dated 2023-06-05.
- **Q071:** ChangeEvent evt_r2_090 → `AFFECTS` → WI-031, justified by MEMO-2026-11.

Extracting audit findings and action items (`HAS_FINDING`, `HAS_ACTION`) is the one place where an **LLM extractor** earns its cost. Those tables vary in layout, and a cached structured-output call per report (about 40 documents) is cheap. The extractor output stores the source span_id, so every extracted edge is still citable.

---

## 11. Regulations

- **Source:** `data/real/regulations/`. Every Reg E section, the Reg Z sections 1026.2, .12 and .13 with their commentary, and Reg CC, with `version_effective_date` and `next_version_date` from `versions_index.csv`. That index already provides the validity intervals.
- **As-of lookup:** `reg_lookup("1005.11(c)(2)", as_of)` returns the paragraph text from the section version in force on that date.
- **Coverage gap:** the eCFR history starts on 2017-01-01. Questions dated earlier get a warning that regulation text before 2017 is unavailable.
- **Citation normalisation.** "Reg E 1005.11(c)(2)(ii)", "§ 1005.11(c)(2)", "12 CFR 1005.11(c)(2)" and "1005.11 c 2" all map to the canonical form `1005.11(c)(2)(ii)`. The `reg_refs` field in predictions uses the form found in the reference answers. The public set mixes `"1005.11(c)(2)"` and `"12 CFR 1005.11(c)(2)"`, so the scorer normalises both sides.
- **Linking internal documents to regulation text:** explicit cites in a document become `CITES_REG` edges. Where a rule fact matches a regulation paragraph's quantity and topic, an `IMPLEMENTS` edge is proposed with `evidence = "inferred:fact_match"`.
- **Live APIs** ([LIVE_APIS.md in the course repo](https://github.com/fnusatvik07/p1-policypilot/blob/main/docs/LIVE_APIS.md)): an optional `live_ecfr` tool checks whether the local copy is stale. Responses are cached on disk by URL and date. Live calls are **off** during eval runs, so results are reproducible.

---

## 12. Tools

All tools are plain Python functions with JSON-schema signatures. The agent calls them through Claude tool use, and the CLI and tests call them directly.

| Tool | Signature (simplified) | Deterministic? | Key design points |
|:--|:--|:--|:--|
| `search_policy` | `(query, as_of, kind, k=12)` → spans with doc_id, version, validity, authority | yes | Wraps §9. Returns validity and authority with each hit so the model can reason about them. |
| `doc_lookup` | `(doc_id, version=None, as_of=None)` → metadata, lineage, sections | yes | The version is resolved from as_of when omitted. |
| `reg_lookup` | `(cite, as_of)` → paragraph text + version dates | yes | §11 |
| `business_days` | `add(start, n, calendar)`, `count(start, end, calendar)`, `add_calendar_days(start, n)` | yes | See below |
| `case_db` | `get_case(case_id)`, `case_timeline(case_id)`, `run_sql(select_only_sql)` | yes | See below |
| `live_ecfr` | `(cite, date)` | network | Optional, cached, off during eval |

### 12.1 Business-day calculator

- **Counting convention:** the day of receipt is day 0, and counting starts the next business day. This matches the reference answers. For Q098, a notice on 2021-01-11 and credit on 2021-01-19 is **5** business days, because MLK Day (2021-01-18) and the weekend are skipped.
- **Calendar is a parameter.** The options are `cps_sop_231` (default: the bank's official list, parsed from the procedure and cross-checked against the shared-drive xlsx), `db_holidays`, and `federal_reserve`. The disagreements found in §2 row 9 are pinned by tests. The answer names the calendar it used.
- **Calendar-day deadlines** (45 or 90 days, the 60-day notice window) use plain date arithmetic. Roll-forward when a deadline falls on a non-business day is applied **only** when a cited document says so (WI-011: "If a date falls on a non-business day, move the action date to the next business day"). The answer cites that document when the roll-forward changes the date.
- **Output** includes the dates it skipped, with reasons, so the analyst sees *why* a date is December 10 (Q082: Thanksgiving, 2026-11-26).
- **Implementation:** about 80 lines, no external holiday library. The calendar data is in the repo, and libraries like `holidays` encode their own (different) observance rules.

### 12.2 Case-database tool

- Opened **read-only** (`mode=ro` URI, plus `PRAGMA query_only=1`).
- High-level functions (`get_case`, `case_timeline`, `provisional_credit_timeliness(case_id)`) cover the common question shapes. Each one returns facts **and** the regulation or policy parameters it applied, such as `new_account → 20 business days`, using the policy version in force on the case's `notice_date`. That is how Q094–Q098 cite POL-001 **v2** (2021) while Q101 cites **v4**.
- `run_sql` is the fallback for ad-hoc questions. It accepts one `SELECT` statement only, parsed and allow-listed against the 11 tables, with `LIMIT 200` injected. Personal data columns (`first_name`, `last_name`, `birth_year`, `city`) are masked unless the question explicitly needs them.
- **Classification checks** (Q100: a wire opened as Reg E) use the case's `txn_id → transactions.channel` together with POL-001's coverage rules. The tool returns raw facts; the agent applies the rule with a citation.

---

## 13. Agent loop

### 13.1 Router first, agent second

```mermaid
flowchart TD
    IN[question, as_of] --> RT{Router}
    RT -->|deadline_calc| DL[Deterministic path:<br/>extract dates + rule → business_days → cite rule]
    RT -->|database| DB[Deterministic path:<br/>case_id → timeliness / classification → cite policy at notice_date]
    RT -->|everything else| AG[Agent loop]
    DL --> CMP
    DB --> CMP
    AG --> CMP[Composer → structured answer]
    CMP --> V{Verifier}
    V -->|all quotes exact| GATE{Refusal gate}
    V -->|quote mismatch| FIX[Replace with nearest span<br/>or drop claim] --> GATE
    GATE -->|evidence sufficient| OUT[Answer]
    GATE -->|insufficient| REF[Refusal + what was searched]
```

**Why the router exists.** Deadline and database questions have a fixed shape and an exact right answer. A deterministic path is faster, cheaper and testable, and the LLM is only used to extract parameters and write the explanation. The free-form agent handles the open-ended types: document_detail, fact, as_of, conflict, multi_hop, report_detail, decision_detail and unanswerable. If the deterministic path's parameter extraction fails, it falls back to the agent.

### 13.2 Loop design

- **Model:** `claude-opus-5-5` for the loop and the composer, with adaptive thinking (always on for this model) and effort `high`. A cheaper model may be used for routing and extraction *if* the eval shows no loss ([ADR-010](../docs/architecture/DECISIONS.md#adr-010-llm-provider-and-model-tiering)).
- **Self-hosted loop on the Messages API**, not a hosted agent service. The tools need local access to the 150 MB case DB and the store, graders must run it from the repo, and bank documents should not need a remote sandbox ([ADR-009](../docs/architecture/DECISIONS.md#adr-009-self-hosted-agent-loop-on-the-messages-api)).
- **Step budget:** at most 8 tool rounds per question. Parallel tool calls are allowed, and all results go back in one message. If the budget runs out, the composer answers from what has been gathered, or the refusal gate refuses.
- **Context:** the system prompt and tool definitions are static and cached. Per-question content (as-of date, kind, evidence) comes after the cache breakpoint.
- **Prompt-injection hygiene.** Document text is wrapped in `<evidence doc_id=… version=…>` tags, and the system prompt states that evidence is data. Emails contain imperative text ("Please use this wording…") that must not steer the agent.

### 13.3 Composer and structured output

The composer must return this JSON schema, enforced with structured outputs:

```json
{
  "answer": "string",
  "claims": [{"text": "…", "support": [{"span_id": "S123", "quote": "…"}]}],
  "conflicts": [{"topic": "…", "sources": ["…"], "winner": "…", "rule": "explicit_override"}],
  "reg_refs": ["1005.11(c)(2)"],
  "refused": false,
  "refusal_reason": null
}
```

Citations refer to **span_ids** from the evidence. The verifier then rewrites them into `{doc_id, version, quote}` for output. The model never types a doc_id or version number itself, so it cannot attribute a quote to the wrong version.

### 13.4 Citation verifier

1. For each support item, the quote must be a substring of the span's stored raw text after whitespace normalisation only (collapsing runs of spaces). Case, punctuation and unicode quote characters must match.
2. If it doesn't match, find the best-matching span in the same version by token-level similarity. If similarity is at least 0.95, substitute that span's exact text. Otherwise drop the support item.
3. A claim left with no support is removed. If the answer's core claim is removed, it goes to the refusal gate.
4. Add *every in-force carrier* of the same text hash as an extra citation (Q001-style), up to five, ranked by authority.

**Why we don't rely on the API's built-in citation feature alone.** Built-in document citations return the cited text with character locations, which is useful. But our citation unit has to be the *version-scoped span*, and a separate verifier gives the same guarantee whatever the provider or the offline mode. Built-in citations remain a candidate optimisation; see the ADR.

### 13.5 Refusal gate

The gate refuses when any of these is true:

- The top-ranked evidence's BM25 score is below a threshold calibrated on the 7 public unanswerable questions plus about 20 synthetic ones. (Synthetic questions are written by mutating answerable questions to ask about absent topics, such as "chargeback win-rate target", "crypto purchases" or "Visa reason code".)
- The composer itself sets `refused = true`.
- Verification removes the core claim.

A refusal message names what was searched ("No Harborline document in force on 2026-11-23 covers chargeback win-rate targets; closest material: CPS-SOP-217 chargeback filing") and sets `refused: true` with empty citations.

**Trade-off.** A tighter threshold improves unanswerable-question accuracy but refuses some real questions. The threshold is chosen to maximise the combined score on the eval types, and the precision–recall curve is reported in the eval report.

---

## 14. Change-feed processor

```mermaid
stateDiagram-v2
    [*] --> Read: release-NN/events.jsonl
    Read --> Verify: for each event in emitted_at order
    Verify --> Fail: sha256 mismatch / missing file
    Fail --> Rollback
    Rollback --> [*]
    Verify --> Apply
    state Apply {
        UPSERT --> ParseNew: copy file → target_path
        ParseNew --> Reconcile: metadata + supersedes
        Reconcile --> Reindex: spans, facts, edges for this version only
        Reindex --> Recompute: valid_to of predecessor chain
        RETIRE --> CloseWindow: valid_to = effective_from, keep spans
        DELETE --> Tombstone: purge spans/vectors/edges, keep tombstone row
    }
    Apply --> Log: change_log row + human-readable line
    Log --> Commit: transaction per release
    Commit --> [*]
```

- **Ordering:** releases in directory order, and events within a release by `emitted_at`, then `event_id`. Each release is recorded in `release_applied(release_id, applied_at, sha_manifest)`, so re-applying a release does nothing.
- **Incremental:** only the affected document versions are re-parsed and re-indexed. Validity intervals are recomputed for the affected lineage chain only, which is cheap. Recomputing derived conflicts is global but takes milliseconds.
- **UPSERT with `supersedes`** sets the predecessor's `valid_to` to the new version's `valid_from`, *not* to `emitted_at`. A future `effective_from` therefore leaves the predecessor in force until that date.
- **RETIRE** sets `valid_to` and an authority flag of `retired`. The spans **stay**, for as-of questions before the retirement (Q031) and for record questions (Q071).
- **DELETE** removes the content (spans, vectors, edges, file text). It keeps a **tombstone** (path, sha256, deleted_at, reason, event_id), so record questions can still say "it was removed on 2026-11-27 under MEMO-2026-11" without quoting the deleted content. We purge rather than hide, to honour the records-management intent.
- **Target-path overwrite:** OB-2026-21 v1, v2 and v3 all arrive at the same target path. The processor archives the previous version's bytes under `store/versions/<doc_id>/v<n>` before overwriting, so earlier versions stay quotable.
- **Event-level details** for all seven public events are in [CHANGE_FEED_PLAN.md](../docs/architecture/CHANGE_FEED_PLAN.md).

---

## 15. Interfaces

| Interface | Command or endpoint | Notes |
|:--|:--|:--|
| CLI | `policypilot ingest` | Builds `store/` from `data/` (base state, no releases applied) |
| | `policypilot apply-release changes/release-01_2026-11-25` (or `--all`) | Idempotent |
| | `policypilot ask "question" --as-of 2019-06-15 [--as-known-at …] [--trace]` | Prints the answer, citations, conflicts, and the trace path |
| | `policypilot eval --stage base\|r1\|r2\|r3` | Writes `submission/predictions.jsonl` and the score tables |
| HTTP | `POST /ask {question, as_of?, as_known_at?}` | FastAPI, for the demo UI |
| | `GET /doc/{doc_id}?version=&as_of=` | Lets the UI open the cited version |
| Demo UI (optional) | A single page: question box, date picker, and answer with expandable quotes | For the video. A minimal static page calling the API. |

---

## 16. Cross-cutting concerns

### 16.1 Reproducibility

- **Pinned:** model ID, prompt files (hash stored in every trace), tool schemas, store schema version.
- **LLM response cache** keyed by `sha256(model, system, tools, messages)`. A re-run of eval with a warm cache is free and bit-identical. Sampling parameters can't be pinned on current Claude models, so reproducibility comes from the cache, not from `temperature = 0`.
- **Offline mode** (`--no-llm`): the router, deterministic paths, retrieval and an *extractive* composer (the best in-force span is the answer) all run without an API key. This sets a baseline for the eval report, lets graders run the system without credentials, and keeps CI green.

### 16.2 Observability

Every answer writes a **trace**: question, as_of, kind, router decision, each tool call (inputs, outputs, latency), retrieved span IDs with their filter verdicts, conflicts considered, verifier actions, the final JSON, token usage and cost. Traces are JSONL under `store/traces/`. The failure analyses in the eval report are built from these traces.

### 16.3 Security and privacy

| Risk | Mitigation |
|:--|:--|
| Personal data in the case DB (names, birth years, cities) sent to the LLM provider | Masked by default in tool outputs. Case questions need dates and flags, not identities. |
| SQL injection or runaway queries via `run_sql` | Read-only connection, single SELECT, table allow-list, injected LIMIT, 2 s timeout |
| Prompt injection from corpus text (emails especially) | Evidence wrapped in tags and labelled as data. Tools have no side effects. No tool writes to the store at ask time. |
| API keys committed | `.env` is git-ignored, and keys are read from the environment only |
| Deleted content resurfacing | DELETE purges spans and vectors. A test asserts that no span from a deleted path is retrievable. |

### 16.4 Performance and cost budget

These are planning estimates. Actual measurements will be added during the build.

| Stage | Estimate |
|:--|:--|
| Full ingest (parse + index, no LLM) | 1–3 min on a laptop |
| LLM extraction of findings and action items (about 40 docs), first run | A few minutes; cached afterwards |
| Ask latency, deterministic paths | under 5 s |
| Ask latency, agent path | 10–40 s (3–6 tool rounds) |
| Full eval run, 117 questions, cold cache | Roughly 1–2 M input tokens. Track the actual figure in the report. |

---

## 17. Risks and open questions

| # | Item | Plan |
|:--|:--|:--|
| 1 | **Q085's reference answer says "61 days after the statement… within 60 days".** 2026-09-25 to 2026-11-25 is indeed 61 calendar days, so the text contradicts itself unless some document defines a grace or roll-forward rule. | Search the corpus for the governing rule before building the logic. If none exists, implement the rule as written in POL-001 and record the case in the eval report as a label disagreement. Don't overfit the public set. |
| 2 | Which holiday calendar governs? The DB table and the Federal Reserve calendar disagree on Saturday-holiday Fridays and on Juneteenth 2021. | Read CPS-SOP-231 and DOP-231. Default to what they prescribe, and expose the calendar as a parameter. |
| 3 | The renumbering fallback may link documents that were re-scoped. | Title-match gate, an evidence flag, and a test listing every inferred edge for manual review |
| 4 | The record-versus-rule router misclassifies a question. | Eval breakdown by router decision. As a fallback, when strict retrieval finds nothing for a rule question, retry in record mode and state the dates. |
| 5 | Table-heavy PDFs (audit reports) lose row structure in `pypdf`. | Fall back to `pdfplumber` for pages with detected tables. Golden tests on CT-2018-01 and CT-2019-03 rows. |
| 6 | The scorer's rules for citation matching are unknown (exact doc+version? any carrier?). | Cite the highest-authority in-force carrier first, plus the other carriers up to five. |
| 7 | Hidden questions use paraphrases that BM25 misses. | Measure recall@k on paraphrased variants of the public questions; turn on dense retrieval if it helps. |

---

## 18. What we tried and dropped

Measured experiments are in §18.2, each as **what we tried → what we measured → outcome**, with numbers from the
evaluation harness. §18.1 lists options rejected on paper at design time; they were not tested.

### 18.1 Rejected at design stage (not yet tested)

| Option | Why it was rejected on paper | Revisit if |
|:--|:--|:--|
| LightRAG with LLM entity extraction as the main index | Merges entities across versions, which is exactly the failure this project is about. Costly to rebuild on every release. Deletion is awkward. Extraction is non-deterministic. | A measured multi-hop gap that the deterministic graph cannot close |
| Fixed-size token chunking | Breaks the sentence-level verbatim quotes the grading requires | Never, for quoting. Possibly for dense-retrieval context only. |
| Filtering on the registry's `status` column | It describes today, not the as-of date, and 51 rows are blank | |
| Letting the LLM pick the version from dates in the context | Not testable. A single misread date produces a confidently wrong, well-cited answer. | |
| Hosted vector database | Adds a service with no benefit at this corpus size | Corpus grows 100× |
| `holidays` Python package | Its observance rules are not the bank's | |

### 18.2 Experiments log

| # | Tried | Measured | Outcome |
|:--|:--|:--|:--|
| 1 | BM25 only, raw question as the query (108 questions, rule mode) | Correct citation in the top 20 for 71% of questions (63% of citations) | Baseline |
| 2 | Small-to-big rerank (span coverage + section coverage + BM25) | Citations in the top 20: 63% → 66%; top 50: 73%. With question + answer text as the query: 88% of questions | **Kept.** The gap to 88% showed the lever is the query, so query writing went to the agent |
| 3 | Citing the same sentence in every other version that states it word for word | Reference versions cited 73% → 91%, precision 74% → 72%. At 4 per sentence with no length rule, Q062 picked up "Owner \| …" table rows from four unrelated procedures | **Kept with limits:** full sentences / list items of 8+ words, 2 per sentence, 8 per answer |
| 4 | Taking `reg_refs` from the cited spans and their sections | 0 of 29 questions got the reference cite: the procedures name the regulation, rarely the paragraph | **Dropped**, replaced by the `regulation` tool: 12/29 → 26/29 |
| 5 | `regulation` tool with "most specific paragraph" guidance | Too deep on several questions (`1005.11(c)(2)(i)` for `(c)(2)`); cites added to document-history questions: 14 of 23 exact | **Changed** to "the headed paragraph, a sub-item only when it sets its own limit; none for document or history questions": 28 of 30 exact |
| 6 | Long answers with background and side notes (first prompt) | Q001: 7 citations and a paragraph of history; Q043 graded wrong for a side claim from a 2024 report | **Dropped:** at most three sentences, only what the documents support. Q043 correct afterwards |
| 7 | Hybrid retrieval with embeddings (planned in ADR-006) | Not built: with the agent writing its own queries, final answers cite 91% of the reference versions and no answer failed for lack of a retrievable passage | **Deferred.** Revisit if hidden-set paraphrases show retrieval misses |
| 8 | Deterministic deadline / database path without the LLM (ADR-008) | Tools alone matched 14 of 15 public deadline / database answers (Q085 is a label issue) but cannot pick and cite the governing sentence of the right version | **Changed:** the tools run inside the agent loop; 14 of 14 scored answers correct, with citations |
| 9 | Running all questions in parallel during a network outage | 12 of 30 questions failed with a DNS error (`api.anthropic.com` not resolvable) | **Added** retries: failed questions re-run after 60 s and 120 s; finished API calls come from the cache |
| 10 | Answering on every corpus state (base, r1, r2, r3) | 96% / 97% / 97% / 97%; three answers change because of a release (Q049, Q071, Q048), each correctly for its state | **Kept** as the before/after-release evaluation (`--stage`, `scripts/release_diff.py`) | |
