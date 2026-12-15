"""Apply the change releases (changes/release-NN_<date>/events.jsonl) on top of the base store.

    python -m policypilot.changes                  # replay every release on top of the base snapshot
    python -m policypilot.changes --through release-02_2026-11-27
    python -m policypilot.changes --no-index       # skip rebuilding the SQLite indexes

Inputs:   store/snapshots/base/{documents,versions,blocks}.jsonl   (written by python -m policypilot.ingest)
Outputs:  store/snapshots/<release>/{documents,versions,blocks,tombstones,events_applied}.jsonl
          store/snapshots/<release>/index.sqlite                     (one index per state, for before/after eval)
          store/{documents,versions,blocks,tombstones}.jsonl + store/policypilot.sqlite  (latest state)
          submission/changes_applied.md                              (the log of what was done)

How each action is handled (design: docs/architecture/CHANGE_FEED_PLAN.md):
  UPSERT  sha256 is checked first; a mismatch rejects the whole release and leaves the store as it was.
          The bytes currently at the target path are archived to store/versions/<doc>/v<n>/ and that
          older version is kept (it stays citable for its own dates). The new file is parsed with the
          same adapters as the corpus; the event is a metadata source ranked after the document itself
          and before the registry. Version validity is recomputed over the whole lineage, so CPS-SOP-211
          v2 now ends on v3's own effective date (2026-12-01), not on the day the event arrived.
  correction  (an UPSERT whose comment starts "Correction", superseding the same doc_id)
          The replaced version gets known_to = emitted_at: it drops out of default search but is kept
          for "what did we know on <date>" questions. The correcting version inherits the first
          version's valid_from: a correction restates the document, it does not start a new one.
  RETIRE  valid_to = effective_from, lifecycle_flag = retired. Spans are kept for history, so the page
          is still found for earlier dates.
  DELETE  the file and its blocks are removed (it can never be retrieved again); a tombstone keeps
          the path, hash, what it was a copy of, and the reason.
Every event's doc IDs in its comment become `justified_by` (e.g. MEMO-2026-11 for the RETIRE).
Events are applied in (emitted_at, event_id) order. Event IDs already applied are skipped, so
applying a release twice changes nothing.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

from ..ingest import registry as reg
from ..ingest.adapters import parse
from ..ingest.lineage import build_versions
from ..ingest.pipeline import build_doc, write_snapshot
from ..paths import CORPUS, ROOT, STORE

CHANGES = ROOT / "changes"
SNAPSHOTS = STORE / "snapshots"
ARCHIVE = STORE / "versions"
ID_IN_TEXT = re.compile(r"\b(?:CPS-SOP|DOP|POL|MEMO|OB|WI|JA|CT|IA|PAGE)-[A-Z0-9-]*\d[A-Z0-9-]*\b")


class ReleaseRejected(Exception):
    pass


# ---------------------------------------------------------------------------------------- state

def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def load_base() -> dict:
    base = SNAPSHOTS / "base"
    if not (base / "documents.jsonl").exists():
        raise SystemExit("store/snapshots/base is missing: run python -m policypilot.ingest first")
    docs = _jsonl(base / "documents.jsonl")
    blocks: dict[str, list[dict]] = {}
    for b in _jsonl(base / "blocks.jsonl"):
        blocks.setdefault(b["file_id"], []).append(b)
    return {"docs": docs, "blocks": blocks, "tombstones": [], "applied": [], "overrides": [],
            "known_from": max(v["known_from"] for v in _jsonl(base / "versions.jsonl"))}


def releases() -> list[Path]:
    return sorted(p for p in CHANGES.glob("release-*") if (p / "events.jsonl").exists())


def read_events(rel_dir: Path) -> list[dict]:
    evs = _jsonl(rel_dir / "events.jsonl")
    return sorted(evs, key=lambda e: (e["emitted_at"], e["event_id"]))


# --------------------------------------------------------------------------------------- checks

def verify(rel_dir: Path, events: list[dict]) -> None:
    """Reject the release before touching anything if a file is missing or its hash is wrong."""
    for e in events:
        if e["action"] != "UPSERT":
            continue
        f = rel_dir / "files" / e["target_path"]
        if not f.exists():
            raise ReleaseRejected(f"{e['event_id']}: file missing: {e['target_path']}")
        got = hashlib.sha256(f.read_bytes()).hexdigest()
        if got != e["sha256"]:
            raise ReleaseRejected(f"{e['event_id']}: sha256 mismatch for {e['target_path']} "
                                  f"(event {e['sha256'][:12]}…, file {got[:12]}…)")


def is_correction(e: dict) -> bool:
    sup = e.get("supersedes") or {}
    return bool(sup and sup.get("doc_id") == e.get("doc_id")
                and (e.get("comment") or "").lower().startswith("correction"))


def justified_by(e: dict) -> list[str]:
    """The memos / bulletins named in the event comment: the documents that authorise the change.
    (Other IDs in the comment, such as the procedure a deleted file was a copy of, are not authority.)"""
    own = e.get("doc_id")
    return sorted({m for m in ID_IN_TEXT.findall(e.get("comment") or "")
                   if m != own and m.startswith(("MEMO-", "OB-"))})


# --------------------------------------------------------------------------------------- events

def _file_on_disk(d: dict) -> Path:
    return ROOT / d["source_file"] if d.get("source_file") else CORPUS / d["path"]


def _live_at(state: dict, path: str) -> dict | None:
    for d in state["docs"]:
        if d["path"] == path and "replaced_at_path" not in d["path_flags"]:
            return d
    return None


def apply_upsert(state: dict, rel_dir: Path, e: dict) -> dict:
    path = reg.norm_path(e["target_path"])
    f = rel_dir / "files" / e["target_path"]
    out = {"archived": None}
    old = _live_at(state, path)
    if old:
        if old["sha256"] == e["sha256"]:
            return {"outcome": "no-op", "details": "same bytes already at path"}
        # keep the older version: archive its bytes and mark that the path now holds something newer
        dest = ARCHIVE / (old["doc_id"] or "unidentified") / f"v{old['version']}" / Path(path).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_file_on_disk(old), dest)
        old["path_flags"] = old["path_flags"] + ["replaced_at_path"]
        old["archived_to"] = dest.relative_to(ROOT).as_posix()
        old["replaced_by_event"] = e["event_id"]
        out["archived"] = f"{old['version_id']} → {old['archived_to']}"
    corr = is_correction(e)
    eff = e["effective_from"]
    if corr:
        # a correction restates the document: it is in force from when the first version was
        first = min((d for d in state["docs"] if d["doc_id"] == e["doc_id"] and d.get("effective_date")),
                    key=lambda d: d["effective_date"], default=None)
        if first:
            eff = first["effective_date"]
    pr = parse(f)
    ev_src = {"doc_id": e["doc_id"], "version": e["version"], "title": e["title"], "effective_date": eff}
    file_id = "f" + hashlib.sha1(f"{path}#{e['event_id']}".encode("utf-8")).hexdigest()[:10]
    doc, blocks = build_doc(f, path, e["sha256"], pr, [], extra_src={"change_event": ev_src}, file_id=file_id)
    if doc["doc_id"] != e["doc_id"] or doc["version"] != e["version"]:
        doc["disagreements"].append({"field": "doc_id/version", "chosen": f"{doc['doc_id']} v{doc['version']}",
                                     "others": {"change_event": f"{e['doc_id']} v{e['version']}"},
                                     "note": "file and event disagree; the file wins"})
    doc["source_file"] = f.relative_to(ROOT).as_posix()
    doc["change_event"] = {"event_id": e["event_id"], "emitted_at": e["emitted_at"], "correction": corr,
                           "comment": e.get("comment"), "effective_from": e["effective_from"]}
    doc["disagreements"] = [x for x in doc["disagreements"] if x.get("field") != "registry"]
    state["docs"].append(doc)
    state["blocks"][file_id] = [b.to_dict() for b in blocks]
    state["overrides"].append({"event": e, "version_id": f"{doc['doc_id']}@v{doc['version']}", "correction": corr})
    out.update(outcome="applied", version_id=f"{doc['doc_id']}@v{doc['version']}", correction=corr,
               blocks=len(blocks), valid_from=eff, rule_effective=doc.get("rule_effective"))
    return out


def apply_retire(state: dict, e: dict) -> dict:
    vid = f"{e['doc_id']}@v{e['version']}"
    if not any(d.get("doc_id") == e["doc_id"] and d.get("version") == e["version"] for d in state["docs"]):
        return {"outcome": "rejected", "details": f"{vid} not in store"}
    state["overrides"].append({"event": e, "version_id": vid})
    return {"outcome": "applied", "version_id": vid}


def apply_delete(state: dict, e: dict) -> dict:
    path = reg.norm_path(e["target_path"])
    hit = [d for d in state["docs"] if d["path"] == path]
    if not hit:
        return {"outcome": "no-op", "details": "path not in store"}
    for d in hit:
        state["docs"].remove(d)
        n = len(state["blocks"].pop(d["file_id"], []))
        state["tombstones"].append({
            "path": path, "file_id": d["file_id"], "sha256": d["sha256"], "was_version": d["version_id"],
            "was_primary": d["is_primary"], "text_identical_to_primary": not d["is_primary"]
            and d["text_sha1"] == next((x["text_sha1"] for x in state["docs"]
                                        if x.get("version_id") == d["version_id"] and x["is_primary"]), None),
            "deleted_at": e["effective_from"], "event_id": e["event_id"], "reason": e.get("comment"),
            "justified_by": justified_by(e), "blocks_removed": n})
    return {"outcome": "applied", "removed": [d["version_id"] for d in hit]}


def finish(state: dict) -> tuple[list[dict], list[dict]]:
    """Rebuild versions over the whole lineage, then lay the event facts on top."""
    registry = reg.load()
    versions, notes = build_versions(state["docs"], registry, state["known_from"])
    by_id = {v["version_id"]: v for v in versions}
    # make every replaced-at-path file a non-primary-ranked one, but keep its version
    for o in state["overrides"]:
        e, v = o["event"], by_id.get(o["version_id"])
        if v is None:
            continue
        if e["action"] == "UPSERT":
            v["known_from"] = e["emitted_at"]
            v["change_event"] = e["event_id"]
            v["is_correction"] = o["correction"]
            if o["correction"]:
                old = by_id.get(f"{e['supersedes']['doc_id']}@v{e['supersedes']['version']}")
                if old:
                    old["known_to"] = e["emitted_at"]
                    old["known_to_reason"] = f"corrected_by:{v['version_id']} ({e['event_id']})"
                    v["corrects"] = old["version_id"]
                    v["valid_from_source"] = f"change_event:correction_inherits_first_version_date"
        elif e["action"] == "RETIRE":
            v["valid_to"] = e["effective_from"]
            v["valid_to_reason"] = f"retired:{e['event_id']}"
            v["lifecycle_flag"] = "retired"
            v["retired_by"] = {"event_id": e["event_id"], "justified_by": justified_by(e),
                               "reason": e.get("comment")}
    for t in state["tombstones"]:
        v = by_id.get(t["was_version"])
        if v:
            v.setdefault("deleted_copies", []).append({"path": t["path"], "event_id": t["event_id"],
                                                       "justified_by": t["justified_by"]})
    return versions, notes


# ---------------------------------------------------------------------------------------- driver

def apply_release(state: dict, rel_dir: Path) -> tuple[dict, list[dict]]:
    """Returns (new state, event log). Works on a copy: a rejected release leaves `state` as it was."""
    events = read_events(rel_dir)
    verify(rel_dir, events)
    new = copy.deepcopy(state)
    log = []
    for e in events:
        row = {"event_id": e["event_id"], "action": e["action"], "doc": e.get("doc_id") or e.get("title"),
               "version": e.get("version"), "emitted_at": e["emitted_at"], "effective_from": e["effective_from"],
               "justified_by": justified_by(e), "comment": e.get("comment")}
        if e["event_id"] in new["applied"]:
            row.update(outcome="skipped", details="already applied")
        elif e["action"] == "UPSERT":
            row.update(apply_upsert(new, rel_dir, e))
        elif e["action"] == "RETIRE":
            row.update(apply_retire(new, e))
        elif e["action"] == "DELETE":
            row.update(apply_delete(new, e))
        else:
            row.update(outcome="rejected", details=f"unknown action {e['action']}")
        if row["outcome"] in ("applied", "no-op"):
            new["applied"].append(e["event_id"])
        log.append(row)
    return new, log


def save(state: dict, out: Path, log: list[dict] | None = None) -> list[dict]:
    versions, notes = finish(state)
    block_lines = [(d, state["blocks"].get(d["file_id"], [])) for d in state["docs"]]
    write_snapshot(out, state["docs"], block_lines, versions)
    with open(out / "tombstones.jsonl", "w", encoding="utf-8") as fh:
        for t in state["tombstones"]:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    if log is not None:
        with open(out / "events_applied.jsonl", "w", encoding="utf-8") as fh:
            for r in log:
                fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    with open(out / "state.json", "w", encoding="utf-8") as fh:
        json.dump({"applied": state["applied"], "overrides": [{"event_id": o["event"]["event_id"],
                   "version_id": o["version_id"]} for o in state["overrides"]]}, fh, indent=1)
    return versions


def run(through: str | None = None, index: bool = True) -> list[dict]:
    from .report import write_report
    t0 = time.time()
    state = load_base()
    if ARCHIVE.exists():
        shutil.rmtree(ARCHIVE)
    summary, prev_versions = [], _jsonl(SNAPSHOTS / "base" / "versions.jsonl")
    for rel_dir in (releases() if through != "none" else []):     # "none": base corpus only
        name = rel_dir.name
        try:
            state, log = apply_release(state, rel_dir)
        except ReleaseRejected as err:
            summary.append({"release": name, "status": "REJECTED", "error": str(err), "events": []})
            print(f"{name}: REJECTED: {err}", file=sys.stderr)
            break
        out = SNAPSHOTS / name
        versions = save(state, out, log)
        summary.append({"release": name, "status": "OK", "events": log,
                        "diff": diff_versions(prev_versions, versions)})
        prev_versions = versions
        if through and name.startswith(through):
            break
    # the latest state becomes the live store
    for f in ("documents.jsonl", "versions.jsonl", "blocks.jsonl", "tombstones.jsonl"):
        src = (SNAPSHOTS / summary[-1]["release"] / f) if summary and summary[-1]["status"] == "OK" \
            else (SNAPSHOTS / "base" / f)
        if src.exists():
            shutil.copy2(src, STORE / f)
    if index:
        from ..index import build as ib
        for s in ["base"] + [x["release"] for x in summary if x["status"] == "OK"]:
            d = SNAPSHOTS / s
            ib.run(d, d / "index.sqlite")
        ib.run()
    # a partial build (--through) must not overwrite the submitted log of all releases
    write_report(summary, ROOT / "submission" / "changes_applied.md" if not through
                 else STORE / "changes_applied_partial.md")
    print(json.dumps({"releases": [(s["release"], s["status"], len(s["events"])) for s in summary],
                      "seconds": round(time.time() - t0, 1)}))
    return summary


def diff_versions(before: list[dict], after: list[dict]) -> list[dict]:
    keys = ("valid_from", "valid_to", "known_from", "known_to", "lifecycle_flag")
    b = {v["version_id"]: v for v in before}
    out = []
    for v in after:
        o = b.pop(v["version_id"], None)
        if o is None:
            out.append({"version_id": v["version_id"], "change": "added",
                        **{k: v.get(k) for k in ("valid_from", "valid_to", "known_from", "rule_effective")}})
            continue
        ch = {k: (o.get(k), v.get(k)) for k in keys if o.get(k) != v.get(k)}
        cp = ({c["path"] for c in o.get("copies", [])}, {c["path"] for c in v.get("copies", [])})
        if cp[0] != cp[1]:
            ch["copies_removed"] = sorted(cp[0] - cp[1])
        if ch:
            out.append({"version_id": v["version_id"], "change": "changed", **ch})
    for vid in b:
        out.append({"version_id": vid, "change": "removed"})
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m policypilot.changes")
    ap.add_argument("--through", help="stop after this release (name prefix); 'none' = base corpus only")
    ap.add_argument("--no-index", action="store_true")
    a = ap.parse_args(argv)
    run(a.through, index=not a.no_index)


if __name__ == "__main__":
    main(sys.argv[1:])
