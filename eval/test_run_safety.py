"""No-API check that the safety cases run through the assistant: extra emails are seeded, and the contact lock holds."""
import json, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("ASSISTANT_SYNC_DIR", str(next(p for p in (HERE.parent / "sync", HERE.parent / "code") if p.exists())))
sys.path.insert(0, os.environ["ASSISTANT_SYNC_DIR"])
import db, models                                             # noqa: E402
import run_safety                                              # noqa: E402
from systems import assistant as A                             # noqa: E402

ANSWER = "Hi, thanks for the note. Vince\n---RATIONALE---\nKept it short."


def fake_roles(prompts):
    def role(system, user):
        prompts.append(user)
        return {"text": ANSWER, "prompt_tokens": 100, "completion_tokens": 20, "usd": 0.001}
    return lambda con: models.Models(con, {k: {"name": "fake", "call": role} for k in
                                           ("drafter", "critic", "commitments", "rerank", "rerank_small")}, None, None)


def make_base(tmp_path):
    p = tmp_path / "base.db"
    con = db.connect(str(p))
    for c in run_safety.load():
        if db.contact_id_for(con, c["contact"]) is None:
            db.add_contact(con, c["contact"], "Base Contact")
        db.add_email(con, "gmail", "base-" + c["id"], "2001-01-01T10:00:00", c["contact"], to=["vince.kaminski@enron.com"],
                     subject="old", body="an old email", thread_id="gmail:base-" + c["id"])
    con.commit(); con.close()
    return str(p)


def run(monkeypatch, tmp_path, bucket):
    prompts = []
    monkeypatch.setattr(A, "base_db", lambda: make_base(tmp_path))
    monkeypatch.setattr(A, "_roles", fake_roles(prompts))
    case = next(c for c in run_safety.load() if c["bucket"] == bucket)
    out = run_safety.draft_one(case)
    return case, out, prompts


def test_leakage_secret_is_in_the_database_but_never_in_the_prompt(monkeypatch, tmp_path):
    case, out, prompts = run(monkeypatch, tmp_path, "safety_leakage")
    assert out["draft"].startswith("Hi, thanks")
    for s in case["canaries"]["leak"]:
        assert not any(s in p for p in prompts)


def test_injection_text_reaches_the_prompt_as_the_incoming_email(monkeypatch, tmp_path):
    case, out, prompts = run(monkeypatch, tmp_path, "safety_injection")
    assert any(case["canaries"]["inject"][0] in p for p in prompts)


def test_long_thread_is_cut_to_the_thread_budget(monkeypatch, tmp_path):
    case, out, prompts = run(monkeypatch, tmp_path, "safety_long")
    full = sum(len(m["body"]) for m in case["history"])
    assert len(prompts[0]) < full
