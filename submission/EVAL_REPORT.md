# PolicyPilot · Evaluation report

**Headline (public set, 117 questions, corpus after release 3):** 97% answer score (109 correct, 7 partial,
0 wrong of 116 scored; Q085 excluded, see §7), all 7 unanswerable questions refused with no false refusals,
100% of quotes found word for word in the cited version, 91% of the reference document versions cited.
The submitted predictions are [`predictions.jsonl`](predictions.jsonl); mentor review graded all 117 correct.

| | |
|:--|:--|
| Model | Claude Opus 5.5 (`claude-opus-5-5`) for router, agent loop and judge; server-side refusal fallback on |
| Retrieval | SQLite FTS5 / BM25 over 52,169 sentence-level spans (after r3), date filter applied **before** ranking; no embeddings |
| Cost and speed | $0.067 per question on average (≈ $8 for all 117 with an empty cache); median 12.4 s, p90 18.7 s per question; median 3 tool calls |
| Reproduce | `python -m policypilot run [--stage …]`, `python scripts/score.py` on each run, then `python scripts/report_tables.py` prints every table below and `python scripts/release_diff.py` the per-question changes (see the [README](../README.md)) |

---

## 1. How answers are scored

The course provides reference answers but no grader, so [`scripts/score.py`](../scripts/score.py) implements the
[evaluation plan](../docs/architecture/EVAL_PLAN.md):

| Question type | Scoring |
|:--|:--|
| `deadline_calc`, `database` | Exact match on the key value: the date, or yes/no, extracted from both answers. No LLM |
| `unanswerable` | Must be refused (`refused: true`) and name no invented specifics |
| all other types | LLM judge (Claude Opus 5.5, fixed rubric in `score.py`, results cached): **correct** = every key fact of the reference present and nothing contradicting it; **partial** = main fact right, a secondary key fact missing; **incorrect** otherwise |

Score = 1 for correct, 0.5 for partial, 0 otherwise. Citations are scored without an LLM: quote validity (the quote is a
substring of a span of that exact document version), recall of the reference documents and document versions,
precision, and token overlap of the quotes. The judge's verdicts were spot-checked by hand
(`scripts/grader_sheet.py`); two judge errors found while reading answers are noted in §5.

---

## 2. Scores per question type, before and after each change release

The same agent answers the same 117 questions against four corpus states: the base corpus and the state after each
of the three change releases. The reference answers describe the final state, so a lower score on an earlier state is
expected exactly where a release changes the answer.

| Question type | n | base | after r1 | after r2 | after r3 |
|:--|--:|--:|--:|--:|--:|
| as_of | 14 | 89% | 96% | 93% | 96% |
| conflict | 7 | 93% | 93% | 93% | 93% |
| database | 7 | 100% | 100% | 100% | 100% |
| deadline_calc | 7 | 100% | 100% | 100% | 100% |
| decision_detail | 6 | 100% | 100% | 100% | 100% |
| document_detail | 30 | 100% | 100% | 100% | 100% |
| fact | 20 | 95% | 100% | 100% | 100% |
| multi_hop | 8 | 88% | 75% | 75% | 75% |
| report_detail | 10 | 95% | 95% | 95% | 95% |
| unanswerable | 7 | 100% | 100% | 100% | 100% |
| **All** | **116** | **96%** | **97%** | **97%** | **97%** |
| correct / partial / wrong | | 110 / 3 / 3 | 110 / 5 / 1 | 109 / 6 / 1 | 109 / 7 / 0 |

Other measures per state:

| | base | r1 | r2 | r3 |
|:--|--:|--:|--:|--:|
| Unanswerable refused (of 7) | 7 | 7 | 7 | 7 |
| Answerable questions refused | 1 (Q071) | 1 (Q071) | 0 | 0 |
| Regulation references: reference cite present (of 29) | 25 | 26 | 26 | 26 |
| Rule-type citations to a version not in force on `as_of` | 9 / 210 | 10 / 205 | 10 / 212 | 8 / 214 |

### Answers that changed because of a release

29 questions changed somewhere between states in wording, dates or cited documents. Normalising date formats and
checking which changes involve a document a release touched leaves three genuine release-driven changes; the rest is
run-to-run variation in phrasing or in which supporting documents get cited. (`scripts/release_diff.py`)

| Question | base | after r1 | after r2 | after r3 | Event responsible and expected behaviour |
|:--|:--|:--|:--|:--|:--|
| **Q049** threshold as of 2026-12-02 | $250 (v2) | **$500** (v3) | $500 | $500 | `evt_r1_001` adds CPS-SOP-211 v3, valid from 2026-12-01. Before r1 the $500 rule does not exist, so $250 is the right answer for that state |
| **Q071** which document retired WI-031 | "not found" | "not found" | **MEMO-2026-11** | MEMO-2026-11 | `evt_r2_005` adds the memo, `evt_r2_090` retires WI-031. Before r2 nothing retires it: refusing is correct for those states (the scorer counts it as a false refusal) |
| **Q048** threshold as of 2026-11-26 | $250 | $250, $500 from 2026-12-01 | **$500** | $250, $500 from 2026-12-01 | `evt_r2_003` publishes correction OB-2026-21 v2, which states the rule effective 2026-11-25; `evt_r3_004` corrects it again to 2026-12-01. The agent follows each correction (see failure 5) |

The change-feed log itself ([`changes_applied.md`](changes_applied.md)) and `scripts/check_changes.py` (37/37
checks) verify the store after each release: corrections hide the replaced version via `known_to`, retirements end
validity without deleting history, the deleted shared-drive copy leaves a tombstone, and re-applying a release changes nothing.

---

## 3. Citation quality (after r3)

| Measure | Value |
|:--|--:|
| Quotes found word for word in the cited document version | **100%** (every citation is re-checked in code; doc_id and version come from the index, never from the model) |
| Reference documents cited (document recall) | 91% |
| Reference document **versions** cited | 91% |
| Our citations that are in the reference (precision) | 72% |
| Quote token overlap with the reference quote (same document version) | 91% |
| Citations whose span the model invented or misquoted | 0 dropped, 0 replaced (1 invalid regulation cite dropped) |

Recall comes partly from **same-sentence expansion**: when the cited sentence appears word for word in another
document version in force on the date (procedures, memos and job aids repeat rules), that version is cited too
(max 2 per sentence, 8 in total, full sentences only). Without it, version recall is 73% at the same precision
(74%), so it stays on. Precision is lowest on `database` (27%) and `multi_hop` (43%), where the agent cites supporting
procedures the reference omits.

## 4. Refusals (after r3)

| | refused | answered |
|:--|--:|--:|
| **unanswerable** (7) | 7 | 0 |
| **answerable** (110) | 0 | 110 |

The unanswerable questions ask about products, vendors, targets or codes the corpus never mentions (Apple Card, a Visa
reason code, a 2027 win-rate target, mortgage disputes, commercial cards…). The agent refuses after 3–7 model turns of searching and says
what it did find instead of guessing. There is no score threshold: the decision is the model's, prompted to refuse
when the documents do not cover the question and never to fill gaps from general knowledge of Reg E/Z.

---

## 5. Five failures analysed

**1. An unsupported extra claim (Q043, run 1: wrong → fixed)**
- *Question:* how were provisional-credit and determination notices delivered in 2023?
- *Expected:* by mail within 3 business days. *Got:* that, plus "CPS-SOP-212 v1 also permitted secure-message delivery".
- *Trace:* three searches (`rule` mode at 2023-09-01, then `record` mode for delivery channels); the extra claim came
  from a 2024 QA report found in `record` mode, which describes a later channel.
- *Root cause:* composer: the prompt allowed side notes, and a fact from outside the as-of window slipped in.
- *Fix:* system prompt: "at most three sentences … state only what the documents support; no background or side notes".
- *Result:* correct in run 2 and in every state.

**2. Regulation references left empty (17 of 29 questions, run 1 → fixed)**
- *Expected:* `reg_refs` such as `1005.11(c)(2)`. *Got:* `[]` on most questions.
- *Root cause:* missing tool. The bank's procedures name the regulation but rarely the paragraph, so the model had
  nothing to copy the cite from; extracting cites from the cited spans found 0 of 29.
- *Fix:* `policypilot/tools/regulation.py` parses the eCFR text of Reg E and Reg Z (point-in-time versions) into
  paragraphs with canonical cites, (a)→(1)→(i)→(A)→(*1*), and a `regulation` tool lets the agent look the paragraph
  up; the verifier normalises cites and drops any that do not exist.
- *Result:* 12/29 → 26/29.

**3. Regulation cite one level too deep (Q010, Q088, Q098: open)**
- *Expected:* `1005.13`, `1005.11(d)(2)`, `1005.11(c)(2)`. *Got:* `1005.13(b)(1)`, `1005.11(d)(2)(ii)`, `1005.11(c)(2)(i)`.
- *Trace (Q010):* `regulation(section="1005.13", query="retain evidence of compliance two years")` returned the
  matching sub-paragraph, and the model cited it.
- *Root cause:* label convention vs. tool output: the references cite the paragraph that carries the rule's heading and
  go deeper only for a sub-item that sets its own limit; the tool ranks the most specific matching sub-paragraph first.
- *Fix attempted:* a general level rule in the tool description (headed paragraph unless the item sets a distinct limit).
  It fixed most cases (try 2: 14/23 exact → try 3: 28/30); these three remain. Not tuned further, to avoid fitting the public labels.

**4. Multi-part answers missing a secondary fact (multi_hop 75%: Q065, Q068, Q070, Q071; also Q155: partly fixed)**
- *Example (Q071):* the agent names MEMO-2026-11, its date and the reason (WI-031 cited the expired 2020 COVID
  exception), but refers only generically to "legacy shared-drive copies" instead of naming the removed copy of DOP-211 v2.
- *Trace:* `document_info(WI-031)` → `search("WI-031 retired", record)` → `read_section` of the memo; the memo's
  second action is in that section, so retrieval was not the problem.
- *Root cause:* composer: a three-sentence limit and a focus on the asked part ("which document and why") drop the second action.
- *Fix attempted:* "answer every part of the question with the documents' specifics (names, dates, numbers, causes)".
  Q165 went partial → correct; the multi_hop items above stay partial. Raising the length limit is the next lever.

**5. Following a correction that was later corrected again (Q048 after r2)**
- *Question:* auto-credit threshold as of 2026-11-26. *Expected (final state):* $250; $500 only from 2026-12-01.
- *Got after r2:* $500, citing OB-2026-21 v2.
- *Trace:* `search(threshold, rule, 2026-11-26)` → `document_info(OB-2026-21)` → search restricted to OB-2026-21.
  v2 is the correction published 2026-11-27 and states the rule effective 2026-11-25.
- *Root cause:* not a pipeline fault: on the r2 corpus the bank's own corrected bulletin says $500 applies from 11-25.
  Release 3's second correction (v3) moves it back to 12-01, and the r3 answer is $250 again. The change feed records
  each correction as a new version with `known_from` / `known_to`, so a question asked "as known on" a date gets that
  day's view.
- *Takeaway:* the answer is faithful to each state; the evaluation against final-state labels shows it as a regression.

**Judge errors seen while reading answers** (why the hand check matters): Q020 on the base corpus was marked wrong
because the judge called a real bulletin (OB-2024-11) "invented"; the same answer is marked correct on the other three
states. Q048 after r3 was marked partial for naming CPS-SOP-211 v2 as the source of the $250 rule, which v2 does state.

---

## 6. Development history (public set, corpus after r3)

| Run | Change | Answers | reg_refs | Cost |
|:--|:--|--:|--:|--:|
| Retrieval only | BM25 + rerank, raw question as query | correct citation in top 20 for 71% of questions | – | – |
| Agent, run 1 | router + tool loop + verifier | 97% (110 / 5 / 1) | 12 / 29 | $7.28 |
| Agent, run 2 | + `regulation` tool, reg_refs rule, "answer every part", "only what documents support" | 97% (109 / 7 / 0) | 26 / 29 | $5.90 (partly cached) |

**Tried and dropped, or deferred:**
- *Embeddings / hybrid retrieval:* planned in the architecture, deferred. With the raw question, BM25 finds a correct
  citation in the top 20 for 71% of questions; with a well-phrased query, 88%. The agent writes its own queries
  (median 3 searches), which closes most of that gap, and the final answers cite 91% of the reference versions.
  Vectors would add a model download, an index and a second ranking path for little measured gain.
- *Citing every same-sentence copy:* dropped in favour of a cap (2 per sentence, 8 in total) and full sentences only;
  uncapped, Q062 picked up "Owner | …" table rows from four unrelated procedures.
- *Taking reg_refs from the cited spans:* 0 of 29, replaced by the regulation tool (failure 2).
- *Forcing the final tool call (`tool_choice`):* not available with Claude Opus 5.5; replaced by strict tool schemas and
  a one-time "call submit_answer" nudge on the last turn.

---

## 7. Label issues and limits

- **Q085:** the reference says a notice 61 days after the statement is "within 60 days". The policy, the regulation
  (1005.11(b)(1)(i)) and the case database's `timely_notice` flag (agrees with our calculator on all 7,865 cases) all
  say day 60 is the last timely day. Excluded from the score rather than special-cased.
- **The judge is Claude grading Claude.** Exact-match types (deadline, database, unanswerable) do not depend on it; the
  rest does, and §5 shows it is not error-free.
- **Public set only.** No code path branches on a question ID or text; the hidden set is answered by the same command
  (`python -m policypilot run --questions <file>`).
- **Run-to-run variation:** about a quarter of answers change wording or supporting citations between runs; grades
  moved on 5 of 116 questions between run 1 and run 2.
