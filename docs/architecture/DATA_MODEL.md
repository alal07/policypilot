# PolicyPilot — Data Model

The store is a single SQLite file, `store/policypilot.db` (see ADR-003). This document defines its tables, the knowledge graph and the metadata precedence rules. Table and column names here are the contract between the ingestion, change-feed, retrieval and agent components.

---

## 1. Entity overview

```mermaid
erDiagram
    DOCUMENT ||--o{ DOC_VERSION : "has"
    DOC_VERSION ||--o{ SECTION : "has"
    SECTION ||--o{ SPAN : "has"
    SPAN ||--o{ RULE_FACT : "states"
    DOC_VERSION ||--o{ EDGE : "src / dst"
    DOC_VERSION ||--o{ METADATA_DISCREPANCY : "logged for"
    CHANGE_EVENT }o--|| DOC_VERSION : "affects"
    RELEASE_APPLIED ||--o{ CHANGE_EVENT : "contains"
    REG_SECTION ||--o{ REG_SECTION_VERSION : "has"
    REG_SECTION_VERSION ||--o{ REG_PARAGRAPH : "has"
    TOMBSTONE }o--|| CHANGE_EVENT : "created by"
```

---

## 2. Tables

### 2.1 `document`: the logical document, across versions and renumbering

| Column | Type | Notes |
|:--|:--|:--|
| `doc_key` | TEXT PK | A stable internal key. It survives renumbering: DOP-211 and CPS-SOP-211 share one `doc_key`, while each version keeps its own `doc_id`. |
| `canonical_title` | TEXT | Title of the latest version |
| `doc_type` | TEXT | `policy`, `procedure`, `job_aid`, `work_instruction`, `faq`, `memo`, `bulletin`, `letter_template`, `call_script`, `training`, `audit_report`, `compliance_test`, `qa_report`, `minutes`, `deck`, `agreement`, `reference_table`, `email`, `unofficial_copy` |
| `source_system` | TEXT | `PolicyHub`, `SharePoint:DisputesOps`, `SharePoint:CCC`, `OpsWiki`, `SharedDrive`, `Exchange` |

### 2.2 `doc_version`: the unit of citation and of temporal filtering

| Column | Type | Notes |
|:--|:--|:--|
| `version_id` | TEXT PK | `"{doc_id}@v{version}"`, or `"path:{sha8}"` for files without an ID |
| `doc_key` | TEXT FK | |
| `doc_id` | TEXT | **As printed in this version**, e.g. `DOP-211` |
| `version` | INTEGER | Normalised. Control blocks say `1.0`, the eval expects `1`. |
| `title` | TEXT | |
| `path` | TEXT | Path relative to `data/corpus/`, or the archived copy under `store/versions/` |
| `sha256` | TEXT | Of the raw file bytes |
| `valid_from` | DATE | Effective date, resolved by precedence (§4) |
| `valid_to` | DATE NULL | Exclusive end. NULL means open-ended. |
| `valid_to_reason` | TEXT | `successor:{version_id}`, `text_end_date:{span_id}`, `retire:{event_id}`, `delete:{event_id}` |
| `known_from` | DATETIME | When this version entered the record: the base ingest time, or the event's `emitted_at` |
| `known_to` | DATETIME NULL | Set when a correction replaces this version's content |
| `is_correction` | BOOLEAN | Set by the correction heuristic or a YAML override (ADR-012) |
| `authority_tier` | INTEGER | 1 = policy … 6 = training / unofficial. Used by the ladder (ARCHITECTURE §8). |
| `repo_tier` | INTEGER | 1 = PolicyHub / SharePoint library, 2 = OpsWiki, 3 = shared drive, 4 = email |
| `lifecycle_flag` | TEXT | `normal`, `retired`, `deleted`, `unofficial_copy`, `archived_path` |
| `owner_name`, `owner_role` | TEXT | From the control block, e.g. "Luis Carvajal", "VP, Debit & EFT Investigations Manager" |
| `status_in_doc` | TEXT | As printed, kept for display only and **never used to filter** |
| `status_in_registry` | TEXT | As exported, display only |

Indexes: `(doc_key, valid_from)`, `(valid_from, valid_to)`, `(doc_id, version)`.

**The temporal predicate** used everywhere:

```sql
-- in force at :as_of, with best current knowledge
valid_from <= :as_of AND (valid_to IS NULL OR :as_of < valid_to)
AND lifecycle_flag <> 'deleted'
AND (known_to IS NULL)                         -- default mode: latest knowledge
-- --as-known-at mode replaces the last line with:
-- known_from <= :known_at AND (known_to IS NULL OR :known_at < known_to)
```

### 2.3 `section` and `span`

| `section` column | Notes |
|:--|:--|
| `section_id` PK, `version_id` FK | |
| `heading_path` | e.g. `"Procedure > 3. Posting provisional credit"` |
| `ordinal` | Position within the document |
| `text` | Concatenated span texts. This is the context given to the LLM. |

| `span` column | Notes |
|:--|:--|
| `span_id` PK | e.g. `S000123` |
| `section_id` FK, `version_id` FK | `version_id` is copied here so filters skip a join |
| `kind` | `sentence`, `list_item`, `table_row`, `slide`, `email_message`, `heading` |
| `raw_text` | **Exact characters** after format decoding (quoted-printable decoded, HTML entities unescaped). Never normalised further. Quotes are verified against this field. |
| `norm_text` | Lower-cased, whitespace-collapsed, typographic quotes folded to plain. Used for search and hashing only. |
| `text_hash` | `sha1(norm_text)`. Groups identical sentences across documents (Q001-style multi-carrier citations). |
| `char_start`, `char_end` | Offsets in the version's extracted plain text |
| `meta_json` | Per kind: table header for rows, sender and date for email messages, slide number |

`span_fts` is an FTS5 virtual table over `norm_text`. It uses `tokenize = "unicode61 remove_diacritics 2 tokenchars '.-$()'"`, so tokens like `1005.11(c)`, `CPS-SOP-211` and `$250` survive as single tokens.

### 2.4 `rule_fact`: structured deadlines, thresholds and windows

| Column | Example |
|:--|:--|
| `fact_id` PK, `span_id` FK | |
| `topic_key` | `provisional_credit.decision_deadline` |
| `quantity`, `unit` | `7`, `business_days` |
| `qualifier` | `internal_target` (or `regulatory_limit`, `new_account`, `pos`, `foreign`, `over_25000`, …) |
| `anchor_event` | `notice_of_error_received` (what the count runs from) |
| `rule_effective` | DATE NULL. Set when the text gives the *rule* its own start date, which can differ from the document's own date (e.g. OB-2026-21: Dec 1). |
| `extractor` | `regex:v1` or `llm:{model}:{prompt_hash}` |

Candidate conflict: the same `topic_key` + `qualifier` + `anchor_event`, in force at the as-of date, with a different `quantity` or `unit`.

### 2.5 Regulations

| Table | Columns |
|:--|:--|
| `reg_section` | `section_id` PK (`1005.11`), `regulation` (`reg-e`), `part`, `title` |
| `reg_section_version` | `rsv_id` PK, `section_id`, `valid_from`, `valid_to` (from `versions_index.csv`'s `next_version_date`), `substantive`, `removed_flag`, `path`, `source_url` |
| `reg_paragraph` | `para_id` PK, `rsv_id`, `cite` (canonical, e.g. `1005.11(c)(2)(ii)`), `raw_text`, `is_commentary` |

### 2.6 Change feed and audit

| Table | Purpose |
|:--|:--|
| `release_applied` | `release_id` PK, `applied_at`, `manifest_sha256`, `event_count`, `status` |
| `change_event` | One row per event, with all `events.jsonl` fields plus `applied_at`, `outcome`, `outcome_detail` |
| `tombstone` | `path`, `sha256`, `doc_id` (if known), `deleted_at`, `reason`, `event_id`. Content is gone, but the fact of deletion stays citable. |
| `metadata_discrepancy` | `version_id`, `field`, `value_doc`, `value_event`, `value_registry`, `value_path`, `winner`, `rule` |

### 2.7 Runtime tables

| Table | Purpose |
|:--|:--|
| `llm_cache` | `request_hash` PK, `model`, `request_json`, `response_json`, `created_at`, `usage_json` |
| `trace` | `trace_id`, `question`, `as_of`, `kind`, `json` (the full trace). Traces are also written to `store/traces/*.jsonl`. |

---

## 3. Knowledge graph

The graph is stored as an `edge` table and loaded into `networkx.MultiDiGraph` at startup.

### 3.1 `edge` table

| Column | Notes |
|:--|:--|
| `edge_id` PK | |
| `src_type`, `src_id`, `rel`, `dst_type`, `dst_id` | |
| `valid_from`, `valid_to` | For edges that only hold for a period, such as an override that applies from a given date |
| `evidence` | `control_block`, `event`, `registry`, `hyperlink`, `regex:{pattern}`, `inferred:renumbering`, `inferred:fact_match`, `inferred:text_similarity`, `llm:{model}` |
| `evidence_span_id` | The span that proves the edge, when one exists. This makes edges citable. |
| `confidence` | 1.0 for explicit evidence. Lower for inferred edges. |

### 3.2 Node types

| Node | ID form | Source |
|:--|:--|:--|
| `Document` | `doc_key` | §2.1 |
| `DocVersion` | `version_id` | §2.2 |
| `Section`, `Span` | `section_id`, `span_id` | §2.3 |
| `RuleFact` | `fact_id` | §2.4 |
| `RegSection`, `RegSectionVersion`, `RegParagraph` | `1005.11`, `rsv_id`, `para_id` | §2.5 |
| `Person` | normalised name | Control blocks, audit tables, minutes, email headers |
| `Role` | normalised title | "VP, Debit & EFT Investigations Manager" |
| `Team` | name | "Fraud Operations", "Claims Intake" |
| `System` | name | ClaimTrack, ClaimTrack 2.0, CardView, HLX Core, Corvane Card Services portal |
| `Product` | name | FlexCard, QuickSend, Cash Rewards Visa, … |
| `Finding` | `{report_doc_id}:{finding_no}` | e.g. `CT-2018-01:F-2` |
| `ActionItem` | `{minutes_doc_id}:{n}` | |
| `ChangeEvent` | `event_id` | |
| `Case` | `case_id` | Only created on demand at ask time, never bulk-loaded |

### 3.3 Relation types

| Relation | From → To | Evidence source | Example |
|:--|:--|:--|:--|
| `HAS_VERSION` | Document → DocVersion | metadata | |
| `SUPERSEDES` | DocVersion → DocVersion | doc_id + version order, event `supersedes`, wiki page history | DOP-211 v2 → v1 |
| `REPLACES_ID` | DocVersion → Document | control block `Replaces:` | CPS-SOP-211 v1 → DOP-211 |
| `OVERRIDES` | DocVersion → DocVersion | text pattern + doc_id mention, with an edge `valid_from` | OB-2024-11 → CPS-SOP-230 from 2024-07-01 |
| `CORRECTS` | DocVersion → DocVersion | event comment / body heuristic | OB-2026-21 v3 → v2 |
| `COPY_OF` | DocVersion → DocVersion | text similarity of 0.9 or more | FINAL.docx → DOP-211 v2 |
| `RETIRES` / `DELETES` | ChangeEvent → DocVersion / tombstone | event | evt_r2_090 → WI-031 |
| `JUSTIFIED_BY` | ChangeEvent → DocVersion | event comment mentions a doc_id | evt_r2_090 → MEMO-2026-11 |
| `MENTIONS_DOC` | DocVersion → Document | regex over doc_id patterns | CPS-SOP-211 → LTR-03 |
| `LINKS_TO` | DocVersion → DocVersion | HTML `<a href>` | Intake Basics → Deadline Cheat Sheet (old) |
| `CITES_REG` | DocVersion / Span → RegSection | regex over CFR cites | POL-001 → 1005.11 |
| `IMPLEMENTS` | Span → RegParagraph | rule-fact match (inferred) | CPS-SOP-211 7-day target → *not* 1005.11(c)(2), because the qualifier differs |
| `OWNED_BY` | DocVersion → Person / Role | control block | CPS-SOP-211 → Luis Carvajal |
| `USES_SYSTEM` | DocVersion → System | gazetteer match | |
| `APPLIES_TO_PRODUCT` | DocVersion / Span → Product | gazetteer match | |
| `HAS_FINDING` | DocVersion(report) → Finding | LLM extraction, with a span | CT-2018-01 → F-2 |
| `ACTION_OWNER` / `DUE` | Finding → Person / date property | LLM extraction | F-2 → Luis Carvajal, due 2018-07-31 |
| `REMEDIATED_BY` | Finding / Report → DocVersion | text pattern ("in response to IA-2021-07") | IA-2021-07 → MEMO-2021-08 |
| `HAS_ACTION` / `ASSIGNED_TO` | Minutes → ActionItem → Person | LLM extraction | CCC-MIN-2019-02 → Catherine Doyle |
| `PROMPTED_BY` | DocVersion → external guidance | text pattern + `cfpb-guidance/index.csv` | MEMO-2022-02 → CFPB EFT FAQs |

### 3.4 Traversal patterns used at ask time

| Question pattern | Traversal |
|:--|:--|
| "Which version applied on D?" | `Document -HAS_VERSION-> DocVersion` filtered by validity, following `REPLACES_ID` across renumbering |
| "Is this page still current?" | The hit's DocVersion → its validity; `SUPERSEDES⁻¹` to the in-force successor; `LINKS_TO⁻¹` to explain why it is still found |
| "Which audit led to X?" | `RuleFact(X) → Span → DocVersion -REMEDIATED_BY⁻¹-> Finding/Report` |
| "Who owns X?" | `DocVersion(in force) -OWNED_BY-> Person, Role` |
| "Which document retired X?" | `DocVersion(X) -RETIRES⁻¹-> ChangeEvent -JUSTIFIED_BY-> DocVersion` |

---

## 4. Metadata precedence

For each field, take the first source that provides a valid value. Every other source's value is logged to `metadata_discrepancy` when it differs.

| Field | 1st | 2nd | 3rd | 4th | 5th |
|:--|:--|:--|:--|:--|:--|
| `doc_id` | Control block / heading prefix (`JA-114 — …`) | Change event | Registry | Filename prefix | `COPY_OF` target, prefixed `copy:` |
| `version` | Control block (`1.0` → 1) / wiki `.meta` "Version N" | Change event | Registry | Filename `vN` / page-history `-vN` | Order within the lineage chain |
| `valid_from` | Control block "Effective Date" / "Effective/Issued" | Change event `effective_from` | Registry `effective_date` | Email `Date:` header (emails) | Revision-history row for this version; else the earliest date in the body (low confidence, flagged) |
| `valid_to` | Computed (ARCHITECTURE §7.2), never read from a single field | | | | |
| `owner` | Control block | Registry | Wiki `.meta` "Created by" | | |
| `replaces` | Control block `Replaces` / revision history | Event `supersedes` | Renumbering fallback, only on title match | | |
| `title` | Control block | Heading 1 | Registry | Filename | |

**Validation rules applied before accepting a value:**
- Dates must parse to ISO format and fall between 2010 and 2030.
- Versions must be positive integers.
- A doc_id must match the known ID grammar (`POL-\d{3}`, `CPS-SOP-\d{3}`, `DOP-\d{3}`, `JA-\d{3}`, `WI-\d{3}`, `MEMO-\d{4}-\d{2}`, `OB-\d{4}-\d{2}`, `EML-\d{3}`, `LTR-\d{2}`, `TRN-\d{2}`, `FAQ-[A-Z]+-\d{2}`, `CCC-MIN-\d{4}-\d{2}`, `IA|CT-\d{4}-\d{2}`, `QA-RPT-\d{4}`, `RCSA-\d{4}`, `VDD-[A-Z]+-\d{4}`, `TERMS-[A-Z]+`).

A value that fails validation falls through to the next source.

---

## 5. Prediction output mapping

How the store maps onto one line of `predictions.jsonl`:

| Output field | Source |
|:--|:--|
| `id`, `as_of` | Question input. `as_of` is echoed back unchanged. |
| `answer` | Composer `answer` |
| `citations[].doc_id` / `.version` | `doc_version.doc_id` / `.version` of each verified span. Never typed by the LLM (ADR-011). |
| `citations[].quote` | `span.raw_text`, or the verified substring of it |
| `reg_refs` | Composer `reg_refs`, normalised to the canonical cite form |
| `refused` | Refusal gate |
