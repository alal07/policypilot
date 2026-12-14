"""Group files into logical versions, versions into lineages, and compute validity.

  file      one path in the corpus (364)
  version   one (doc_id, version) = the unit of citation. Several files can carry the
            same version (an archive copy, a _Versions copy, an unofficial shared-drive
            copy); one is primary, the rest are listed as copies.
  doc_key   one lineage across versions AND renumbering: DOP-211 v1, v2 and
            CPS-SOP-211 v1, v2 share doc_key CPS-SOP-211 (the newest ID).

valid_from = the version's resolved effective date
valid_to   = valid_from of the next version in its lineage (exclusive), else open.
Status columns are recorded for display but never used.
"""
from __future__ import annotations

import re
from collections import defaultdict

RULE_TYPES = {"policy", "agreement", "procedure", "job_aid", "work_instruction", "faq", "landing_page",
              "call_script", "letter_template", "reference_table"}
OVERLAY_TYPES = {"memo", "bulletin"}
RECORD_TYPES = {"minutes", "audit_report", "compliance_test", "qa_report", "risk_assessment",
                "vendor_review", "training", "email"}


def temporal_role(doc_type: str) -> str:
    if doc_type in RULE_TYPES:
        return "rule"
    if doc_type in OVERLAY_TYPES:
        return "overlay"
    if doc_type in RECORD_TYPES:
        return "record"
    return "unidentified"


class UnionFind:
    def __init__(self):
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def _tokens(t: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", (t or "").lower()))


def _id_num(doc_id: str) -> str | None:
    m = re.match(r"(?:DOP|CPS-SOP)-(\d{3})$", doc_id or "")
    return m.group(1) if m else None


def file_rank(doc: dict) -> tuple:
    """Lower is better when choosing a version's primary file."""
    flags = set(doc["path_flags"])
    return (doc["repo_tier"], "unofficial_copy" in flags, "archived_path" in flags,
            "version_store" in flags, doc["path"])


def build_versions(docs: list[dict], registry: dict[str, list[dict]], known_from: str) -> tuple[list[dict], list[dict]]:
    """Returns (versions, lineage_notes). Mutates docs: sets version_id / doc_key / role."""
    notes: list[dict] = []
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for d in docs:
        if d["doc_id"] and d["version"]:
            groups[(d["doc_id"], d["version"])].append(d)
        else:
            groups[("path:" + d["sha256"][:8], None)].append(d)

    versions: dict[str, dict] = {}
    for (doc_id, ver), files in groups.items():
        files.sort(key=file_rank)
        primary = files[0]
        vid = f"{doc_id}@v{ver}" if ver else doc_id
        copies = []
        for f in files[1:]:
            same = f["text_sha1"] == primary["text_sha1"]
            copies.append({"path": f["path"], "file_id": f["file_id"], "flags": f["path_flags"],
                           "text_identical": same})
            if not same:
                notes.append({"type": "copy_text_differs", "version_id": vid, "primary": primary["path"],
                              "copy": f["path"], "copy_flags": f["path_flags"]})
        for f in files:
            f["version_id"] = vid
            f["is_primary"] = f is primary
        official = [f for f in files if "unofficial_copy" not in f["path_flags"]]
        lifecycle = "normal" if official else "unofficial_copy"
        if official and all("archived_path" in f["path_flags"] for f in official):
            lifecycle = "archived_path"
        r = primary["resolved"]
        versions[vid] = {
            "version_id": vid,
            "doc_id": doc_id if ver else None,
            "version": ver,
            "doc_key": None,
            "title": r.get("title"),
            "doc_type": primary["doc_type"],
            "authority_tier": primary["authority_tier"],
            "repo_tier": min(f["repo_tier"] for f in files),
            "temporal_role": temporal_role(primary["doc_type"]),
            "source_system": primary["source_system"],
            "primary_path": primary["path"],
            "primary_file_id": primary["file_id"],
            "copies": copies,
            "has_file": True,
            "valid_from": r.get("effective_date") or r.get("issue_date"),
            "valid_from_source": primary["provenance"].get("effective_date")
                                 or (("issue_date:" + primary["provenance"]["issue_date"]) if r.get("issue_date") else None),
            "issue_date": r.get("issue_date"),
            "valid_to": None,
            "valid_to_reason": None,
            "known_from": known_from,
            "known_to": None,
            "lifecycle_flag": lifecycle,
            "status_in_doc": r.get("status"),
            "status_in_registry": (primary.get("registry") or {}).get("status") or None,
            "owner": primary.get("owner"),
            "supersedes": primary.get("supersedes", []),
            "rule_effective": primary.get("rule_effective"),
            "predecessor": None,
            "successor": None,
        }

    # registry rows that describe a version no file carries (e.g. XLS-APPROVAL v1)
    for path, rows in registry.items():
        for row in rows:
            if not (row.get("doc_id") and (row.get("version") or "").isdigit()):
                continue
            vid = f"{row['doc_id']}@v{int(row['version'])}"
            if vid in versions:
                continue
            from .metadata import doc_type_of
            t, tier = doc_type_of(row["doc_id"])
            versions[vid] = {
                "version_id": vid, "doc_id": row["doc_id"], "version": int(row["version"]), "doc_key": None,
                "title": row.get("title"), "doc_type": t, "authority_tier": tier, "repo_tier": None,
                "temporal_role": temporal_role(t), "source_system": row.get("source_system"),
                "primary_path": None, "primary_file_id": None, "copies": [], "has_file": False,
                "registry_path": path,
                "valid_from": row.get("effective_date") or None, "valid_from_source": "registry",
                "issue_date": None, "valid_to": None, "valid_to_reason": None,
                "known_from": known_from, "known_to": None, "lifecycle_flag": "registry_only",
                "status_in_doc": None, "status_in_registry": row.get("status") or None,
                "owner": {"name": row.get("owner"), "role": None, "raw": row.get("owner")} if row.get("owner") else None,
                "supersedes": [], "predecessor": None, "successor": None,
            }
            notes.append({"type": "registry_only_version", "version_id": vid, "path": path,
                          "detail": "registry describes a version whose file is not in the corpus "
                                    "(the file at this path is a later version)"})

    # ---- lineage: same doc_id => same lineage; explicit Supersedes/Replaces joins renumbered IDs
    uf = UnionFind()
    by_id: dict[str, list[dict]] = defaultdict(list)
    for v in versions.values():
        if v["doc_id"]:
            uf.find(v["doc_id"])
            by_id[v["doc_id"]].append(v)
    for v in versions.values():
        for ref in v["supersedes"]:
            if v["doc_id"] and ref["doc_id"] != v["doc_id"]:
                if ref["doc_id"] in by_id:
                    uf.union(ref["doc_id"], v["doc_id"])
                    notes.append({"type": "renumbering", "from": ref["doc_id"], "to": v["doc_id"],
                                  "evidence": f"{v['version_id']} control block Supersedes/Replaces"})
                else:
                    notes.append({"type": "supersedes_unknown_id", "version_id": v["version_id"], "ref": ref})
    # fallback: DOP-nnn <-> CPS-SOP-nnn with no explicit link, only when titles agree
    linked = {(n["from"], n["to"]) for n in notes if n["type"] == "renumbering"}
    for i in list(by_id):
        num = _id_num(i)
        if i.startswith("DOP-") and num and f"CPS-SOP-{num}" in by_id and uf.find(i) != uf.find(f"CPS-SOP-{num}"):
            a, b = by_id[i][0], by_id[f"CPS-SOP-{num}"][0]
            ta, tb = _tokens(a["title"]), _tokens(b["title"])
            jac = len(ta & tb) / max(1, len(ta | tb))
            if jac >= 0.6:
                uf.union(i, f"CPS-SOP-{num}")
                notes.append({"type": "renumbering_inferred", "from": i, "to": f"CPS-SOP-{num}",
                              "evidence": f"same number, title overlap {jac:.2f}; no Replaces row found"})
            else:
                notes.append({"type": "renumbering_rejected", "from": i, "to": f"CPS-SOP-{num}",
                              "evidence": f"title overlap {jac:.2f} < 0.6"})

    lineages: dict[str, list[dict]] = defaultdict(list)
    for v in versions.values():
        root = uf.find(v["doc_id"]) if v["doc_id"] else v["version_id"]
        lineages[root].append(v)

    for root, vs in lineages.items():
        # newest ID names the lineage (CPS-SOP-211 rather than DOP-211)
        def gen(v):
            return 1 if (v["doc_id"] or "").startswith("CPS-SOP-") else 0
        ordered = sorted(vs, key=lambda v: (v["valid_from"] or "9999-12-31", gen(v), v["version"] or 0))
        key = max(vs, key=lambda v: (gen(v), v["valid_from"] or "", v["version"] or 0))["doc_id"] or root
        for v in vs:
            v["doc_key"] = key
        if len(ordered) > 1 and vs[0]["temporal_role"] in ("rule", "overlay", "record", "unidentified"):
            for a, b in zip(ordered, ordered[1:]):
                a["successor"], b["predecessor"] = b["version_id"], a["version_id"]
                if a["valid_from"] and b["valid_from"]:
                    if b["valid_from"] > a["valid_from"]:
                        a["valid_to"], a["valid_to_reason"] = b["valid_from"], f"successor:{b['version_id']}"
                    else:
                        notes.append({"type": "same_day_successor", "a": a["version_id"], "b": b["version_id"],
                                      "date": a["valid_from"]})
                elif not b["valid_from"]:
                    notes.append({"type": "successor_without_date", "a": a["version_id"], "b": b["version_id"]})
        # version numbers should rise with dates inside one doc_id
        for i in {v["doc_id"] for v in vs if v["doc_id"]}:
            seq = [v for v in ordered if v["doc_id"] == i]
            nums = [v["version"] for v in seq]
            if nums != sorted(nums):
                notes.append({"type": "version_order_mismatch", "doc_id": i,
                              "order_by_date": [(v["version"], v["valid_from"]) for v in seq]})
        # declared Supersedes should match the computed predecessor
        for v in vs:
            for ref in v["supersedes"]:
                if ref.get("version"):
                    rid = f"{ref['doc_id']}@v{ref['version']}"
                    if v["predecessor"] and rid != v["predecessor"]:
                        notes.append({"type": "supersedes_mismatch", "version_id": v["version_id"],
                                      "declared": rid, "computed": v["predecessor"]})
    for v in versions.values():
        if not v["valid_from"]:
            notes.append({"type": "no_valid_from", "version_id": v["version_id"], "path": v["primary_path"]})
    for d in docs:
        v = versions[d["version_id"]]
        d["doc_key"] = v["doc_key"]
        d["temporal_role"] = v["temporal_role"]
    return sorted(versions.values(), key=lambda v: (v["doc_key"], v["valid_from"] or "", v["version"] or 0)), notes
