# PolicyPilot — Architecture Decision Records

Each record follows the same shape: **Context → Options → Decision → Consequences → Revisit if**. A status of *Proposed* means the decision has not been validated by the eval yet. Change the status to *Accepted* or *Superseded* as evidence comes in, and record what changed. Don't silently edit a decision.

| ADR | Title | Status |
|:--|:--|:--|
| 001 | [Documents are the source of truth; the registry is evidence](#adr-001-documents-are-the-source-of-truth-the-registry-is-evidence) | Proposed |
| 002 | [Validity intervals computed at ingest](#adr-002-validity-intervals-computed-at-ingest) | Proposed |
| 003 | [Single SQLite store](#adr-003-single-sqlite-store) | Proposed |
| 004 | [Small-to-big span segmentation](#adr-004-small-to-big-span-segmentation) | Proposed |
| 005 | [Deterministic knowledge graph instead of LightRAG extraction](#adr-005-deterministic-knowledge-graph-instead-of-lightrag-extraction) | Proposed |
| 006 | [BM25-first hybrid retrieval](#adr-006-bm25-first-hybrid-retrieval) | Proposed |
| 007 | [Filter before rank](#adr-007-filter-before-rank) | Proposed |
| 008 | [Router with deterministic paths](#adr-008-router-with-deterministic-paths) | Proposed |
| 009 | [Self-hosted agent loop on the Messages API](#adr-009-self-hosted-agent-loop-on-the-messages-api) | Proposed |
| 010 | [LLM provider and model tiering](#adr-010-llm-provider-and-model-tiering) | Proposed |
| 011 | [Cite by span ID, verify every quote](#adr-011-cite-by-span-id-verify-every-quote) | Proposed |
| 012 | [Bitemporal model with retroactive corrections](#adr-012-bitemporal-model-with-retroactive-corrections) | Proposed |
| 013 | [Rule questions versus record questions](#adr-013-rule-questions-versus-record-questions) | Proposed |
| 014 | [Authority ladder with explicit overrides before type rank](#adr-014-authority-ladder-with-explicit-overrides-before-type-rank) | Proposed |
| 015 | [Change feed: one transaction per release, time-scoped RETIRE, purging DELETE](#adr-015-change-feed-one-transaction-per-release-time-scoped-retire-purging-delete) | Proposed |
| 016 | [Holiday calendar as an explicit, cited parameter](#adr-016-holiday-calendar-as-an-explicit-cited-parameter) | Proposed |

---

## ADR-001: Documents are the source of truth; the registry is evidence

**Context.** `dms_export.csv` has 365 rows. 51 have no status, 71 have no effective date, 29 have no doc_id and 44 have no version. It does not record renumbering (DOP-211 → CPS-SOP-211). The data guide says outright that the documents themselves are the source of truth.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Trust the registry, and fill blanks from the documents | Simple; the registry is already tabular | Propagates the registry's errors silently, and loses the `Replaces` links |
| B. Trust the documents, and fill blanks from the registry | Matches the brief; catches errors | Needs a per-format control-block extractor |
| C. Majority vote across sources | Symmetric | Wrong model: sources are not equally reliable |

**Decision: B**, with a fixed precedence order (in-document control block > change event > registry > path convention > inference). Every disagreement is logged to `metadata_discrepancy`.

**Consequences.** Six extractors are needed, one per format family. The discrepancy log becomes a deliverable in its own right: it quantifies "useful, but not always right". Answers can carry a note such as "registry lists this as active; document control says superseded".

**Revisit if** a release event contradicts an in-document field. Change events come from the systems of record at a later time, so per-field precedence may need to favour the event.

---

## ADR-002: Validity intervals computed at ingest

**Context.** Every question has a date. A document's status is frozen at issue (in-document) or describes today (registry), so neither tells you whether it applied on the as-of date.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Filter on `status = active` | Trivial | Wrong for every past date. Fails Q030, Q031 and Q033. |
| B. Give the LLM all versions with their dates and let it pick | No ingest logic | Untestable. One misread date gives a confidently wrong answer that looks well cited. |
| C. Compute `[valid_from, valid_to)` per version at ingest, and filter in SQL | Deterministic, unit-testable, explainable | Needs lineage (ADR-001), end dates from text, and event handling |

**Decision: C.** `valid_to` is the earliest of: the next version in the lineage, an end date stated in the text, a RETIRE event, or a DELETE event.

**Consequences.** Lineage must be right, or intervals are wrong. That makes lineage tests (DOP-211 → CPS-SOP-211, wiki page history) high priority. The extractor for end dates written in text ("until June 30, 2021") needs its own pattern tests.

**Revisit if** overlapping versions of the same document are found, meaning two versions both claiming to be in force. If that happens, add an explicit overlap resolution rule.

---

## ADR-003: Single SQLite store

**Context.** The store needs: versioned document metadata, about 30k spans with full-text search, a graph of about 10–20k edges, rule facts, regulation versions, a change log, and an LLM cache. Releases must apply atomically. Graders must be able to reproduce it.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. SQLite (FTS5) + JSON/npz vectors sidecar + networkx in memory | One file, no server, transactional, already used by the case DB | No native vector index (brute-force cosine over about 30k × 384 floats is still under 50 ms) |
| B. Postgres + pgvector + Apache AGE | One server covering everything; scales | Graders must run Postgres; heavier setup |
| C. Neo4j for the graph + Chroma/Qdrant for vectors + files for documents | Specialised tools | Three stores with no shared transaction; a release can half-apply |
| D. LightRAG's default storage | Comes with the framework | Ties the data model to the framework's entity model (see ADR-005) |

**Decision: A.**

**Consequences.** Graph traversal uses recursive CTEs, or an in-memory networkx copy built at startup (milliseconds). Vector search is brute force. The whole system state is one file that can be copied before and after each release for the eval report. Snapshots are `store/policypilot.base.db`, `.r1.db`, `.r2.db` and `.r3.db`.

**Revisit if** the corpus grows past about 1M spans, or the service needs concurrent writers.

---

## ADR-004: Small-to-big span segmentation

**Context.** Reference quotes are single sentences or single table rows. The LLM needs surrounding context to interpret them. For example, the COVID memo's "Until June 30, 2021, …" sets a time limit on a rule that appears later in the paragraph.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Fixed 512-token windows with overlap | Standard | Cuts sentences in half; neighbouring text makes verbatim copying unreliable |
| B. Sentence-only | Perfect quotability | Loses context; ranking on very short texts is noisy |
| C. Score sentence spans, expand to the parent section for context | Quotable and contextual | Two levels to maintain |
| D. Section-only, quote by substring | Simple | The model's "quote" can span across sentences or paraphrase |

**Decision: C.** Spans are sentences, list items or table rows. Sections are heading-bounded and capped at about 400 tokens.

**Consequences.** We need a sentence splitter that is aware of legal abbreviations (`1005.11(c)(2)(i)`, `U.S.`, `$5,000.00`), backed by a golden test set of tricky sentences. Table rows are kept whole with `|` separators, because the reference quotes for CCC minutes and audit tables are whole rows.

---

## ADR-005: Deterministic knowledge graph instead of LightRAG extraction

**Context.** The brief suggests LightRAG as a starting point. The graph has to link documents, versions, sections, regulations, deadlines, roles and systems, and support multi-hop questions (audit → memo → procedure).

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. LightRAG: LLM entity and relation extraction over chunks | Fast to start; finds relations nobody planned for | Entities merge **across versions** ("Provisional Credit procedure" becomes one node), which is the exact failure this project exists to avoid. Non-deterministic; rebuild cost on every release; deletion needs the graph rebuilt. Edges are not inherently citable. |
| B. Deterministic graph from metadata, lineage, hyperlinks and regex references, plus targeted LLM extraction for findings and action items | Version-aware by construction, reproducible, every edge has evidence | Only finds relations we designed for; more code |
| C. A over B (a hybrid where LightRAG adds edges on top) | Coverage | Two sources of truth; hard to explain conflicts |

**Decision: B.** LLM extraction is limited to audit findings (owner, due date, remediating document) and committee action items (assignee, due date). Those tables vary too much in layout for regex. Each extracted edge stores its source span_id, so it is citable.

**Consequences.** Node and edge types are fixed in `DATA_MODEL.md §3`. New relation types need code. The architecture write-up should say plainly that LightRAG was considered and why it wasn't used, since the brief recommends it.

**Revisit if** multi-hop recall on hidden-style questions is low *and* the missing links are relations that B cannot express.

---

## ADR-006: BM25-first hybrid retrieval

**Context.** Questions reuse the corpus's own domain vocabulary. Many candidate spans are verbatim duplicates across documents. Deciding between them is a question of time and authority, not meaning. No embedding model is installed locally today.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Dense only | Handles paraphrase | Weak on exact IDs ("CPS-SOP-230", "HL-2021-005253", "1005.11(c)") and numbers. Needs a model download or an API. |
| B. BM25 only (FTS5) | Exact terms, zero dependencies, fast | Misses paraphrase ("money back temporarily" → "provisional credit") |
| C. BM25 + dense, fused by RRF | Best of both | More moving parts |

**Decision: B now, with C behind a flag.** A small synonym map (about 60 entries, such as "temporary credit" → "provisional credit" and "chargeback" → "network dispute") closes the most common paraphrase gaps. Dense retrieval is turned on only if a paraphrase test set shows a recall@10 gain of at least 5 points.

**Consequences.** The eval report includes recall@k for both configurations. The dense model is chosen then: a local small embedding model keeps the system offline-capable, and an embedding API adds a key and a network dependency.

---

## ADR-007: Filter before rank

**Context.** Old versions of a rule are usually *more* similar to the question than new ones, because they have the same wording and were linked from more places.

**Decision.** The temporal filter (for rule questions) is a SQL predicate inside the candidate query, not a post-filter on a top-k list.

**Options rejected.** Post-filtering top-k: if 20 superseded versions outrank the in-force one, the in-force one never makes the list. Boosting instead of filtering: the in-force version can still lose.

**Consequences.** Superseded versions are excluded from rule questions. To build **conflict answers**, the retriever runs a second, unfiltered pass over the same query, limited to 5 hits. Those hits are labelled "not in force" and given to the conflict resolver, never cited as the rule itself.

---

## ADR-008: Router with deterministic paths

**Context.** `deadline_calc` and `database` questions have exactly computable answers. An LLM doing date arithmetic is a liability.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. One agent, tools available | Uniform | The model may skip the tool, or misread its output; harder to test |
| B. Router → deterministic pipelines for fixed-shape questions; agent for everything else | Exact, cheap, testable | Router errors send questions down the wrong path |

**Decision: B.** The deterministic paths still use the LLM to *extract parameters* (dates, case ID, claim type) and to *write* the explanation, but never to compute. If extraction fails, the question goes to the agent.

**Consequences.** Router accuracy is reported per question type in the eval.

---

## ADR-009: Self-hosted agent loop on the Messages API

**Context.** The agent's tools read a 150 MB local SQLite case DB and the local store. Graders run the project from the repo. The corpus is internal bank material (even if fictional), and the case DB holds personal data.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Manual loop on the Messages API (`while stop_reason == "tool_use"`) | Full control: router, budgets, verifier and cache all fit naturally. No beta dependency. | We own the loop code (about 150 lines) |
| B. SDK tool runner helper | Less loop code; per-turn hooks | Beta surface. The response cache and step budget have to fit its hooks. |
| C. Hosted managed-agent service | No harness to host | Tools need local data, so we'd have to upload or tunnel it. Session runtime is billed. Graders would need the same setup. Reproducibility is harder. |
| D. Framework (LangGraph, LlamaIndex agents) | Batteries included | Another abstraction between us and exact tool and citation control |

**Decision: A.** Keep B as a candidate refactor if the loop grows.

**Consequences.** We write retry and budget handling ourselves (the SDK already retries on transient errors). Tool results must all go back in a **single** user message when the model makes parallel calls.

---

## ADR-010: LLM provider and model tiering

**Context.** The loop needs strong tool use, long-context reading of evidence, and reliable structured output. Cost matters less than correctness at 117 + hidden questions. Some graders may have no API key.

**Decision**

| Role | Model | Settings |
|:--|:--|:--|
| Agent loop, composer, conflict explanation | `claude-opus-5-5` | Adaptive thinking (always on for this model), effort `high`, streaming for long outputs |
| Router, parameter extraction, findings/action-item extraction | `claude-opus-5-5` at effort `low` by default. Try `claude-haiku-5-5` only if measured to hold quality. | Structured output |
| Offline mode (`--no-llm`) | None | Rule-based router, deterministic paths, extractive composer |

**Points that constrain the implementation:**

- On the current Opus model, forced `tool_choice` (`any` or a named tool) is rejected. Use `auto` plus prompt instructions, `strict: true` tool schemas, and structured outputs for the final JSON.
- Sampling parameters can't be set, so reproducibility comes from the **response cache** keyed on the full request hash. It doesn't come from `temperature = 0`.
- Handle `stop_reason == "refusal"` explicitly. Map it to a PolicyPilot refusal with a clear reason, never to an empty answer.
- The static system prompt and tool list go first and are cached. Per-question content goes after the cache breakpoint.

**Options rejected.** Locking the system to one provider: the LLM sits behind a small `LLMClient` interface (`complete(messages, tools, schema)`), so the offline composer and tests can stand in for it. Defaulting to a smaller model for cost: run the eval at both tiers before deciding.

**Revisit if** cost per eval run becomes a constraint. Lower the effort first, and change the model second.

---

## ADR-011: Cite by span ID, verify every quote

**Context.** "`quote` must appear word for word in the cited version." LLMs normalise quotes, fix typos, and swap version numbers.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Model writes doc_id, version and quote; trust it | Simple | Misattributed versions and paraphrased quotes |
| B. Model writes doc_id, version and quote; we verify by substring | Catches errors | The model can still put a *correct* quote on the *wrong* version, if the text is identical across versions |
| C. Model references span IDs from the evidence; we render doc_id, version and quote from the store, then verify | The version is always right by construction. Quotes are exact or dropped. | Prompt must teach span IDs; the evidence format gets slightly longer |
| D. Provider-native document citations | Built-in character offsets | Citation unit = document block, not our version-scoped span. Provider-specific. Doesn't cover offline mode. |

**Decision: C**, with B's substring check as a second line of defence.

**Consequences.** Identical sentences in several versions share a text hash. The renderer chooses which carriers to cite: the in-force versions at the as-of date, ranked by authority, at most five.

---

## ADR-012: Bitemporal model with retroactive corrections

**Context.** OB-2026-21 v2 ("Correction") restated the rule date wrongly, and v3 corrected that again. CPS-SOP-211 v3 was published on Nov 25 to take effect on Dec 1.

**Options**

| Option | Pros | Cons |
|:--|:--|:--|
| A. Valid time only, every version prospective | Simple | As of Nov 27, the system would assert v2's wrong date |
| B. Valid time + knowledge time; corrections replace predecessors retroactively in the default "known as of now" mode | Gives the bank's current best understanding of any date. Can still reproduce "what was known then". | Correction detection is heuristic |
| C. Always answer "as known at as_of" | Faithful to what the analyst saw | Repeats errors the bank already corrected |

**Decision: B.** The default is "valid at as_of, known as of now". The `--as-known-at` flag gives C.

**Consequences.** `doc_version` carries `known_from`, `known_to` and `is_correction` fields with evidence. Detection is a heuristic over the event comment and body ("Correction", "restated", "in error"), with a YAML override file. Answers mention when the version they cite corrected an earlier one.

---

## ADR-013: Rule questions versus record questions

**Context.** Q071 has as_of 2026-11-23 but asks about a memo dated 2026-11-27. Report and decision questions ask about historic records whose rules are long superseded.

**Decision.** The router labels each question as either a **rule** question or a **record** question. Rule questions get the strict validity filter. Record questions search the full record, and the answer states dates explicitly.

**Options rejected.**
- Always filter: Q071 and similar questions become unanswerable.
- Never filter: Q030, Q031 and Q048 come out wrong.
- Let the agent decide per search call: harder to audit. Kept as a fallback, so a rule question with no strict hits can retry in record mode with a visible note.

**Consequences.** The router's rule/record accuracy is a reported metric. A wrong label is the most likely cause of temporal errors, so failure analysis starts there.

---

## ADR-014: Authority ladder with explicit overrides before type rank

**Context.** In Q054 and Q065, a bulletin (OB-2024-11) beats a procedure (CPS-SOP-230). Ranking by document type alone would pick the procedure.

**Decision.** The ladder, in order:
1. The regulation is the floor.
2. In force beats not in force.
3. An **explicit override** beats its target.
4. The official repository beats unofficial copies.
5. Type rank.
6. Specific scope beats general.
7. Later valid_from wins.
8. Otherwise, report the conflict without picking.

Full table: `ARCHITECTURE.md §8`.

**Consequences.** "Override" edges need explicit detection: phrases like "supersedes … CPS-SOP-230", "notwithstanding", "effective [date] … must be sent" combined with a doc_id mention. Every conflict answer names the rule that decided it.

**Revisit if** the hidden questions show a type of conflict this order resolves wrongly. Add the case as a test before changing the order.

---

## ADR-015: Change feed: one transaction per release, time-scoped RETIRE, purging DELETE

**Context.** Releases mix UPSERT (some with a future `effective_from`), RETIRE ("remove from search; keep for history") and DELETE ("removed by Records Management").

**Decision**
- **Unit of atomicity:** one release. Events apply in `emitted_at` order, then `event_id`.
- **sha256** is checked before anything is written. A mismatch aborts the release.
- **UPSERT:** archive the bytes already at `target_path` (so earlier versions stay quotable), parse the new file, and set the predecessor's `valid_to = new.valid_from`. A future date leaves the predecessor in force until then.
- **RETIRE:** set `valid_to = effective_from`. Spans are kept for earlier as-of dates and for record questions.
- **DELETE:** purge spans, vectors and edges. Keep a tombstone row.
- **Idempotent:** `release_applied` records each release with a manifest hash, so re-applying is a no-op.

**Options rejected.** Rebuilding the whole store per release: simple but slow, and it hides whether the system is really incremental, which the brief tests. Applying RETIRE as a DELETE: breaks Q031, where WI-031 is cited for 2020. Applying DELETE as a soft hide: keeps content the bank intended to remove.

---

## ADR-016: Holiday calendar as an explicit, cited parameter

**Context.** Three calendar sources disagree:
- The case DB's `holidays` table includes Friday "observed" days for Saturday holidays, such as 2026-07-03 and Juneteenth 2021-06-18.
- `data/real/calendar` marks those days `federal_reserve_closed = False`.
- The shared drive has its own xlsx calendar.

The bank's procedure (CPS-SOP-231 / DOP-231) is the stated authority.

**Decision.** `business_days(…, calendar=…)` takes the calendar explicitly. The default is the list that CPS-SOP-231 prescribes, extracted from the procedure and cross-checked against the xlsx. Answers name the calendar and list the holidays they skipped.

**Consequences.** Unit tests pin every disagreeing date and the expected result under each calendar. If the public eval answers imply a different calendar than the procedure, record that as a finding rather than quietly switching.
