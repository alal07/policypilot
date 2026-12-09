# PolicyPilot — Evaluation Plan

The evaluation harness serves two purposes. It **guides development**: every design decision marked *Proposed* in DECISIONS.md is accepted or reversed based on these numbers. It also **produces the evaluation report** the submission requires (`submission/EVAL_REPORT.md`).

The brief warns: *"Build for the problem, not for the 117 public questions."* Every rule below is designed so the system can't quietly overfit the public set.

---

## 1. Inputs and stages

| Stage | Store snapshot | Questions scored |
|:--|:--|:--|
| `base` | Corpus as shipped | All 117 (change_feed questions are expected to fail or refuse) |
| `r1` | + release 01 | All 117 |
| `r2` | + release 02 | All 117 |
| `r3` | + release 03 | All 117. This is the **headline** score and produces `submission/predictions.jsonl`. |

Each stage is run in two modes: **offline** (`--no-llm`, the extractive baseline) and **full**. Offline is the floor the system must never drop below.

---

## 2. Metrics

### 2.1 Answer correctness (35% of the grade)

| Question type | Primary check | How it is scored |
|:--|:--|:--|
| `deadline_calc`, `database` | The key value: a date, a yes/no, or a count | **Exact match** on the extracted value (date parsed to ISO; Yes/No parsed from the first clause), plus an LLM judge for the explanation |
| `as_of`, `fact`, `document_detail`, `report_detail`, `decision_detail`, `multi_hop` | Every key fact in the reference answer is present, and nothing contradicts it | An LLM judge with a fixed rubric: **correct**, **partially correct** (a key fact is missing), **incorrect** (wrong or contradicting), each with a one-line reason. Plus a cheap check: every number, date and $ amount in the reference appears in the prediction. |
| `conflict` | Right verdict (Yes/No), right winning source, right reason | Rubric with three items, each worth ⅓ |
| `unanswerable` | `refused = true` and no invented facts | Exact match on `refused`, plus a judge check that the answer contains no invented specifics |

**Judge hygiene:**
- The judge prompt sees the question, the reference answer and the prediction. It does **not** see citations, which are scored separately.
- The judge runs at a fixed effort with cached responses.
- Agreement is checked by hand-labelling 30 random items. Report the judge's agreement with the hand labels. If agreement is below 85%, fix the rubric before trusting any numbers.

### 2.2 Citation quality (15%)

| Metric | Definition |
|:--|:--|
| **Quote validity** | Share of cited quotes that are exact substrings of the cited doc_id and version. **Target: 100%.** Anything less is a verifier bug. |
| **Document recall** | Share of reference (doc_id) pairs that appear among the predicted citations |
| **Version accuracy** | For matched doc_ids, the share where the version is also correct |
| **Quote overlap** | Token-level F1 between the predicted and reference quote for each matched pair |
| **Citation precision** | Share of predicted citations that support a claim in the answer, by judge (catches padding) |

### 2.3 Dates, versions and change feed (20%)

- Accuracy on the `as_of` type and on all questions whose as_of differs from the snapshot (21 questions)
- Accuracy on the `requires: change_feed` questions (Q048, Q049, Q071) at each stage
- **Temporal leakage rate:** the share of rule-question answers that cite a version **not in force** at the as_of date as the rule. Computed automatically from the store, with no judge. **Target: 0.**
- Router accuracy: rule versus record classification, and deterministic-path routing

### 2.4 Refusal quality

|  | Should refuse | Should answer |
|:--|:--|:--|
| **Refused** | True refusal ✔ | **False refusal** (hurts helpfulness) |
| **Answered** | **Hallucination** (the worst outcome) | ✔ |

Report the counts. Then sweep the refusal-gate threshold and plot hallucination rate against false-refusal rate. Choose the threshold on the **development split** only (§4).

### 2.5 Retrieval diagnostics (not graded, but this is how failures get fixed)

- Recall@k of the reference spans before composition, for k = 5, 10 and 20. This separates "retrieval missed it" from "the composer ignored it".
- Rank of the first in-force reference span

### 2.6 Cost and latency

Tokens in and out, cache-read tokens, total cost, and p50/p95 latency per question type.

---

## 3. Report tables (shape of `EVAL_REPORT.md`)

```text
Table 1 — Answer accuracy by type and stage (full mode)
| qtype | n | base | r1 | r2 | r3 | offline r3 |

Table 2 — Citation metrics at r3
| quote validity | doc recall | version acc | quote F1 | precision |

Table 3 — Change-feed questions across stages
| id | base | r1 | r2 | r3 | expected behaviour |

Table 4 — Refusal confusion matrix + threshold curve

Table 5 — Answers that changed between stages, each mapped to the event that changed it

Section — 5 analysed failures (required): question, expected, got, trace excerpt,
          root cause (retrieval / temporal filter / router / composer / verifier / label),
          fix attempted, result
```

---

## 4. Guarding against overfitting

1. **Development/held-out split.** Split the 117 questions, stratified by type, into a **dev** set (about 80) used for tuning and a **held-out** set (about 37) touched only for reporting. Both numbers go in the report, and a large gap between them is itself a finding.
2. **Synthetic hidden-style questions.** For each type, write 3–5 new questions from documents that are **not** cited by any public question. For example, an as-of question about DOP-213 reversal timing in 2018, or a conflict question about FAQ-QS versus POL-002. Hand-write their reference answers from the documents. These estimate hidden-set performance.
3. **No question-ID logic.** No code path may branch on a question ID or on exact question text. A test greps the source tree for `Q\d{3}` outside `eval/` and `tests/`.
4. **Paraphrase set.** Rewrite 20 public questions in an analyst's casual phrasing to measure the retrieval recall drop (this feeds ADR-006).

---

## 5. Known label issues to watch

| Question | Issue | Handling |
|:--|:--|:--|
| Q085 | The reference says "Yes — it is 61 days after the statement was sent, within 60 days." Those statements contradict each other unless a document defines a grace or roll-forward rule. | Investigate the documents. If no rule supports the reference, report it as a label disagreement. Don't special-case it. |
| Mixed `reg_refs` formats | `"1005.11(c)(2)"` versus `"12 CFR 1005.11(c)(2)"` | Normalise both sides before comparing |
| Answers with en dashes | The reference text shows encoding artefacts (`�`) where an em dash should be | The judge compares meaning, not characters |

---

## 6. Test strategy

| Layer | Examples | Runs |
|:--|:--|:--|
| **Unit** | Business days: Q082 → 2026-12-10, Q098 count = 5, calendar disagreements (2026-07-03, 2021-06-18). Validity builder on the DOP-211 → CPS-SOP-211 chain. Precedence rules. Citation normaliser. Sentence splitter golden set. SQL guard rejects `DELETE`, `ATTACH` and multiple statements. | Every commit, under 10 s, no network, no LLM |
| **Adapter golden tests** | One fixture per format: the expected control-block fields and three exact spans each. Covers quoted-printable decoding of EML-006, table rows from CCC-MIN-2019-02 and CT-2018-01, and wiki `.meta` plus page history. | Every commit |
| **Store invariants** | No overlapping intervals; no orphan spans; every DELETE path has 0 spans; every in-force version is reachable in its lineage chain | After ingest and after each release |
| **Change-feed** | Every row of the verification column in CHANGE_FEED_PLAN.md, plus idempotency and the tamper test | Every commit (uses a temp copy of the store) |
| **Offline end-to-end** | `--no-llm` eval at stage r3 must reach at least the recorded baseline on deadline_calc, database and unanswerable | Every commit |
| **Full eval** | §1 stages, full mode | On demand and before submission (costs tokens) |
