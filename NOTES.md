# NOTES: where I left off

_Last updated: 2026-12-14. The ingestion phase is built and tested._

## 1. Resume on the MacBook (one-time setup)

```bash
xcode-select --install                 # if git is not installed yet
brew install git uv                    # Homebrew from https://brew.sh
git clone https://github.com/alal07/policypilot.git
cd policypilot
git config user.email "45166969+alal07@users.noreply.github.com"   # keep email private
./scripts/get_data.sh                  # fetches course data (data/, changes/, eval/) — git-ignored
uv venv --python 3.12 .venv && uv pip install -r requirements.txt
.venv/bin/python -m policypilot.ingest  # builds store/ (first run ~5 min incl. OCR of 7 scanned PDFs)
.venv/bin/python -m policypilot.index   # builds store/policypilot.sqlite (~15 s)
.venv/bin/python -m policypilot.changes # applies releases 01-03, snapshots + index per state (~45 s)
.venv/bin/python scripts/check_changes.py
.venv/bin/python scripts/check_tools.py # business-day + case-DB tools vs the 15 deadline/database questions
.venv/bin/python -m pytest -q tests     # 61 tests
```

Then start Claude Code **inside the `policypilot` folder**. It reads `CLAUDE.md` automatically. Paste this as the first message:

> I'm resuming PolicyPilot on a new machine. Read CLAUDE.md, NOTES.md, submission/ARCHITECTURE.md and docs/architecture/DECISIONS.md. Summarise where I left off, then continue the guided approach: ask me questions that lead me through implementing it, starting with the open questions in NOTES.md §4.

**The previous conversation cannot be reopened on the Mac.** Claude Code sessions are stored on the machine where they ran. A readable copy of the whole conversation was exported, so keep it for reference (§6).

## 2. Status

| Area | State |
|:--|:--|
| Problem understanding | Done. Brief, data guide, registry, questions and change releases reviewed. |
| Architecture and design docs | Done, as a design baseline: `submission/ARCHITECTURE.md` + `docs/architecture/*` |
| Repo scaffold | README, `.gitignore`, `.gitattributes`, MIT `LICENSE`, `CLAUDE.md`, `scripts/get_data.*` |
| Ingestion (build order 2–3) | **Done.** `policypilot/ingest/`: 6 format adapters, OCR for 7 scanned PDFs, metadata from 13 sources with provenance, registry reconciliation, lineage across DOP→CPS-SOP renumbering, validity intervals. Output: `store/documents.jsonl` (364), `store/versions.jsonl` (361), `store/blocks.jsonl` (47,932). 187/193 base-corpus eval quotes found verbatim. |
| Retrieval (build order 4) | **Done.** `policypilot/index/`: 51,612 sentence spans, SQLite FTS5, date filter before ranking, small-to-big rerank. `python -m policypilot.index` then `scripts/eval_retrieval.py`. Raw question: 71% of questions have a correct citation in the top 20; with a well-phrased query 88% (so query planning by the LLM is the next lever). 33 tests |
| Change feed | **Done.** `policypilot/changes/`: releases 01-03 replayed on the base snapshot (UPSERT with sha256 check and archive of the replaced bytes, corrections via known_to, RETIRE, DELETE with tombstone). One snapshot + index per state in `store/snapshots/`. Generated log: `submission/changes_applied.md`. `scripts/check_changes.py`: 37/37 checks. Search gained `scheduled` mode and `known_at` |
| Tools | **Done.** `policypilot/tools/business_days.py`: Fed-observed holiday calendar (CPS-SOP-231), count from the day after the trigger, 12 named Reg E / Reg Z deadlines each with the sentence to cite. `policypilot/tools/casedb.py`: read-only case DB (mode=ro + query_only + authorizer + SELECT-only + row cap), `get_case`, `check_case` (timely notice, new-account / POS periods, provisional-credit and determination timing, Fedwire classification). 14/15 public deadline/database answers match; Q085's reference answer contradicts itself (61 days called "within 60"), and our rule agrees with the DB's `timely_notice` flag on all 7,865 cases |
| Agent | **Done.** `policypilot/agent/`: router (one structured call: date mode, question kind) → tool loop on Claude Opus 5.5 (search, read_section, document_info, business_days, check_case, query_cases, regulation) → `submit_answer` → quote checker in plain code (doc_id/version from the index, quotes must be verbatim, invented span_ids dropped, the same sentence also cited in other in-force documents, reg_refs checked against the regulation text). `policypilot/tools/regulation.py` parses the eCFR Reg E / Reg Z text into paragraph cites. Responses cached in `store/llm_cache`. `python -m policypilot.agent ask "…" --as-of …` / `run` → `submission/predictions.jsonl` |
| Evaluation (public set) | `scripts/score.py`: exact match for deadline/database, LLM judge for the rest, citation and date metrics. Run 2 (live index): **answers 97%** (109 correct, 7 partial, 0 wrong of 116; Q085 excluded), 7/7 unanswerable refused, 0 false refusals, quotes 100% verbatim, reference doc+version recall 91%, citation precision 72%, reg_refs 26/29 (run 1: 12/29), 8 of 214 rule citations outside their validity. ≈ $6 per full run |
| Next | Grader spot-check by hand; runs on the base / r1 / r2 / r3 snapshots for the before/after-release diff; EVAL_REPORT.md; README and demo |
| GitHub `About` box | **To do** after the first push (gear icon next to About on the repo page) |
| Social preview image | Later, once the README and diagram are final (Settings → General → Social preview, 1280×640) |

**Suggested About text**

- Description: *Agentic RAG + knowledge-graph assistant for bank dispute rules (Reg E / Reg Z): version- and date-aware answers with verified citations, deadline calculator and case-DB tools.*
- Topics: `rag` `knowledge-graph` `llm-agents` `agentic-rag` `retrieval-augmented-generation` `regulatory-compliance` `regulation-e` `banking` `citations` `sqlite` `python` `claude`

## 3. What I learned so far (from the guided Q&A)

- **DOP-211 → CPS-SOP-211.** The renumbering happened on 2023-06-05. The **only** evidence is the `Replaces: DOP-211` row in CPS-SOP-211 v1's *Document Control* table. The registry does not record it.
- **Validity intervals.** A version is in force from its effective date until the next version's effective date. Neither the registry's `status` (which describes today) nor the in-document `Status: Active` (frozen when the document was issued) tells you what applied on a past date.
- **Three ways a document stops applying:** a successor takes over, an end date is written in the text (the MEMO-2020-04 COVID exception ran "until June 30, 2021"), or a RETIRE or DELETE event.
- **Filenames don't give versions.** The current file has no version in its name (`CPS-SOP-211 Provisional Credit.docx` is v2). Archived copies sit in `_Versions/`, `_Archive/` and `Archive (do not use)/`.
- **Q030 vs Q002.** The same question gets a different answer depending on the date: the 10th business day in 2019 (DOP-211 v1), the 15th during COVID (Q031), and the 7th from 2021-09-01.
- **The registry is unreliable:** 51 blank statuses, 71 blank effective dates, 29 rows without a doc_id, 44 without a version.

## 4. Open questions to work through next (guided mode)

1. **LLM choice and API key.** Which model and provider? Sign in to the Anthropic API from the Mac with `ant auth login`, or set `ANTHROPIC_API_KEY` in a git-ignored `.env`. Which parts work with no LLM at all?
2. **Retrieval unit.** Fixed windows, sections, or sentences? The design chooses sentence spans that expand to their section (ADR-004). Check that I can explain why.
3. **Inside each format:** where do ID, version and effective date appear in a PDF policy, a wiki HTML page, an `.eml` and an `.xlsx`? Open one of each.
4. **The renumbering rule:** hard-code DOP-2xx → CPS-SOP-2xx, or rely only on explicit `Replaces` rows? Check whether every CPS-SOP-2xx has a `Replaces` row.
5. **Unresolved data issues** (ARCHITECTURE §17):
   - Q085's reference answer contradicts itself ("61 days … within 60 days").
   - Which holiday calendar governs? The case DB and the Federal Reserve calendar disagree on Friday-observed Saturday holidays and on Juneteenth 2021. Read CPS-SOP-231.
   - The effective dates in the worked examples come from the registry. Verify them in the documents.

## 5. Suggested build order

1. Environment: `pyproject.toml`, `.python-version` (3.12), `uv`, and `.env.example`
2. Format adapters + control-block extraction, with golden tests per format
3. Metadata reconciliation, lineage and validity intervals (test the DOP-211 chain first)
4. Store (SQLite + FTS5) and spans
5. `business_days` + `case_db` tools (deterministic; test with Q082 and Q094–Q098)
6. Retrieval with the temporal filter, then the router, the agent loop, the composer and the verifier
7. Change-feed processor (CHANGE_FEED_PLAN.md)
8. Eval harness → `submission/predictions.jsonl`, `EVAL_REPORT.md`, `changes_applied.md`
9. Demo video (5–8 min)

## 6. Office-laptop handover checklist

- [ ] First commit pushed to `alal07/policypilot`, and the repo page shows the files
- [ ] Conversation exports moved to **personal** storage. They are not for the public repo, because they contain course-data excerpts and personal details. Files in `C:\Users\lenovo\Downloads\` on the office laptop:
  - `PolicyPilot-conversation.md` (this conversation, readable)
  - `session-export-*.zip` (raw exports of this conversation)
  - `PolicyPilot-sessions\` (6 earlier sessions: readable `.md` + `raw\`)
- [ ] GitHub personal access tokens **revoked** (github.com → Settings → Developer settings). Two `.env` files hold token lines: `C:\Users\lenovo\github-claude-setup\.env` and `C:\Users\lenovo\P1-PolicyPilot_old\github-claude-setup\.env`. Delete them after revoking.
- [ ] Windows Credential Manager: remove `GitHub - https://api.github.com/alal07` and any `git:https://github.com` entry
- [ ] Signed out of GitHub and Claude in the browser and the apps
- [ ] Deleted the local folders: `C:\Users\lenovo\policypilot`, `C:\Users\lenovo\P1-PolicyPilot`, `C:\Users\lenovo\P1-PolicyPilot_old`, `C:\Users\lenovo\github-claude-setup`, and `C:\Users\lenovo\.claude\projects\C--Users-lenovo-P1-PolicyPilot`
- [ ] Any API key ever stored on the laptop revoked, with a fresh key created on the Mac
- [ ] Before returning the laptop: checked the employer's policy on personal projects done on company devices
