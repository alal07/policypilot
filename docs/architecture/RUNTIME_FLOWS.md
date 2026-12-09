# PolicyPilot — Runtime Flows

These sequence diagrams show how the components in `submission/ARCHITECTURE.md` work together. Each flow uses a real public question as its example. Participant names match the planned Python modules.

---

## 1. Base ingestion

```mermaid
sequenceDiagram
    autonumber
    participant CLI as cli ingest
    participant W as Walker
    participant AD as Format adapter
    participant MX as Metadata extractor
    participant RC as Reconciler
    participant LN as Lineage resolver
    participant VB as Validity builder
    participant SG as Segmenter
    participant IX as Indexer (FTS5, facts, edges)
    participant DB as store/policypilot.db

    CLI->>DB: BEGIN, create schema (version N)
    CLI->>W: walk data/corpus (skip ~$ lock files)
    loop each file (364)
        W->>AD: parse(path) by extension
        AD-->>W: blocks[] (raw text kept)
        W->>MX: control block, wiki .meta, email headers, path hints
        MX-->>RC: candidate fields per source
        RC->>RC: precedence (DATA_MODEL §4) + discrepancy log
        RC->>DB: INSERT doc_version (valid_to = NULL for now)
        W->>SG: blocks → sections → spans
        SG->>DB: INSERT section, span, span_fts
    end
    CLI->>LN: build chains: same doc_id, Replaces, page history, copy_of, renumbering fallback
    LN->>DB: INSERT edge (SUPERSEDES, REPLACES_ID, COPY_OF)
    CLI->>VB: per chain: valid_to = next.valid_from, text end dates
    VB->>DB: UPDATE doc_version.valid_to, valid_to_reason
    CLI->>IX: rule facts, MENTIONS_DOC, CITES_REG, LINKS_TO, OWNED_BY, OVERRIDES
    CLI->>IX: LLM extraction of findings and action items (cached)
    CLI->>DB: load regulations from versions_index.csv
    CLI->>DB: COMMIT, copy to policypilot.base.db
    CLI-->>CLI: report counts, discrepancies, unparsed files
```

**Failure handling.** A file that fails to parse is recorded in `ingest_error`. It does not abort the ingest. The CLI exits with a non-zero code only if more than 2% of files fail, so CI can catch regressions without one bad file blocking everything.

---

## 2. A rule question with a past as-of date (Q030)

*"What was the internal target for the provisional credit decision in June 2019?"* as of 2019-06-15.

```mermaid
sequenceDiagram
    autonumber
    actor U as Analyst
    participant RT as Router
    participant AG as Agent loop (LLM)
    participant SP as search_policy
    participant DB as Store
    participant CP as Composer
    participant VF as Verifier

    U->>RT: question, as_of=2019-06-15
    RT->>RT: type=as_of, kind=RULE (cached LLM call + keyword features)
    RT->>AG: system prompt + kind + as_of
    AG->>SP: search_policy("internal target provisional credit decision", as_of=2019-06-15, kind=RULE)
    SP->>DB: FTS5 MATCH … AND valid_from ≤ 2019-06-15 before valid_to
    DB-->>SP: DOP-211 v1 spans (CPS-SOP-211, MEMO-2021-08 excluded: not yet valid)
    SP->>DB: unfiltered pass, top 5 → labelled NOT_IN_FORCE
    SP-->>AG: in-force hits + not-in-force context (7th-day target, valid from 2021-09-01)
    AG->>CP: claims referencing span_ids
    CP->>VF: {answer, claims[span_id, quote]}
    VF->>DB: quote ⊂ span.raw_text?
    VF-->>U: "10th business day (DOP-211 v1)". Note: changed to the 7th from 2021-09-01.
```

The 2021 target appears in the answer only as a **note about what changed later**, clearly marked. It is never cited as the rule.

---

## 3. Conflict question (Q054)

*"CPS-SOP-230 says notices are mailed within 3 business days. Is that still how we send them?"*

```mermaid
sequenceDiagram
    autonumber
    participant AG as Agent loop
    participant DL as doc_lookup
    participant SP as search_policy
    participant G as Graph
    participant CR as Conflict resolver

    AG->>DL: doc_lookup("CPS-SOP-230", as_of=2026-11-23)
    DL-->>AG: v1 in force, incoming OVERRIDES edge from OB-2024-11 (valid from 2024-07-01)
    AG->>SP: search_policy("notice delivery method timing", as_of)
    SP->>G: expand via OVERRIDES / MENTIONS_DOC
    SP-->>AG: OB-2024-11 span "Effective July 1, 2024, … secure message … 1 business day", EML-012 span
    AG->>CR: rule facts with topic notice.delivery: {3 bd, mail} vs {1 bd, secure message}
    CR-->>AG: winner OB-2024-11, rule = explicit_override (ladder step 2), beats type rank
    AG-->>AG: compose: "No. OB-2024-11 overrides…, CPS-SOP-230 was never updated"
```

The answer has three parts: the current rule, the reason the procedure's text is out of date, and the rule from the authority ladder that decided it.

---

## 4. Deadline calculation, deterministic path (Q082)

*"Unauthorized debit card purchase reported in writing on Wednesday, November 25, 2026. By what date must Harborline either finish the investigation or provisionally credit?"*

```mermaid
sequenceDiagram
    autonumber
    participant RT as Router
    participant PX as Parameter extractor (LLM, structured)
    participant SP as search_policy
    participant BD as business_days
    participant CP as Composer

    RT->>PX: deadline_calc
    PX-->>RT: {start: 2026-11-25, claim: debit POS, regime: REG_E, ask: initial_period}
    RT->>SP: rule facts: provisional_credit / investigation initial period, in force at as_of
    SP-->>RT: 10 business days (POL-001 v4, CPS-SOP-205), qualifier=regulatory_limit
    RT->>BD: add(2026-11-25, 10, calendar=cps_sop_231)
    BD-->>RT: 2026-12-10, skipped: 11-26 Thanksgiving, 11-28/29, 12-05/06 weekends
    RT->>CP: facts + quote spans + skipped-days list
    CP-->>RT: "Thursday, December 10, 2026: 10 business days, skipping Thanksgiving…"
```

If the extractor can't find a start date or a regime, the question goes to the agent loop with a note. The deterministic path never guesses.

---

## 5. Database question, deterministic path (Q101)

*"Provisional credit on case HL-2025-000139 was posted 11 business days after the notice. Was that late?"*

```mermaid
sequenceDiagram
    autonumber
    participant RT as Router
    participant CD as case_db
    participant BD as business_days
    participant SP as search_policy
    participant CP as Composer

    RT->>CD: provisional_credit_timeliness("HL-2025-000139")
    CD-->>RT: notice_date, provisional_credit_date, new_account=1, point_of_sale, regulation
    RT->>BD: count(notice_date, pc_date)
    BD-->>RT: 11
    RT->>SP: rule facts at as_of = notice_date: initial period, qualifier=new_account
    SP-->>RT: 20 business days (POL-001 v4 span)
    RT->>CP: 11 ≤ 20 → timely, cite POL-001 v4
    CP-->>RT: "No. New account (within 30 days of first deposit), so the initial period is 20 business days."
```

**Which date picks the policy version.** The policy version is chosen at the case's **notice date**, not the question's as-of date. This is why Q094–Q098 (2021 cases) cite POL-001 **v2**. The question's as-of date only limits which case data counts as known.

---

## 6. Unanswerable question (Q072)

*"What chargeback win-rate target has Harborline set for 2027?"*

```mermaid
sequenceDiagram
    autonumber
    participant AG as Agent loop
    participant SP as search_policy
    participant RG as Refusal gate

    AG->>SP: "chargeback win rate target 2027"
    SP-->>AG: weak hits: CPS-SOP-217 filing deadline, metrics xlsx rows (no target)
    AG->>SP: reformulated: "chargeback recovery goal"
    SP-->>AG: no span with a target quantity on topic chargeback.win_rate
    AG->>RG: composer sets refused=true, names closest material
    RG->>RG: max BM25 below threshold AND no rule_fact on topic
    RG-->>AG: refused=true, citations=[]
```

The refusal names what was searched and the closest material that exists, so the analyst knows where the gap is.

---

## 7. Applying a change release (release 2)

```mermaid
sequenceDiagram
    autonumber
    participant CLI as cli apply-release
    participant RD as Release reader
    participant AP as Event applier
    participant ING as Ingest (single file)
    participant VB as Validity builder
    participant DB as Store

    CLI->>RD: changes/release-02_2026-11-27
    RD->>DB: release_applied? → no
    RD->>RD: sort events by emitted_at, event_id, verify sha256 of each file
    CLI->>DB: BEGIN
    RD->>AP: evt_r2_003 UPSERT OB-2026-21 v2 (supersedes v1)
    AP->>DB: archive v1 bytes → store/versions/OB-2026-21/v1
    AP->>ING: parse new file → doc_version, spans, facts, edges
    AP->>DB: is_correction=1 ("Correction:"), v1.known_to = emitted_at
    RD->>AP: evt_r2_005 UPSERT MEMO-2026-11 v1 (new doc)
    AP->>ING: parse, JUSTIFIED_BY links prepared
    RD->>AP: evt_r2_090 RETIRE WI-031
    AP->>DB: WI-031 v1.valid_to = 2026-11-27, lifecycle=retired (spans kept)
    RD->>AP: evt_r2_091 DELETE "Provisional Credit Procedure FINAL.docx"
    AP->>DB: delete spans/fts/edges for that path, INSERT tombstone
    AP->>VB: recompute affected chains (OB-2026-21, WI-031)
    AP->>DB: INSERT change_event rows with outcome
    CLI->>DB: INSERT release_applied, COMMIT
    CLI->>DB: snapshot → policypilot.r2.db
    CLI-->>CLI: append to submission/changes_applied.md
```

If any step raises an exception, the whole release rolls back, and the store stays at the previous release.

---

## 8. One agent turn on the Messages API (implementation sketch)

```text
messages = [user: question block + as_of + kind]
for step in range(MAX_STEPS = 8):
    resp = llm.create(model, system=[STATIC_SYSTEM (cached)], tools=TOOLS (static order), messages)
    if resp.stop_reason == "refusal":   -> PolicyPilot refusal with reason; stop
    if resp.stop_reason == "max_tokens": -> retry once with a higher limit, else stop
    append resp.content (full blocks, unchanged) as the assistant turn
    if resp.stop_reason != "tool_use": break
    run every tool_use block (in parallel where independent)
    append ONE user message holding all tool_result blocks (is_error=true for failures)
final = composer(messages)  -> JSON schema (structured output)
verified = verifier(final)  -> refusal gate -> prediction line + trace
```

**Details the loop must get right:**
- Append the **full** assistant content blocks, not just the text, so the conversation history stays valid.
- Never force a specific tool through `tool_choice`. Steer from the prompt instead.
- The cache key is the full request, so an identical re-run is served from `llm_cache`.
