import json, db, assemble as a

ME = ["me@x.com"]


def setup():
    con = db.connect()
    cid = db.add_contact(con, "anna@firm.com", "Anna", status="active")
    other = db.add_contact(con, "bob@other.com", "Bob", status="active")
    e = {}
    e["old"] = db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "anna@firm.com", to=ME, subject="Budget", body="Old budget email. " + "x" * 50, thread_id="T1", names={"anna@firm.com": "Anna"})
    e["mid"] = db.add_email(con, "gmail", "2", "2026-01-02T10:00:00", "me@x.com", to=["anna@firm.com"], subject="Re: Budget", body="My answer on budget.", thread_id="T1")
    e["other_thread"] = db.add_email(con, "gmail", "3", "2025-12-01T10:00:00", "anna@firm.com", to=ME, subject="Dinner", body="Dinner in December.", thread_id="T0")
    e["after"] = db.add_email(con, "gmail", "4", "2026-03-01T10:00:00", "anna@firm.com", to=ME, subject="Later", body="LEAK after cutoff.", thread_id="T1")
    e["bob"] = db.add_email(con, "gmail", "5", "2026-01-01T09:00:00", "bob@other.com", to=ME, subject="Bob secret", body="BOBSECRET", thread_id="T9")
    db.set_global_rules(con, "GLOBAL: be brief.", effective_from="2025-01-01T00:00:00")
    db.set_contact_rules(con, cid, "CONTACT: formal tone.", effective_from="2025-06-01T00:00:00")
    db.add_upload(con, cid, "brief.txt", "UPLOAD text about the project.", created_at="2025-12-15T00:00:00")
    db.add_upload(con, cid, "future.txt", "FUTURE upload.", created_at="2026-04-01T00:00:00")
    db.add_memory_fact(con, cid, "2025-12-20T00:00:00", "Anna prefers mornings.")
    db.add_memory_fact(con, cid, "2026-05-01T00:00:00", "FUTURE fact.")
    k1 = db.add_commitment(con, cid, "Send the deck", opened_email_id=e["old"], direction="owed_by_me", opened_at="2026-01-01T10:00:00")
    k2 = db.add_commitment(con, cid, "Share the dinner menu", opened_email_id=e["other_thread"], direction="owed_to_me", opened_at="2025-12-01T10:00:00")
    k3 = db.add_commitment(con, cid, "Old note without a thread", direction="unknown", opened_at="2025-12-02T00:00:00")
    k4 = db.add_commitment(con, cid, "Resolved already", opened_email_id=e["old"], direction="owed_by_me", opened_at="2026-01-01T11:00:00")
    db.resolve_commitment(con, k4, resolved_email_id=e["mid"], resolved_at="2026-01-02T10:00:00")
    db.add_commitment(con, cid, "FUTURE commitment", opened_email_id=e["after"], opened_at="2026-03-01T10:00:00")
    s_other = db.start_session(con, cid, "T0")
    db.add_chat(con, s_other, "user", "Earlier chat: remember she likes short mails.", created_at="2025-12-05T00:00:00")
    s = db.start_session(con, cid, "T1")
    db.add_chat(con, s, "user", "Please be warm.", created_at="2026-01-10T00:00:00")
    inc = {"sent_at": "2026-02-01T10:00:00", "sender": "Anna <anna@firm.com>", "subject": "Re: Budget", "body": "Can you send the deck?", "thread_id": "T1"}
    return con, cid, e, s, inc


def test_sources_ordered_labelled_and_no_peeking():
    con, cid, e, s, inc = setup()
    r = a.assemble(con, cid, "anna@firm.com", inc, request="Make it short.", session_id=s, search_ids=[e["other_thread"], e["after"], e["bob"]], my_addresses=ME)
    u = r["user"]
    for must in ["GLOBAL: be brief.", "CONTACT: formal tone.", "UPLOAD text", "Anna prefers mornings", "Earlier chat: remember", "Old budget email",
                 "My answer on budget", "Can you send the deck?", "Please be warm.", "Make it short.", "Dinner in December"]:
        assert must in u, must
    for leak in ["LEAK", "FUTURE", "BOBSECRET", "Resolved already"]:
        assert leak not in u, leak
    pos = lambda t: u.index(t)
    # the order of M2 (the default): lowest precedence first, the search results before the contact rules and the email you answer
    assert pos("GLOBAL RULES") < pos("OTHER MEMORY") < pos("EARLIER CHATS") < pos("UPLOADED FILES") < pos("OPEN COMMITMENTS") \
        < pos("PAST EMAILS FOUND") < pos("CONTACT RULES") < pos("EARLIER EMAILS IN THIS THREAD") < pos("THE EMAIL YOU ARE REPLYING TO") \
        < pos("THIS CHAT SO FAR") < pos("YOUR LATEST REQUEST")
    assert r["version"] == "m2v11" and r["system"] == a.SYSTEM_M2V11        # the app's default prompt since M4
    assert "1. this chat and the latest request" in r["system"] and "8. global rules" in r["system"]
    assert "From YOU" in u and "From Anna" in u                                   # your own emails are marked


def test_commitments_split_by_thread():
    con, cid, e, s, inc = setup()
    u = a.assemble(con, cid, "anna@firm.com", inc, session_id=s)["user"]
    i = u.index("OPEN COMMITMENTS")
    i = u.index("\n", i)
    j = u.find("===", i)
    block = u[i:j]
    assert block.index("THIS THREAD") < block.index("OTHER THREAD") < block.index("NO THREAD")
    assert "Send the deck" in block.split("OTHER THREAD")[0] and "dinner menu" in block.split("OTHER THREAD")[1]
    assert "they owe you" in block and "you owe" in block


def test_budgets_cut_each_source_alone_and_rules_never_cut():
    con, cid, e, s, inc = setup()
    for i in range(30):
        db.add_email(con, "gmail", f"x{i}", f"2026-01-{3 + i // 3:02d}T{i % 3:02d}:00:00", "anna@firm.com", to=ME, subject=f"Mail {i}", body="word " * 200, thread_id="T1")
    db.set_contact_rules(con, cid, "CONTACT RULES LONG " + "r" * 20000, effective_from="2025-07-01T00:00:00")
    r = a.assemble(con, cid, "anna@firm.com", inc, session_id=s, budgets={"thread": 500, "uploads": 5, "memory": 1})
    aud = {x["source"]: x for x in r["audit"]}
    assert aud["thread"]["dropped"] > 0 and aud["thread"]["included"] < aud["thread"]["available"]
    assert "Mail 29" in r["user"] or "Mail 28" in r["user"]                       # newest kept, oldest dropped
    assert "Old budget email" not in r["user"]
    assert "[cut]" in r["user"]                                                  # the upload alone was cut to its budget
    assert aud["contact_rules"]["never_cut"] and "r" * 20000 in r["user"]
    assert aud["global_rules"]["never_cut"] and "GLOBAL: be brief." in r["user"]
    assert aud["past_chats"]["dropped"] == 0                                     # other sources not touched by the thread budget


def test_pure_deterministic_and_frozen_copy():
    con, cid, e, s, inc = setup()
    before_rows = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("emails", "chat_messages", "commitments", "uploads")}
    r1 = a.assemble(con, cid, "anna@firm.com", inc, request="Hi", session_id=s, search_ids=[e["other_thread"]])
    r2 = a.assemble(con, cid, "anna@firm.com", inc, request="Hi", session_id=s, search_ids=[e["other_thread"]])
    assert r1 == r2
    assert before_rows == {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before_rows}
    fz = a.freeze(r1, {"models": {"drafter": "m1"}, "searches": ["q"]})
    d = json.loads(fz)
    assert d["system"] == r1["system"] and d["user"] == r1["user"] and d["audit"] == r1["audit"]
    mid, v = db.save_draft(con, s, "model", "Draft body", prompt_copy=fz)
    assert json.loads(db.list_drafts(con, s)[-1]["prompt_copy"])["user"] == r1["user"]      # saved copy = what was sent
    text = a.render_audit(fz)
    assert "Models: drafter=m1" in text and "Searches by the model: q" in text and "(never cut)" in text
    assert "----- USER -----" in a.render_audit(fz, full=True)


def test_search_results_exclude_the_thread_itself_and_respect_the_cutoff():
    con, cid, e, s, inc = setup()
    r = a.assemble(con, cid, "anna@firm.com", inc, session_id=s, search_ids=[e["old"], e["other_thread"], e["after"]])
    aud = {x["source"]: x for x in r["audit"]}
    assert aud["past_emails"]["available"] == 1                                  # only the Dinner email: thread emails and later emails left out


def test_cost_meter_warns_caps_and_guards():
    spent = [0.0]
    m = a.CostMeter(lambda: spent[0])
    calls = []
    g = m.guard(lambda s, u: calls.append(1) or "ok")
    assert g("s", "u") == "ok" and m.warning() == ""
    spent[0] = 0.05
    assert m.warned and "$0.05" in m.warning() and g("s", "u") == "ok"
    spent[0] = 0.10
    try:
        g("s", "u"); assert False
    except a.CostCap as ex:
        assert "$0.10" in str(ex) and "best draft so far" in str(ex)
    assert len(calls) == 2                                                        # the capped call never started


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)


def test_no_check_variant_has_no_check_list(monkeypatch):
    import assemble
    assert "CHECK:" in assemble.SYSTEM and "---EMAIL---" in assemble.SYSTEM
    assert "CHECK:" not in assemble.SYSTEM_NOCHECK and "---EMAIL---" not in assemble.SYSTEM_NOCHECK
    assert "---RATIONALE---" in assemble.SYSTEM_NOCHECK
    assert assemble.SYSTEM_NOCHECK.endswith(assemble.SYSTEM.split("Rules for the facts")[1])  # same fact rules and final rule


def test_prompt_versions_choose_system_and_order(monkeypatch):
    con, cid, e, s, inc = setup()
    kw = dict(request="Make it short.", session_id=s, search_ids=[e["other_thread"]], my_addresses=ME)
    monkeypatch.delenv("ASSISTANT_PROMPT", raising=False)
    monkeypatch.delenv("ASSISTANT_NO_CHECK", raising=False)
    assert a.assemble(con, cid, "anna@firm.com", inc, **kw)["version"] == "m2v11"        # nothing asked for: the M4 default
    monkeypatch.setenv("ASSISTANT_PROMPT", "m2")
    assert a.assemble(con, cid, "anna@firm.com", inc, **kw)["version"] == "m2"           # the Milestone 3 prompt can still be asked for
    monkeypatch.delenv("ASSISTANT_PROMPT", raising=False)
    assert "---RATIONALE---" not in a.SYSTEM_M2 and "CHECK:" not in a.SYSTEM_M2        # the M2 prompt asks for the email only
    monkeypatch.setenv("ASSISTANT_NO_CHECK", "1")
    assert a.assemble(con, cid, "anna@firm.com", inc, **kw)["version"] == "nocheck"      # the older switch still works
    monkeypatch.setenv("ASSISTANT_PROMPT", "check")
    r = a.assemble(con, cid, "anna@firm.com", inc, **kw)
    assert r["version"] == "check" and r["system"] == a.SYSTEM
    u = r["user"]                                                                       # order for the prompt cache: search results after the email you answer
    assert u.index("CONTACT RULES") < u.index("THE EMAIL YOU ARE REPLYING TO") < u.index("PAST EMAILS FOUND") < u.index("YOUR LATEST REQUEST")
