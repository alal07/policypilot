# PolicyPilot

**An agentic RAG and knowledge-graph assistant for bank dispute rules (Regulation E and Regulation Z).** It answers with the rule that applied **on a given date**, and proves each answer with a **verbatim quote from the exact document version** it relied on.

> **Status: design phase.** The architecture and design documents are complete. Implementation is in progress.

---

## The problem

A bank's disputes team works under federal deadlines: provisional credit within 10 business days, investigations within 45 or 90 days, and so on. The rules analysts actually follow are spread across hundreds of policies, procedures, wiki pages, memos and emails. Many of these are outdated, contradict each other, or changed last week. A plain "chunk, embed and chat" bot finds a matching sentence, but often from the **wrong version** of the **wrong document**.

PolicyPilot is built to:

- answer for **any date**, using only the document and regulation versions in force on that date
- cite every claim with **document ID, version and an exact quote**, each checked against the stored text
- tell **active, superseded, retired and deleted** documents apart, and apply change releases incrementally
- detect **conflicts** between sources and explain which one wins and why
- use **tools, not guesses**, for business-day deadlines and case-database lookups
- say **"not covered"** instead of inventing an answer

## Architecture

```mermaid
flowchart LR
    Q["Question + as-of date"] --> R[Router]
    R -->|deadline / database| D[Deterministic tools<br/>business-day calculator, case SQL]
    R -->|everything else| A[Agent loop]
    A --> S[Temporal retrieval<br/>filter by validity, then rank]
    A --> G[Knowledge graph<br/>lineage, overrides, regulation links]
    D & A --> C[Composer]
    C --> V[Citation verifier + refusal gate]
    V --> O["Answer + exact citations"]
    CF[Change releases] -.-> S
```

| Document | Contents |
|:--|:--|
| [Architecture write-up](submission/ARCHITECTURE.md) | Full design, diagrams, trade-offs, risks |
| [Decision records](docs/architecture/DECISIONS.md) | 16 decisions: options considered, choice, consequences |
| [Data model](docs/architecture/DATA_MODEL.md) | Store schema, knowledge-graph schema, metadata precedence |
| [Runtime flows](docs/architecture/RUNTIME_FLOWS.md) | Sequence diagrams for each question type and for change releases |
| [Change-feed plan](docs/architecture/CHANGE_FEED_PLAN.md) | How each release event is applied and verified |
| [Evaluation plan](docs/architecture/EVAL_PLAN.md) | Metrics, before/after-release protocol, test strategy |

## Getting the data

The case-study data (bank documents, case database, change releases, evaluation questions) belongs to the programme and is **not included** in this repository. Fetch it from the course repository:

```powershell
# Windows
./scripts/get_data.ps1
```

```bash
# macOS / Linux
./scripts/get_data.sh
```

This copies `data/`, `changes/` and `eval/questions_public.jsonl` into the project folder. They are git-ignored.

## Acknowledgements

This project was built for **Project 1 (P1-POLICYPILOT)** of a learning programme. The problem statement, the case-study bank (Harborline Bank, N.A., a fictional bank created for the programme) and the dataset come from the [course repository](https://github.com/fnusatvik07/p1-policypilot). The regulations, Federal Register rules and CFPB material in that dataset are US government works.

## Licence

The code and documentation in this repository are released under the [MIT License](LICENSE). The licence does not cover the course data fetched by `scripts/get_data`.
