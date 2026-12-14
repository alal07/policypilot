"""Change-feed processor: rejection, idempotency, event semantics, and the per-state checks."""
import json
import shutil

import pytest

from policypilot.changes import apply as ch
from policypilot.paths import ROOT

R1 = ROOT / "changes" / "release-01_2026-11-25"
need_data = pytest.mark.skipif(not R1.exists() or not (ch.SNAPSHOTS / "base" / "documents.jsonl").exists(),
                               reason="needs changes/ and python -m policypilot.ingest")


def test_correction_and_justification_rules():
    corr = {"doc_id": "OB-2026-21", "supersedes": {"doc_id": "OB-2026-21", "version": 1},
            "comment": "Correction: QuickSend claims are NOT eligible"}
    new = {"doc_id": "CPS-SOP-211", "supersedes": {"doc_id": "CPS-SOP-211", "version": 2},
           "comment": "Auto-provisional credit threshold raised (OB-2026-21)."}
    assert ch.is_correction(corr) and not ch.is_correction(new)
    assert ch.justified_by(new) == ["OB-2026-21"]
    assert ch.justified_by({"doc_id": None, "comment": "Unofficial copy of legacy DOP-211 v2 removed (MEMO-2026-11)."}) \
        == ["MEMO-2026-11"]


@need_data
def test_tampered_release_is_rejected(tmp_path):
    bad = tmp_path / R1.name
    shutil.copytree(R1, bad)
    f = next(bad.rglob("*.docx"))
    b = bytearray(f.read_bytes())
    b[len(b) // 2] ^= 0xFF
    f.write_bytes(bytes(b))
    with pytest.raises(ch.ReleaseRejected, match="sha256 mismatch"):
        ch.verify(bad, ch.read_events(bad))
    ch.verify(R1, ch.read_events(R1))          # the original passes


@need_data
def test_apply_release_is_idempotent_and_leaves_input_untouched():
    base = ch.load_base()
    n_docs = len(base["docs"])
    once, log1 = ch.apply_release(base, R1)
    assert len(base["docs"]) == n_docs                      # worked on a copy
    assert [r["outcome"] for r in log1] == ["applied", "applied"]
    twice, log2 = ch.apply_release(once, R1)
    assert [r["outcome"] for r in log2] == ["skipped", "skipped"]
    assert json.dumps(once["docs"], sort_keys=True, default=str) == json.dumps(twice["docs"], sort_keys=True, default=str)


@need_data
def test_future_dated_version_does_not_end_predecessor_early():
    state, _ = ch.apply_release(ch.load_base(), R1)
    versions, _ = ch.finish(state)
    v = {x["version_id"]: x for x in versions}
    assert v["CPS-SOP-211@v2"]["valid_to"] == "2026-12-01"          # v3's effective date, not the 11-25 event date
    assert v["CPS-SOP-211@v3"]["valid_from"] == "2026-12-01"
    assert v["CPS-SOP-211@v3"]["known_from"] == "2026-11-25T09:00:00-05:00"
    assert v["OB-2026-21@v1"]["rule_effective"] == "2026-12-01"


def test_per_state_checks():
    """scripts/check_changes.py: 37 checks over base / r1 / r2 / r3 (needs python -m policypilot.changes)."""
    import subprocess, sys
    if not (ch.SNAPSHOTS / "release-03_2026-11-28" / "index.sqlite").exists():
        pytest.skip("run python -m policypilot.changes first")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_changes.py")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout
