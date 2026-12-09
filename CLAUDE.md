# CLAUDE.md: project context for Claude sessions

## Rules
- **Never add Claude attribution** to commits or pull requests: no `Co-Authored-By: Claude …` trailer and no "Generated with Claude Code" line. The owner is the sole author.
- **Never commit course data**: `data/`, `changes/` and `eval/questions_public.jsonl` belong to the programme, are fetched by `scripts/get_data.*`, and are git-ignored. Never commit secrets (`.env`).
- **Show commands before committing or pushing**, and wait for the owner's approval.
- **Push at the end of every working session**, including unfinished work (on a `wip/…` branch). Nothing should exist only on one machine. The owner works across more than one computer.

## What this project is
PolicyPilot (programme Project 1, `P1-POLICYPILOT`): an agentic RAG and knowledge-graph assistant for a fictional bank's card and payment disputes team. It answers questions about Regulation E and Regulation Z dispute rules **for a given as-of date**, and cites every claim with document ID, version and an exact quote.

- The problem statement and dataset come from the course repo: https://github.com/fnusatvik07/p1-policypilot
- Fetch the data with `./scripts/get_data.sh` (macOS/Linux) or `./scripts/get_data.ps1` (Windows).

## Where the design lives
- `submission/ARCHITECTURE.md`: main write-up. It starts with the evidence from the data that drove the design.
- `docs/architecture/DECISIONS.md`: ADR-001 … ADR-016. Mark each one *Accepted* or *Superseded* as eval results come in, and don't silently edit them.
- `docs/architecture/DATA_MODEL.md`, `RUNTIME_FLOWS.md`, `CHANGE_FEED_PLAN.md`, `EVAL_PLAN.md`

## Key design points (don't regress these)
- The validity interval `[valid_from, valid_to)` per document version is computed at ingest. Never filter on the `status` column.
- Separate **rule questions** (strict as-of filter) from **record questions** (search the whole record). Q071 is dated 2026-11-23 but needs a memo from 2026-11-27.
- RETIRE is time-scoped and keeps spans for earlier dates. DELETE purges content and keeps a tombstone.
- The LLM cites span IDs. The system renders doc_id, version and quote, and verifies every quote verbatim.
- Business days: the receipt day is day 0. The holiday calendar is an explicit parameter, because the course's three calendars disagree.
- No branching on eval question IDs anywhere in source code.

## Working style
- The owner is learning by building. When asked to guide rather than build, ask questions and give hints instead of writing the code.
- Record progress and "where I left off" in `NOTES.md`.
