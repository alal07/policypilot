"""Agent parts that need no API call: tool dispatch, schemas, and the quote checker."""
import json

import pytest

from policypilot.index.build import DB

need_db = pytest.mark.skipif(not DB.exists(), reason="run python -m policypilot.index first")


@pytest.fixture(scope="module")
def searcher():
    from policypilot.index.search import Searcher
    return Searcher()


def test_tool_schemas_are_strict():
    from policypilot.agent.tools import TOOLS
    names = {t["name"] for t in TOOLS}
    assert {"search", "read_section", "document_info", "business_days", "check_case", "query_cases",
            "regulation", "submit_answer"} == names
    for t in TOOLS:
        s = t["input_schema"]
        assert t["strict"] and s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])


@need_db
def test_toolbox_search_and_section_register_spans(searcher):
    from policypilot.agent.tools import Toolbox
    box = Toolbox(searcher, "2026-11-23")
    out, err = box.run("search", {"query": "acknowledge every claim 1 business day", "mode": "rule", "as_of": "",
                                  "doc_ids": [], "k": 5})
    res = json.loads(out)
    assert not err and res["n"] == 5 and all(h["span_id"] in box.seen for h in res["hits"])
    out, err = box.run("read_section", {"span_id": res["hits"][0]["span_id"]})
    assert not err and json.loads(out)["spans"]


@need_db
def test_document_info_follows_renumbering_and_deleted_files(searcher):
    from policypilot.agent.tools import Toolbox
    box = Toolbox(searcher, "2026-11-23")
    info = json.loads(box.run("document_info", {"doc": "DOP-211", "as_of": ""})[0])
    vids = [v["version_id"] for v in info["versions"]]
    assert "DOP-211@v1" in vids and "CPS-SOP-211@v2" in vids
    assert [v["version_id"] for v in info["versions"] if v["in_force_on_as_of"]] == ["CPS-SOP-211@v2"]
    if searcher.con.execute("SELECT count(*) FROM tombstones").fetchone()[0]:
        t = json.loads(box.run("document_info", {"doc": "Provisional Credit Procedure FINAL", "as_of": ""})[0])
        assert t["deleted_files"] and t["deleted_files"][0]["was_version"] == "DOP-211@v2"


@need_db
def test_tool_errors_are_returned_not_raised(searcher):
    from policypilot.agent.tools import Toolbox
    box = Toolbox(searcher, "2026-11-23")
    out, err = box.run("read_section", {"span_id": "S999999999"})
    assert err and "unknown span_id" in json.loads(out)["error"]
    out, err = box.run("query_cases", {"sql": "DELETE FROM dispute_cases"})
    assert err


@need_db
def test_business_days_tool(searcher):
    from policypilot.agent.tools import Toolbox
    box = Toolbox(searcher, "2026-11-23")
    out, err = box.run("business_days", {"operation": "deadline", "date": "2026-11-25", "end_date": "", "n": 0,
                                         "rule": "reg_e_investigate", "regulation": ""})
    assert not err and json.loads(out)["due"] == "2026-12-10"


@need_db
def test_quote_checker(searcher):
    from policypilot.agent import verify
    sid = searcher.con.execute("SELECT span_id FROM spans s JOIN versions v USING(version_id) WHERE v.version_id = "
                               "'CPS-SOP-201@v1' AND raw_text LIKE 'Claims Intake must acknowledge every claim%'"
                               ).fetchone()[0]
    cites, problems = verify.check(searcher, [
        {"span_id": sid, "quote": "acknowledge every claim to the customer within 1 business day"},
        {"span_id": "S000000000", "quote": ""},                           # invented: dropped
        {"span_id": sid, "quote": "within 3 business days"},              # not in the span: whole span used
    ], as_of="2026-11-23", mode="rule", expand=False)
    assert [c["quote"] for c in cites] == ["acknowledge every claim to the customer within 1 business day",
                                           "Claims Intake must acknowledge every claim to the customer within 1 "
                                           "business day of receipt."]
    assert all(c["doc_id"] == "CPS-SOP-201" and c["version"] == 1 for c in cites)
    assert {p["problem"].split(":")[0] for p in problems} == {"unknown span_id", "quote not in span text"}
    exp, _ = verify.check(searcher, [{"span_id": sid, "quote": ""}], as_of="2026-11-23", mode="rule")
    assert {c["doc_id"] for c in exp} >= {"CPS-SOP-201", "CPS-SOP-225"}


def test_quote_folding():
    from policypilot.agent.verify import _locate
    text = "The customer’s notice is timely — within 60 days."
    assert _locate("customer's notice is timely - within", text) == "customer’s notice is timely — within"
    assert _locate("not there", text) is None


need_regs = pytest.mark.skipif(not (__import__("policypilot.tools.regulation", fromlist=["x"]).REG_DIR / "reg-e").exists(),
                               reason="data/real/regulations not present")


@need_regs
def test_regulation_paragraph_cites():
    from policypilot.tools import regulation as R
    cites = [p["cite"] for p in R.section("1005.11", "2026-11-23")["paragraphs"]]
    for c in ("1005.11(b)(1)(i)", "1005.11(c)(1)", "1005.11(c)(2)(i)(A)", "1005.11(c)(3)(ii)(C)", "1005.11(d)(2)"):
        assert c in cites
    d2 = [p["cite"] for p in R.section("1005.2", "2026-11-23")["paragraphs"]]
    assert "1005.2(i)" in d2 and "1005.2(m)" in d2 and "1005.2(b)(3)(i)(D)(1)" in d2    # (i) the letter, not roman
    hit = R.lookup("unable to complete investigation within 10 business days provisionally credit", "1005.11")
    assert hit["paragraphs"][0]["cite"] in ("1005.11(c)(2)", "1005.11(c)(2)(i)")


@need_regs
def test_reg_ref_checker():
    from policypilot.agent.verify import check_reg_refs
    refs, problems = check_reg_refs(["§ 1005.11(c)(1)", "12 CFR 1005.13", "1005.11(z)(9)", "Reg E", "1005.11(c)(1)"],
                                    "2026-11-23")
    assert refs == ["1005.11(c)(1)", "1005.13"]
    assert len(problems) == 2
