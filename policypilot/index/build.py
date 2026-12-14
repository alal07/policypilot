"""Build store/policypilot.sqlite from the ingest outputs.

    python -m policypilot.index

Tables: versions, files, sections, spans, span_fts (FTS5: body, head, title).
Only one copy of identical text is indexed: non-primary files whose text equals
the primary file's are recorded in `files` but get no spans.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from collections import defaultdict

from ..paths import STORE
from .spans import build as build_spans, norm, tokens

DB = STORE / "policypilot.sqlite"

SCHEMA = """
CREATE TABLE versions (
  version_id TEXT PRIMARY KEY, doc_key TEXT, doc_id TEXT, version INTEGER, title TEXT,
  doc_type TEXT, authority_tier INTEGER, repo_tier INTEGER, temporal_role TEXT, source_system TEXT,
  primary_path TEXT, has_file INTEGER, valid_from TEXT, valid_to TEXT, valid_to_reason TEXT,
  known_from TEXT, known_to TEXT, lifecycle_flag TEXT, status_in_doc TEXT, status_in_registry TEXT,
  owner_name TEXT, predecessor TEXT, successor TEXT, json TEXT);
CREATE INDEX v_key ON versions(doc_key, valid_from);
CREATE INDEX v_valid ON versions(valid_from, valid_to);
CREATE TABLE files (
  file_id TEXT PRIMARY KEY, path TEXT, version_id TEXT, is_primary INTEGER, indexed INTEGER,
  format TEXT, ocr INTEGER, path_flags TEXT);
CREATE TABLE sections (
  section_id INTEGER PRIMARY KEY, file_id TEXT, version_id TEXT, ord INTEGER,
  heading_path TEXT, loc TEXT, text TEXT);
CREATE INDEX sec_file ON sections(file_id, ord);
CREATE TABLE spans (
  rowid INTEGER PRIMARY KEY, span_id TEXT UNIQUE, file_id TEXT, version_id TEXT, section_id INTEGER,
  block_id TEXT, kind TEXT, raw_text TEXT, norm_text TEXT, text_hash TEXT,
  char_start INTEGER, char_end INTEGER, loc TEXT, ocr INTEGER, meta TEXT);
CREATE INDEX sp_version ON spans(version_id);
CREATE INDEX sp_hash ON spans(text_hash);
CREATE VIRTUAL TABLE span_fts USING fts5(
  body, head, title, content='',
  tokenize = "unicode61 remove_diacritics 2 tokenchars '-.$,/()''%'");
CREATE VIRTUAL TABLE section_fts USING fts5(
  body, head, title, content='',
  tokenize = "unicode61 remove_diacritics 2 tokenchars '-.$,/()''%'");
CREATE VIRTUAL TABLE span_vocab USING fts5vocab(span_fts, 'row');
CREATE TABLE tombstones (path TEXT, was_version TEXT, deleted_at TEXT, event_id TEXT, json TEXT);
"""


SRC = STORE


def _jsonl(name):
    with open(SRC / name, encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def run(src=None, db=None) -> dict:
    """Index the jsonl files in `src` (default store/) into `db` (default store/policypilot.sqlite)."""
    global SRC, DB
    SRC, DB = (src or STORE), (db or STORE / "policypilot.sqlite")
    t0 = time.time()
    tmp = DB.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)

    versions = {v["version_id"]: v for v in _jsonl("versions.jsonl")}
    con.executemany(
        "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(v["version_id"], v["doc_key"], v["doc_id"], v["version"], v["title"], v["doc_type"],
          v["authority_tier"], v["repo_tier"], v["temporal_role"], v["source_system"], v["primary_path"],
          int(v["has_file"]), v["valid_from"], v["valid_to"], v["valid_to_reason"], v["known_from"],
          v["known_to"], v["lifecycle_flag"], v["status_in_doc"], v["status_in_registry"],
          (v.get("owner") or {}).get("name"), v["predecessor"], v["successor"],
          json.dumps(v, ensure_ascii=False)) for v in versions.values()])

    docs = {d["file_id"]: d for d in _jsonl("documents.jsonl")}
    primary_text = {d["version_id"]: d["text_sha1"] for d in docs.values() if d["is_primary"]}
    blocks_by_file = defaultdict(list)
    for b in _jsonl("blocks.jsonl"):
        blocks_by_file[b["file_id"]].append(b)

    n_span = n_sec = 0
    fts_rows, span_rows, sec_rows = [], [], []
    for fid, d in docs.items():
        indexed = d["is_primary"] or d["text_sha1"] != primary_text.get(d["version_id"])
        con.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,?)",
                    (fid, d["path"], d["version_id"], int(d["is_primary"]), int(indexed), d["format"],
                     int(d["extraction"]["ocr"]), ",".join(d["path_flags"])))
        if not indexed:
            continue
        v = versions[d["version_id"]]
        title = " ".join(filter(None, [v["doc_id"], v["title"], d["path"].rsplit("/", 1)[-1]]))
        sections, spans = build_spans(blocks_by_file[fid])
        sec_ids = []
        for s in sections:
            cur = con.execute("INSERT INTO sections (file_id, version_id, ord, heading_path, loc, text) VALUES (?,?,?,?,?,?)",
                              (fid, d["version_id"], s["section_ord"], " > ".join(s["heading_path"]), s["loc"], s["text"]))
            sec_ids.append(cur.lastrowid)
            n_sec += 1
            sec_rows.append((cur.lastrowid, " ".join(tokens(s["text"])), " ".join(tokens(" ".join(s["heading_path"]))),
                             " ".join(tokens(title))))
        for sp in spans:
            n_span += 1
            sec = sections[sp["section_ord"]]
            nt = norm(sp["raw_text"])
            meta = {k: sp[k] for k in ("cells", "header", "sent_no") if sp.get(k) not in (None, [], 0)}
            span_rows.append((n_span, f"S{n_span:06d}", fid, d["version_id"], sec_ids[sp["section_ord"]],
                              sp["block_id"], sp["kind"], sp["raw_text"], nt,
                              hashlib.sha1(nt.encode("utf-8")).hexdigest(), sp["char_start"], sp["char_end"],
                              sp["loc"], int(sp["ocr"]), json.dumps(meta, ensure_ascii=False) if meta else None))
            head = " ".join(sec["heading_path"])
            fts_rows.append((n_span, " ".join(tokens(sp["raw_text"])), " ".join(tokens(head)), " ".join(tokens(title))))
    con.executemany("INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", span_rows)
    con.executemany("INSERT INTO span_fts (rowid, body, head, title) VALUES (?,?,?,?)", fts_rows)
    if (SRC / "tombstones.jsonl").exists():
        con.executemany("INSERT INTO tombstones VALUES (?,?,?,?,?)",
                        [(t["path"], t["was_version"], t["deleted_at"], t["event_id"], json.dumps(t, ensure_ascii=False))
                         for t in _jsonl("tombstones.jsonl")])
    con.executemany("INSERT INTO section_fts (rowid, body, head, title) VALUES (?,?,?,?)", sec_rows)
    con.execute("INSERT INTO span_fts(span_fts) VALUES('optimize')")
    con.execute("INSERT INTO section_fts(section_fts) VALUES('optimize')")
    con.commit()
    con.close()
    if DB.exists():
        DB.unlink()
    tmp.rename(DB)
    return {"versions": len(versions), "files": len(docs), "sections": n_sec, "spans": n_span,
            "seconds": round(time.time() - t0, 1), "db": str(DB)}


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m policypilot.index")
    ap.add_argument("--snapshot", help="index store/snapshots/<name> into store/snapshots/<name>/index.sqlite")
    a = ap.parse_args(argv)
    if a.snapshot:
        d = STORE / "snapshots" / a.snapshot
        print(json.dumps(run(d, d / "index.sqlite")))
    else:
        print(json.dumps(run()))


if __name__ == "__main__":
    main(sys.argv[1:])
