# PolicyPilot — Change-Feed Plan

This is the **design-time** plan for each event in the three public releases. It lists what the processor should do and the check that proves it worked.

`submission/changes_applied.md` is a different document: it is the log the processor generates when it actually runs. Don't copy this plan into it. Generate the log, then compare it against this plan.

Base state is the corpus as shipped, with the snapshot date 2026-11-23. Releases are applied in order.

---

## Release 01 (2026-11-25)

| Event | Action | Planned handling | Verification (automated check) |
|:--|:--|:--|:--|
| `evt_r1_001` | UPSERT CPS-SOP-211 **v3**, effective_from **2026-12-01**, supersedes v2 | 1. Check sha256. 2. Archive the bytes now at the target path (v2) to `store/versions/CPS-SOP-211/v2`. 3. Parse v3. 4. v3 valid_from = 2026-12-01. 5. v2 valid_to = 2026-12-01 (**not** the emitted_at date). 6. Rule fact: `auto_pc.threshold = $500`. | As of 2026-11-26, the in-force version of CPS-SOP-211 is v2 and the threshold is $250 (Q048). As of 2026-12-02, it is v3 and $500 (Q049). v2's spans still quote exactly from the archived bytes. |
| `evt_r1_002` | UPSERT OB-2026-21 **v1** (new document), effective_from 2026-11-25 | Parse. valid_from = 2026-11-25. Rule fact `auto_pc.threshold = $500`, scope {debit, ATM, **QuickSend**}, `rule_effective = 2026-12-01`. `OVERRIDES` edge → CPS-SOP-211 starting 2026-12-01. | As of 2026-11-26 in default mode, the answer is still $250, because the bulletin's own rule date is Dec 1. In `--as-known-at 2026-11-25` mode, the scope includes QuickSend. |

**Expected answer changes after release 01:** Q048 and Q049 become answerable. Q002 ("internal target…", as of 2026-11-23) must **not** change, because v3 is not yet in force on that date. Check it.

---

## Release 02 (2026-11-27)

| Event | Action | Planned handling | Verification |
|:--|:--|:--|:--|
| `evt_r2_003` | UPSERT OB-2026-21 **v2**, supersedes v1, comment "Correction: QuickSend NOT eligible…; effective date restated as Nov 25" | Archive v1's bytes. Parse v2. `is_correction = 1`. v1 `known_to = 2026-11-27T14:30-05:00`. Rule-fact scope {debit, ATM}. `rule_effective` = **2026-11-25**, as stated in v2. | Default mode: QuickSend is not eligible on any date. The rule-effective date in this intermediate state is Nov 25, which release 03 later corrects. Q048's expected answer only holds after release 03; record this in the eval report as an intermediate state. |
| `evt_r2_005` | UPSERT MEMO-2026-11 v1 (new document) | Parse. Edges: `MENTIONS_DOC` → WI-031, DOP-211. Its spans become the `JUSTIFIED_BY` evidence for evt_r2_090 and evt_r2_091. | Record question Q071 returns MEMO-2026-11 with its reason, even with as_of 2026-11-23 (ADR-013). |
| `evt_r2_090` | RETIRE WI-031, effective 2026-11-27 | `valid_to = 2026-11-27`, `lifecycle_flag = retired`. **Spans kept.** Edge `RETIRES` from the event, `JUSTIFIED_BY` → MEMO-2026-11. | WI-031 is absent from rule-question results for as_of ≥ 2026-11-27, and **present** for as_of 2020-11-16 (Q031 still cites WI-031 v1). |
| `evt_r2_091` | DELETE shared-drive "Provisional Credit Procedure FINAL.docx" (no doc_id) | Find the version by `target_path`. Delete its spans, FTS rows, vectors and edges, including its `COPY_OF` edge → DOP-211 v2. Insert a tombstone with the reason. | No span from that path can be retrieved under any as-of date or mode. Q057 still answers "unofficial copy of DOP-211 v2, now removed", using the tombstone and MEMO-2026-11. |

**Event order inside release 02.** All four events share one `emitted_at`, so they are applied in `event_id` order: 003, 005, 090, 091. MEMO-2026-11 is applied before the RETIRE and DELETE events that it justifies. When the `JUSTIFIED_BY` edges are created, the memo already exists.

---

## Release 03 (2026-11-28)

| Event | Action | Planned handling | Verification |
|:--|:--|:--|:--|
| `evt_r3_004` | UPSERT OB-2026-21 **v3**, supersedes v2, comment "Correction to the correction: … effective December 1, 2026. Scope as in v2." | Archive v2's bytes. Parse v3. `is_correction = 1`. v2 `known_to` = emitted_at. `rule_effective` = **2026-12-01**. Scope {debit, ATM}. | Q048 (as of 11-26) gives $250, and the answer notes the Dec 1 change. Q049 (as of 12-02) gives $500 and cites CPS-SOP-211 v3 and OB-2026-21 v3. `--as-known-at 2026-11-27T15:00` reproduces v2's (wrong) Nov 25 date. |

---

## Cross-release checks (run after each release, in the test suite)

1. **Idempotency:** applying the same release twice leaves the store's checksum of all tables unchanged.
2. **No orphan spans:** every span's `version_id` exists, and no deleted path has spans.
3. **Interval sanity:** within each lineage chain, intervals don't overlap, and gaps are allowed only where `valid_to_reason` explains them.
4. **Before/after diff:** a diff of the per-question predictions between consecutive snapshots (`base → r1 → r2 → r3`) goes into the eval report. Every changed answer must be explained by an event. An unexplained change is a bug.
5. **sha256 tamper test:** flip one byte in a copy of a release file. The release must be rejected, and the store left unchanged.

## Template for the generated `submission/changes_applied.md`

```markdown
## release-02_2026-11-27  (applied 2026-12-09T10:41:03Z, 4 events, OK)

| event_id | action | doc | outcome | details |
|---|---|---|---|---|
| evt_r2_003 | UPSERT | OB-2026-21 v2 | applied | superseded v1 (known_to set); correction=yes; 14 spans, 2 rule facts; archived v1 → store/versions/OB-2026-21/v1 |
| evt_r2_090 | RETIRE | WI-031 v1 | applied | valid_to 2026-11-27; 38 spans retained for history; justified by MEMO-2026-11 |
| … | | | | |

Answers changed by this release: Q0xx (before → after), …
```
