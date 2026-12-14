"""Ingest the base corpus into store/.

    python -m policypilot.ingest [--no-cache]

Writes
  store/documents.jsonl   one line per corpus file (364): every metadata source, the
                          registry row(s), the resolved values and where each came from
  store/versions.jsonl    one line per logical version (doc_id@vN): lineage, validity
                          interval, primary file and copies
  store/blocks.jsonl      the parsed text, one line per block, tagged with file and version
  store/ingest_report.md  counts, disagreements, lineage notes, OCR quality
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pickle
import re
import sys
import time
from collections import Counter

import pypdf

from ..paths import CORPUS, STORE
from . import metadata as md
from . import registry as reg
from .adapters import parse
from .blocks import Block, assign_paths
from .lineage import build_versions
from .ocr import needs_ocr
from .ocr_layout import WordModel, set_vocab

ADAPTER_VERSION = "4"   # bump to invalidate store/parse_cache
CACHE = STORE / "parse_cache"

REPO = [  # (path prefix, source_system, repo_tier)
    ("policy-portal/", "PolicyHub", 1),
    ("sharepoint/Disputes Ops Library/", "SharePoint:DisputesOps", 1),
    ("sharepoint/Consumer Compliance Committee/", "SharePoint:CCC", 1),
    ("wiki/", "OpsWiki", 2),
    ("shared-drive/", "SharedDrive", 3),
    ("email/", "Exchange", 4),
]


def repo_of(rel: str) -> tuple[str, int]:
    for prefix, name, tier in REPO:
        if rel.startswith(prefix):
            return name, tier
    return "unknown", 5


def path_flags(rel: str) -> list[str]:
    f = []
    if re.search(r"/Archive \(do not use\)/|/_Archive/", rel):
        f.append("archived_path")
    if "/_Versions/" in rel or "/_page-history/" in rel:
        f.append("version_store")
    if "/Legacy/" in rel or re.search(r"\((?:copy|Copy)\)|\bFINAL\b|edits\b", rel.rsplit("/", 1)[-1]):
        f.append("unofficial_copy")
    if rel.startswith("shared-drive/"):
        f.append("shared_drive")
    return f


def text_sha1(blocks: list[Block]) -> str:
    t = " ".join(re.sub(r"\s+", " ", b.text.lower()) for b in blocks if b.kind != "meta")
    return hashlib.sha1(t.encode("utf-8")).hexdigest()


def parse_cached(path, sha: str, use_cache: bool):
    cf = CACHE / f"{sha}-{ADAPTER_VERSION}.pkl"
    if use_cache and cf.exists():
        return pickle.loads(cf.read_bytes())
    p = parse(path)
    CACHE.mkdir(parents=True, exist_ok=True)
    cf.write_bytes(pickle.dumps(p))
    return p


def trim_rows(blocks: list[Block]) -> None:
    for b in blocks:
        if b.cells:
            while len(b.cells) > 1 and not b.cells[-1]:
                b.cells.pop()
            b.text = " | ".join(b.cells)


def fix_kv_headers(blocks: list[Block]) -> None:
    """A 2-column key/value table has no header row: 'Report Number | CT-2019-03' is data."""
    for i, b in enumerate(blocks):
        if b.kind == "table_header" and b.cells and len(b.cells) == 2 and md.canon_key(b.cells[0]) \
                and b.cells[0].lower() != "field":
            b.kind = "table_row"
            for nb in blocks[i + 1:]:
                if nb.table != b.table:
                    break
                nb.header = None


def mentions(blocks: list[Block], own: str | None) -> dict[str, int]:
    c: Counter = Counter()
    for b in blocks:
        for m in md.ID_RX.finditer(b.text):
            if m.group(1) != own:
                c[m.group(1)] += 1
    return dict(c.most_common())


def build_doc(p, rel: str, sha: str, pr, rows: list[dict], *, extra_src: dict | None = None,
              file_id: str | None = None) -> tuple[dict, list[Block]]:
    """One parsed file -> its documents.jsonl record (+ normalised blocks).
    `extra_src` adds metadata sources, e.g. {"change_event": {...}} for a release file."""
    trim_rows(pr.blocks)
    fix_kv_headers(pr.blocks)
    assign_paths(pr.blocks)
    src = md.extract(pr, rel)
    if extra_src:
        src.update(extra_src)
    # pick the registry row for the version the file itself states
    native_v = next((v for _, _, v in md.candidates(src, "version", None) if v), None)
    row = reg.pick(rows, native_v)
    res, prov, disc = md.resolve(src, row)
    doc_id = res.get("doc_id")
    doc_type, tier = md.doc_type_of(doc_id)
    system, repo_tier = repo_of(rel)
    flags = path_flags(rel)
    if src.get("page_header", {}).get("archive_banner"):
        flags.append("archive_banner")
    # status: what the document printed, and what the registry says; both display-only
    if row and res.get("status") and row.get("status") and res["status"].lower() != row["status"].lower():
        disc.append({"field": "status", "chosen": res["status"], "chosen_from": prov["status"],
                     "others": {"registry": row["status"]}, "severity": "info",
                     "note": "status is display-only; validity comes from dates"})
    if row is None:
        disc.append({"field": "registry", "chosen": None, "chosen_from": None, "others": {},
                     "note": "file has no registry row"})
    if res.get("doc_id") and not res.get("version"):
        # e-mails carry no version anywhere (file, name, registry); the eval cites them as v1
        res["version"], prov["version"] = 1, "default:no_version_anywhere"
    rh = {r["version"]: r["date"] for r in src.get("revision_hist", [])}
    if not res.get("effective_date") and res.get("version") in rh:
        res["effective_date"], prov["effective_date"] = rh[res["version"]], "revision_hist"
    file_id = file_id or "f" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10]
    ocr = pr.method.startswith("ocr")
    doc = {
        "file_id": file_id,
        "path": rel,
        "format": p.suffix.lower().lstrip("."),
        "bytes": p.stat().st_size,
        "sha256": sha,
        "source_system": system,
        "repo_tier": repo_tier,
        "path_flags": flags,
        "doc_id": doc_id,
        "version": res.get("version"),
        "title": res.get("title"),
        "doc_type": doc_type,
        "doc_type_label": res.get("doc_type_label"),
        "authority_tier": tier,
        "effective_date": res.get("effective_date"),
        "issue_date": res.get("issue_date"),
        "status_in_doc": res.get("status"),
        "owner": md.parse_owner(res.get("owner")),
        "supersedes": md.parse_refs(res.get("supersedes")),
        "approved": res.get("approved"),
        "related": md.parse_refs(res.get("related")) if res.get("related") else [],
        "rule_effective": src.get("body_effective", {}).get("effective_date"),
        "distribution": res.get("distribution"),
        "resolved": res,
        "provenance": prov,
        "sources": src,
        "registry": row,
        "registry_rows": rows if len(rows) > 1 else None,
        "disagreements": disc,
        "extraction": {"method": pr.method, "ocr": ocr, "pages": pr.pages,
                       "blocks": len(pr.blocks), "chars": sum(len(b.text) for b in pr.blocks),
                       "warnings": pr.warnings, "page_headers": pr.page_headers,
                       "page_footers": pr.page_footers,
                       **({"mean_conf": pr.native.get("ocr", {}).get("mean_conf")} if ocr else {})},
        "native": {k: v for k, v in pr.native.items() if k not in ("about",)},
        "links": pr.links,
        "mentions": mentions(pr.blocks, doc_id),
        "text_sha1": text_sha1(pr.blocks),
    }
    return doc, pr.blocks



def write_snapshot(out, docs: list[dict], block_lines, versions: list[dict]) -> int:
    """Write documents/versions/blocks jsonl into `out`. Returns the number of blocks."""
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "documents.jsonl", "w", encoding="utf-8") as fh:
        for d in docs:
            fh.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")
    with open(out / "versions.jsonl", "w", encoding="utf-8") as fh:
        for v in versions:
            fh.write(json.dumps(v, ensure_ascii=False, default=str) + "\n")
    n = 0
    with open(out / "blocks.jsonl", "w", encoding="utf-8") as fh:
        for d, blocks in block_lines:
            for i, b in enumerate(blocks):
                bd = b.to_dict() if hasattr(b, "to_dict") else {k: v for k, v in b.items()
                                                                 if k not in ("block_id", "file_id", "version_id", "is_primary", "ord")}
                row = {"block_id": f"{d['file_id']}:{i:04d}", "file_id": d["file_id"],
                       "version_id": d["version_id"], "is_primary": d["is_primary"], "ord": i, **bd}
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                n += 1
    return n


def run(use_cache: bool = True) -> dict:
    t0 = time.time()
    STORE.mkdir(exist_ok=True)
    registry = reg.load()
    known_from = max((r.get("last_modified") or "") for rows in registry.values() for r in rows)
    files = sorted(p for p in CORPUS.rglob("*") if p.is_file() and not p.name.startswith("~$"))

    # pass 1: native files; pass 2: scanned PDFs, with a word model learned from pass 1
    parsed, scanned = {}, []
    for p in files:
        rel = reg.norm_path(p.relative_to(CORPUS).as_posix())
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        if p.suffix.lower() == ".pdf" and needs_ocr(pypdf.PdfReader(str(p))):
            scanned.append((p, rel, sha))
            continue
        parsed[rel] = (p, sha, parse_cached(p, sha, use_cache))
    set_vocab(WordModel.from_texts(b.text for _, _, pr in parsed.values() for b in pr.blocks))
    for p, rel, sha in scanned:      # raw OCR is cached in store/ocr_cache; layout is cheap, always redone
        parsed[rel] = (p, sha, parse(p))

    docs, block_lines = [], []
    for rel in sorted(parsed):
        p, sha, pr = parsed[rel]
        doc, blocks = build_doc(p, rel, sha, pr, registry.get(rel, []))
        docs.append(doc)
        block_lines.append((doc, blocks))

    versions, notes = build_versions(docs, registry, known_from)

    n_blocks = write_snapshot(STORE, docs, block_lines, versions)
    write_snapshot(STORE / "snapshots" / "base", docs, block_lines, versions)
    stats = {"files": len(docs), "versions": len(versions), "blocks": n_blocks,
             "seconds": round(time.time() - t0, 1), "known_from": known_from}
    from .report import write_report
    write_report(docs, versions, notes, stats, STORE / "ingest_report.md")
    with open(STORE / "lineage_notes.jsonl", "w", encoding="utf-8") as fh:
        for n in notes:
            fh.write(json.dumps(n, ensure_ascii=False, default=str) + "\n")
    return stats


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m policypilot.ingest")
    ap.add_argument("--no-cache", action="store_true", help="re-parse every file")
    a = ap.parse_args(argv)
    stats = run(use_cache=not a.no_cache)
    print(json.dumps(stats))


if __name__ == "__main__":
    main(sys.argv[1:])
