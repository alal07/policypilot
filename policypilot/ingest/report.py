"""Human-readable ingest report (store/ingest_report.md)."""
from __future__ import annotations

from collections import Counter


def _t(rows, head):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(":--" for _ in head) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |" for r in rows]
    return "\n".join(out)


def write_report(docs, versions, notes, stats, path) -> None:
    L = [f"# Ingest report\n",
         f"Files **{stats['files']}** · logical versions **{stats['versions']}** · blocks **{stats['blocks']}** · "
         f"{stats['seconds']} s · base snapshot known_from **{stats['known_from']}**\n"]
    L.append("## Files by format and extraction method\n")
    c = Counter((d["format"], d["extraction"]["method"]) for d in docs)
    L.append(_t(sorted((f, m, n) for (f, m), n in c.items()), ["format", "method", "files"]) + "\n")
    L.append("## Files by document type\n")
    c = Counter(d["doc_type"] for d in docs)
    L.append(_t(c.most_common(), ["doc_type", "files"]) + "\n")
    L.append("## Where each resolved field came from\n")
    fields = ["doc_id", "version", "title", "effective_date", "issue_date", "owner", "status"]
    rows = []
    for f in fields:
        cc = Counter(d["provenance"].get(f, "— missing") for d in docs)
        rows.append((f, ", ".join(f"{k} {v}" for k, v in cc.most_common())))
    L.append(_t(rows, ["field", "sources (files)"]) + "\n")
    miss = [d for d in docs if not d["doc_id"]]
    L.append(f"## Files without a document ID ({len(miss)})\n")
    L.append(_t([(d["path"], d["format"], ", ".join(d["path_flags"])) for d in miss], ["path", "format", "flags"]) + "\n")
    nov = [d for d in docs if d["doc_id"] and not d["version"]]
    L.append(f"## Files with an ID but no version ({len(nov)})\n")
    L.append(_t([(d["doc_id"], d["path"]) for d in nov], ["doc_id", "path"]) + "\n")
    L.append("## Disagreements between sources (doc_id, version, dates)\n")
    rows = []
    for d in docs:
        for x in d["disagreements"]:
            if x["field"] in ("doc_id", "version", "effective_date", "issue_date"):
                rows.append((d["doc_id"] or "", d["version"] or "", x["field"], x["chosen"], x["chosen_from"],
                             "; ".join(f"{k}={v}" for k, v in x["others"].items())))
    L.append(f"{len(rows)} disagreements.\n")
    L.append(_t(rows, ["doc_id", "v", "field", "chosen", "from", "other sources"]) + "\n")
    st = [x for d in docs for x in d["disagreements"] if x["field"] == "status"]
    L.append(f"Status printed in the document differs from the registry status in {len(st)} files "
             "(expected: documents print their status at issue; neither is used for filtering).\n")
    L.append("## Lineage notes\n")
    c = Counter(n["type"] for n in notes)
    L.append(_t(c.most_common(), ["note", "count"]) + "\n")
    for t in ["renumbering", "renumbering_inferred", "renumbering_rejected", "copy_text_differs",
              "registry_only_version", "same_day_successor", "successor_without_date", "version_order_mismatch",
              "supersedes_mismatch", "supersedes_unknown_id", "no_valid_from"]:
        ns = [n for n in notes if n["type"] == t]
        if ns:
            L.append(f"### {t} ({len(ns)})\n")
            for n in ns[:60]:
                L.append("- " + ", ".join(f"{k}: {v}" for k, v in n.items() if k != "type"))
            L.append("")
    L.append("## Multi-version lineages\n")
    by = {}
    for v in versions:
        by.setdefault(v["doc_key"], []).append(v)
    rows = []
    for k, vs in sorted(by.items()):
        if len(vs) > 1:
            rows.append((k, " → ".join(f"{v['version_id']} [{v['valid_from'] or '?'}, {v['valid_to'] or '∞'})" for v in vs)))
    L.append(_t(rows, ["doc_key", "versions [valid_from, valid_to)"]) + "\n")
    L.append("## OCR documents\n")
    rows = [(d["doc_id"], d["version"], d["extraction"]["pages"], d["extraction"].get("mean_conf"),
             d["extraction"]["blocks"], d["path"].rsplit("/", 1)[-1]) for d in docs if d["extraction"]["ocr"]]
    L.append(_t(rows, ["doc_id", "v", "pages", "mean conf", "blocks", "file"]) + "\n")
    path.write_text("\n".join(L), encoding="utf-8")
