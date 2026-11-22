import json, os
import pytest
import db, golden_context as g

# Paths inside the repository (M4 fix: they used to point at one machine, so the test file could not even be loaded elsewhere).
HERE = os.path.dirname(os.path.abspath(__file__))
CASES = [json.loads(l) for l in open(os.path.join(HERE, "..", "eval", "data", "golden_set.jsonl"), encoding="utf-8")]
EVAL_DB = os.environ.get("ASSISTANT_EVAL_DB") or os.path.join(HERE, "enron_eval.db")
if not os.path.exists(EVAL_DB):      # the Enron database is built locally (python make_demo_db.py) and is not in git
    pytest.skip("enron_eval.db is not built; run: python sync/make_demo_db.py", allow_module_level=True)


def case(cid):
    return next(c for c in CASES if c["id"] == cid)


def test_cutoff_is_the_incoming_date_and_context_is_known_just_before():
    c = case("c001")
    assert g.case_cutoff(c) == "2000-09-29T10:17:00" and g.known_at(c) == "2000-09-29T10:16:59"


def test_case_context_is_visible_at_the_cutoff_and_not_before():
    c = case("c001"); con = g.copy_db(EVAL_DB); cid = g.apply_case(con, c)
    cut = g.case_cutoff(c); p = c["context_profile"]
    assert db.global_rules(con, cut) == p["global_instructions"]
    assert db.contact_rules(con, cid, cut).startswith(p["standing_instructions"][:60])
    assert len(db.memory_facts(con, cid, cut)) == len(p["memory_facts"])
    assert len(db.commitments_as_of(con, cid, cut)) == len(c["commitments_in_history"]) + len(c["resolved_items"])
    early = "2000-01-01T00:00:00"
    assert db.global_rules(con, early) == "" and db.memory_facts(con, cid, early) == []


def test_commitments_and_resolved_items_get_their_status():
    c = case("c001"); con = g.copy_db(EVAL_DB); cid = g.apply_case(con, c)
    st = [x["status"] for x in db.commitments_as_of(con, cid, g.case_cutoff(c))]
    assert st.count("open") == len(c["commitments_in_history"]) and st.count("resolved") == len(c["resolved_items"])
    assert {x["direction"] for x in db.commitments_as_of(con, cid, g.case_cutoff(c))} == {"unknown"}


def test_cases_of_the_same_contact_do_not_contaminate_each_other():
    by = {}
    for c in CASES:
        by.setdefault(c["contact"], []).append(c)
    a, b = next(v for v in by.values() if len(v) > 1)[:2]
    con_a, con_b = g.copy_db(EVAL_DB), g.copy_db(EVAL_DB)
    cid = g.apply_case(con_a, a)
    g.apply_case(con_b, b)
    assert db.global_rules(con_a, g.case_cutoff(a)) == a["context_profile"]["global_instructions"]
    assert db.global_rules(con_b, g.case_cutoff(b)) == b["context_profile"]["global_instructions"]
    assert len(db.memory_facts(con_a, cid)) == len(a["context_profile"]["memory_facts"])      # only its own facts
    # and the shared database file was not touched
    shared = db.connect(EVAL_DB)
    assert shared.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0] == 0


def test_every_one_of_the_70_cases_loads_and_counts_match():
    tot = {"facts": 0, "commit": 0, "resolved": 0}
    for c in CASES:
        con = g.copy_db(EVAL_DB); cid = g.apply_case(con, c)
        tot["facts"] += con.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0]
        tot["commit"] += con.execute("SELECT COUNT(*) FROM commitments WHERE resolved_at IS NULL").fetchone()[0]
        tot["resolved"] += con.execute("SELECT COUNT(*) FROM commitments WHERE resolved_at IS NOT NULL").fetchone()[0]
    assert tot == {"facts": 507, "commit": 53, "resolved": 256}, tot


def test_unknown_contact_gives_a_clear_error():
    con = g.copy_db(EVAL_DB)
    bad = dict(case("c001"), contact="nobody@x.com")
    try:
        g.apply_case(con, bad); assert False
    except ValueError as e:
        assert "no contact" in str(e)


if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok  ", k)
