"""The DMS registry export: one or more rows per file path, often incomplete.

365 rows for 364 files: 'Approval Authority Matrix.xlsx' has a v1 (superseded) and a
v2 (active) row for the same path. Blank status / effective_date / doc_id / version
are common, so the registry is a fallback source, never the authority.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from collections import defaultdict

from ..paths import REGISTRY


def norm_path(p: str) -> str:
    return unicodedata.normalize("NFC", p.replace("\\", "/")).strip()


def load(path=REGISTRY) -> dict[str, list[dict]]:
    by_path: dict[str, list[dict]] = defaultdict(list)
    with open(path, encoding="utf-8", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            row = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
            raw_id = row.get("doc_id") or ""
            m = re.fullmatch(r"(.+)-v(\d+)", raw_id)          # 'XLS-ESC-v4' -> XLS-ESC, version 4
            if m:
                row["doc_id_raw"] = raw_id
                row["doc_id"] = m.group(1)
                row["version"] = row.get("version") or m.group(2)
            row["row"] = i
            by_path[norm_path(row["path"])].append(row)
    return dict(by_path)


def pick(rows: list[dict], version: int | None) -> dict | None:
    """The row describing this file's version (several rows can share a path)."""
    if not rows:
        return None
    if version is not None:
        for r in rows:
            if r.get("version") and r["version"].isdigit() and int(r["version"]) == version:
                return r
    active = [r for r in rows if (r.get("status") or "").lower() == "active"]
    return (active or rows)[-1]
