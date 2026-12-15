# Demo video script (about 7 minutes)

Covers everything the course asks the demo to show: ingesting the documents, one question of each type (`as_of`,
`conflict`, `deadline_calc`, `database`, `unanswerable`), a change release being applied and an answer that changes
because of it, and the evaluation numbers.

**Before recording**
- Run everything once in a terminal beforehand (`python -m policypilot build`, then every `ask` below). Answers are
  cached, so during the recording each one appears in under a second and costs nothing.
- Use a large terminal font (16–18 pt) and a window about 120 characters wide.
- Recording on Windows: Win + Alt + R (Xbox Game Bar) records the active window; Clipchamp trims it. On macOS:
  Cmd + Shift + 5. Upload as an unlisted YouTube video and put the link at the top of the README.
- Have three tabs ready: the terminal, the README on GitHub, `submission/EVAL_REPORT.md` on GitHub.

---

### 1. The problem (0:00 – 0:45) · README on screen

> "This is PolicyPilot, an assistant for a bank's disputes team. Their rules come from hundreds of policies,
> procedures, wiki pages, memos and emails, many of them outdated or contradicting each other, and the rules change
> over time. So the right answer depends on the date. PolicyPilot answers for a given date, and every answer cites the
> exact document version and a word-for-word quote."

Scroll to the diagram:

> "A router picks how to treat dates. Then Claude works in a loop with tools: keyword search filtered by date,
> document version lookup, a business-day calculator, the case database and the regulation text. It submits the IDs of
> the sentences it relies on, and plain code turns those into citations, so a quote can never be invented."

### 2. Ingest (0:45 – 1:30) · terminal

```bash
python -m policypilot build --through none
```

*(`--through none` builds the base corpus without any change release. Show the summary lines.)*

> "One command ingests the corpus: 364 files in six formats, including OCR for scanned PDFs. It reads each document's
> control block, reconciles it with the registry, links versions into lineages, including a renumbering in 2023, and
> gives each version the dates it was in force. Then it builds a search index. It takes under a minute."

### 3. One question of each type (1:30 – 4:30) · terminal

**as_of**

```bash
python -m policypilot ask "As of December 2, 2026, what is the auto-provisional credit threshold for debit card claims?" --as-of 2026-12-02
```

> "On the base corpus this says $250, from procedure CPS-SOP-211 version 2. Keep that in mind: we'll apply a
> release in a minute and ask again."

**conflict**

```bash
python -m policypilot ask "The Deadline Cheat Sheet on OpsWiki says customers must report within 60 days of the transaction date. Is that right?"
```

> "The question quotes a wiki page. The answer says no: the page is an old version of the cheat sheet, replaced in
> 2021. The 60 days run from the statement date, per the policy and the current procedure, which it cites."

**deadline_calc**

```bash
python -m policypilot ask "A customer reports an unauthorized debit card purchase in writing on Wednesday, November 25, 2026. By what date must Harborline either finish the investigation or provisionally credit the account?" --trace
```

> "Dates are never counted by the model. It calls the business-day tool, which skips weekends and Federal Reserve
> holidays, here Thanksgiving: Thursday, December 10."

*(Scroll through the trace briefly: the router's decision, the tool calls, tokens and cost.)*

**database**

```bash
python -m policypilot ask "Was provisional credit on case HL-2021-005253 posted within the Regulation E deadline?" --as-of 2021-02-01
```

> "For a case ID it checks the case database, read-only, and recomputes the facts: notice received January 12,
> deadline January 27 after skipping Martin Luther King Day, credit posted February 1. So it was late, under the
> policy version in force in 2021."

**unanswerable**

```bash
python -m policypilot ask "What is the internal target for resolving disputes on Harborline's Apple Card?"
```

> "Harborline has no Apple Card. Instead of guessing, it says it could not find it, and marks the answer as refused."

### 4. A change release changes an answer (4:30 – 5:45) · terminal

Still on the base corpus:

```bash
python -m policypilot ask "Which document retired WI-031, and why?"
```

> "On the base corpus nothing has retired this wiki page, so it says it couldn't find one."

```bash
python -m policypilot build
```

> "Now we apply the three change releases. Release 1 adds version 3 of the provisional credit procedure, in force
> from December 1, and a bulletin. Release 2 corrects that bulletin, adds a memo that retires a wiki page, and deletes
> an unofficial copy of an old procedure. Release 3 corrects the bulletin again."

Open `submission/changes_applied.md` on GitHub for a few seconds: one line per event.

```bash
python -m policypilot ask "As of December 2, 2026, what is the auto-provisional credit threshold for debit card claims?" --as-of 2026-12-02
```

> "Same question: now $500, from version 3 of the procedure, in force since December 1."

```bash
python -m policypilot ask "Which document retired WI-031, and why?"
```

> "A minute ago it couldn't find anything, because nothing had retired the page. Now it names memo MEMO-2026-11
> and the reason: the page cited an expired 2020 COVID exception."

*(Optional, if time allows: the same question with `--stage base` gives the earlier answer, because every state keeps
its own index.)*

### 5. Evaluation numbers (5:45 – 7:00) · EVAL_REPORT on GitHub, then terminal

```bash
python scripts/score.py --show none
```

> "On the 117 public questions it scores 97%: 109 correct, 7 partial, none wrong, and the mentor review graded all
> 117 correct. All 7 unanswerable questions are refused, and no answerable one is. Every quote is found word for word
> in the cited version, and it cites 91% of the reference document versions. It costs about 7 cents and 12 seconds
> per question."

Scroll the report: the per-type table across base, r1, r2, r3, then the three release-driven changes, then the five
failures.

> "The report also runs every question on each corpus state, shows which answers changed because of a release, and
> analyses five failures: for example, regulation references were empty until I added a tool that looks up the exact
> paragraph of Regulation E, which took them from 12 to 26 of 29."

**Close (7:00):**

> "The code, tests, predictions and reports are in the repository. Thanks for watching."

---

**After recording:** run `python -m policypilot build` once more if you stopped after section 2, so the live index
is back on the final state.
