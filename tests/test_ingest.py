"""Checks on store/ after `python -m policypilot.ingest`.

The expected values come from reading the documents themselves, not from the pipeline's output.
"""
import json

import pytest

from policypilot.ingest import metadata as md
from policypilot.ingest.ocr_layout import WordModel, respace
from policypilot.paths import STORE


def _load(name):
    # the base state (python -m policypilot.changes moves the live store/ on to the latest release)
    p = STORE / "snapshots" / "base" / name
    if not p.exists():
        p = STORE / name
    if not p.exists():
        pytest.skip(f"{name} missing: run python -m policypilot.ingest first")
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def docs():
    return _load("documents.jsonl")


@pytest.fixture(scope="module")
def versions():
    return {v["version_id"]: v for v in _load("versions.jsonl")}


# ---------------------------------------------------------------- unit: parsers
@pytest.mark.parametrize("s,want", [("2019-04-01", "2019-04-01"), ("January 1, 2025", "2025-01-01"),
                                    ("Mon, 13 Nov 2023 16:42:11 -0500", "2023-11-13"), ("TBD", None),
                                    ("1999-01-01", None)])
def test_parse_date(s, want):
    assert md.parse_date(s) == want


@pytest.mark.parametrize("s,want", [("1.0", 1), ("2", 2), ("Version 3", 3), ("v4", 4), ("", None), ("0", None)])
def test_parse_version(s, want):
    assert md.parse_version(s) == want


def test_parse_refs():
    assert md.parse_refs("POL-001 v1.0, effective 2017-03-01") == [{"doc_id": "POL-001", "version": 1}]
    assert md.parse_refs("None") == []
    assert md.parse_refs("DOP-211") == [{"doc_id": "DOP-211", "version": None}]


def test_canon_key_variants():
    for k in ["Effective / issued date", "Effective/Issued", "Effective Date"]:
        assert md.canon_key(k) == "effective_date"
    assert md.canon_key("Status at Issue") == "status"
    assert md.canon_key("Memo ID") == "doc_id"


def test_respace_restores_word_boundaries():
    wm = WordModel.from_texts(["compliance testing report number issue date version status final "
                               "needs improvement executive summary the review covered intake"] * 3)
    assert respace("ComplianceTesting", wm) == "Compliance Testing"
    assert respace("ReportNumber", wm) == "Report Number"
    assert respace("thereviewcoveredintake,", wm) == "the review covered intake,"


# ---------------------------------------------------------------- corpus-level
def test_every_file_ingested(docs):
    assert len(docs) == 364
    assert len({d["path"] for d in docs}) == 364


def test_every_file_has_text(docs):
    empty = [d["path"] for d in docs if d["extraction"]["chars"] < 200]
    assert not empty, empty


def test_seven_scanned_reports_ocrd(docs):
    ocr = sorted(d["doc_id"] for d in docs if d["extraction"]["ocr"])
    assert ocr == ["CT-2018-01", "CT-2020-02", "CT-2023-03", "CT-2025-02", "IA-2021-07", "IA-2025-02", "QA-RPT-2025"]


def test_eval_cited_versions_exist(versions):
    """Every (doc_id, version) cited by the public eval must be a version in the store."""
    from policypilot.paths import ROOT
    p = ROOT / "eval" / "questions_public.jsonl"
    if not p.exists():
        pytest.skip("eval file not present")
    cited = {(c["doc_id"], c["version"]) for l in p.read_text(encoding="utf-8").splitlines()
             for c in json.loads(l)["citations"]}
    # release-feed versions arrive later (change feed phase), not in the base corpus
    later = {("CPS-SOP-211", 3), ("OB-2026-21", 1), ("OB-2026-21", 2), ("OB-2026-21", 3), ("MEMO-2026-11", 1)}
    missing = sorted(f"{d}@v{v}" for d, v in cited - later if f"{d}@v{v}" not in versions)
    assert not missing, missing


# ---------------------------------------------------------------- known lineages
def test_dop211_renumbered_to_cps_sop_211(versions):
    chain = ["DOP-211@v1", "DOP-211@v2", "CPS-SOP-211@v1", "CPS-SOP-211@v2"]
    for vid in chain:
        assert versions[vid]["doc_key"] == "CPS-SOP-211", vid
    v1 = versions["DOP-211@v1"]
    assert v1["valid_from"] == "2017-03-01"
    assert v1["valid_to"] == versions["DOP-211@v2"]["valid_from"]
    assert versions["DOP-211@v2"]["valid_to"] == versions["CPS-SOP-211@v1"]["valid_from"]


def test_q030_dop211_v1_in_force_2019(versions):
    def in_force(v, d):
        return v["valid_from"] and v["valid_from"] <= d and (v["valid_to"] is None or d < v["valid_to"])
    live = [vid for vid, v in versions.items() if v["doc_key"] == "CPS-SOP-211" and in_force(v, "2019-06-15")]
    assert live == ["DOP-211@v1"]


def test_escalation_matrix_v3_shared_drive_then_v4(versions):
    v3, v4 = versions["XLS-ESC@v3"], versions["XLS-ESC@v4"]
    assert v3["doc_key"] == v4["doc_key"]
    assert v3["valid_to"] == v4["valid_from"] == "2023-06-05"
    assert v3["repo_tier"] == 3 and v4["repo_tier"] == 1


def test_registry_only_version_for_approval_matrix(versions):
    v1 = versions["XLS-APPROVAL@v1"]
    assert v1["has_file"] is False and v1["valid_to"] == versions["XLS-APPROVAL@v2"]["valid_from"]


def test_wiki_page_history(versions):
    assert versions["JA-114@v1"]["valid_to"] == versions["JA-114@v2"]["valid_from"] == "2021-09-01"


def test_status_never_drives_validity(versions):
    # DOP-211 v1 prints "Active" but is not open-ended
    v = versions["DOP-211@v1"]
    assert v["status_in_doc"] == "Active" and v["valid_to"] is not None


def test_eval_quotes_findable():
    """Regression guard: base-corpus eval quotes found verbatim (after whitespace/quote folding)
    inside one block or across adjacent blocks of the cited version. Baseline 187 of 193;
    the misses are 2 OCR documents and 1 multi-row table quote."""
    import subprocess, sys
    from policypilot.paths import ROOT
    if not (ROOT / "eval" / "questions_public.jsonl").exists():
        pytest.skip("eval file not present")
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_eval_quotes.py")],
                         capture_output=True, text=True, encoding="utf-8").stdout
    counts = {l.split()[0]: int(l.split()[1]) for l in out.splitlines()[1:6]}
    assert counts["block"] + counts["doc"] >= 187, out[:400]
