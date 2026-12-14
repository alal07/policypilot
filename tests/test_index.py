"""Checks on the search index (store/policypilot.sqlite, built by `python -m policypilot.index`)."""
import pytest

from policypilot.index.build import DB
from policypilot.index.spans import split_sentences, tokens


def test_sentence_splitter_keeps_abbreviations():
    t = ("This Policy binds Harborline Bank, N.A. requirements apply. E.g. a claim goes to CPS-SOP-219. "
         "The customer, i.e. the cardholder, is notified under 12 CFR 1005.11(c). Version 2.0 applies.")
    got = [t[s:e] for s, e in split_sentences(t)]
    assert got == ["This Policy binds Harborline Bank, N.A. requirements apply.",
                   "E.g. a claim goes to CPS-SOP-219.",
                   "The customer, i.e. the cardholder, is notified under 12 CFR 1005.11(c).",
                   "Version 2.0 applies."]


def test_tokens_keep_identifiers_whole_and_in_parts():
    t = tokens("CPS-SOP-211 cites 12 CFR 1005.11(c)(2) for $7,800.")
    for want in ["cps-sop-211", "cps", "211", "1005.11(c)(2)", "1005", "$7,800", "800"]:
        assert want in t


@pytest.fixture(scope="module")
def searcher():
    if not DB.exists():
        pytest.skip("run python -m policypilot.index first")
    from policypilot.index.search import Searcher
    return Searcher()


def test_rule_mode_returns_only_versions_in_force(searcher):
    hits = searcher.search("provisional credit business day decide", as_of="2019-06-15", k=50)
    assert hits
    for h in hits:
        assert h.valid_from <= "2019-06-15" and (h.valid_to is None or "2019-06-15" < h.valid_to), h.version_id
    assert not any(h.doc_id == "CPS-SOP-211" for h in hits)


def test_record_mode_sees_history(searcher):
    hits = searcher.search("provisional credit decide business day", mode="record", k=200,
                           doc_ids=["DOP-211", "CPS-SOP-211"])
    assert {"DOP-211@v1", "CPS-SOP-211@v2"} <= {h.version_id for h in hits}


def test_in_force_lineage(searcher):
    assert [v["version_id"] for v in searcher.in_force("2019-06-15", "CPS-SOP-211")] == ["DOP-211@v1"]
    assert [v["version_id"] for v in searcher.in_force("2026-11-23", "CPS-SOP-211")] == ["CPS-SOP-211@v2"]


def test_identical_copies_not_indexed_twice(searcher):
    n = searcher.con.execute("SELECT count(*) FROM files WHERE indexed = 0").fetchone()[0]
    deleted = searcher.con.execute("SELECT count(*) FROM tombstones").fetchone()[0]
    # three shared-drive Legacy copies + the wiki original of JA-121; release 02 deletes one Legacy copy
    assert n + deleted == 4


def test_q001_sentence_found_with_question(searcher):
    hits = searcher.search("How quickly must Claims Intake acknowledge a new dispute claim to the customer?",
                           as_of="2026-11-23", k=10)
    assert any("acknowledge every claim to the customer within 1 business day" in h.raw_text for h in hits)


def test_retrieval_recall_floor():
    """Regression guard for scripts/eval_retrieval.py (raw question as query, rule mode).
    Baseline 2026-12-14: q@20 = 71%, c@20 = 66%."""
    import subprocess, sys
    from policypilot.paths import ROOT
    if not (ROOT / "eval" / "questions_public.jsonl").exists() or not DB.exists():
        pytest.skip("eval file or index missing")
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_retrieval.py")],
                         capture_output=True, text=True, encoding="utf-8").stdout
    row = next(l for l in out.splitlines() if l.startswith("ALL")).split()
    c20, q20 = float(row[7]), float(row[12])
    assert c20 >= 64 and q20 >= 69, out
