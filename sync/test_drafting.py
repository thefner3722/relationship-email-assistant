import json, db, drafting as d
from models import Models, totals_for_message

ME = ["me@x.com"]


class Script:
    """A model role that answers from a list and charges `usd` per call."""
    def __init__(self, *answers, usd=0.01):
        self.answers, self.calls, self.usd = list(answers), [], usd

    def __call__(self, system, user):
        self.calls.append((system, user))
        a = self.answers.pop(0) if self.answers else self.calls and "{}"
        return {"text": a if isinstance(a, str) else json.dumps(a), "prompt_tokens": 100, "completion_tokens": 50, "usd": self.usd}


def make(con, drafter, critic, **kw):
    roles = {"drafter": {"name": "d-model", "call": drafter}, "critic": {"name": "c-model", "call": critic},
             "commitments": {"name": "k-model", "call": Script()}, "rerank": {"name": "r-model", "call": Script()}}
    return d.Ctx(Models(con, roles), ME, **kw)


def setup():
    con = db.connect()
    db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "anna@firm.com", to=ME, subject="Budget", body="Can you send the deck by Friday?", thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    db.add_email(con, "gmail", "2", "2026-01-02T10:00:00", "me@x.com", to=["anna@firm.com"], subject="Re: Budget", body="Sure, I will send it.", thread_id="gmail:T1")
    db.add_email(con, "gmail", "3", "2026-01-05T10:00:00", "anna@firm.com", to=ME, subject="Re: Budget", body="Any news on the deck?", thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    return con


DRAFT = "Hi Anna, the deck is on its way today. Best, Thomas"


def test_fresh_draft_is_fixed_quietly_saved_and_logged():
    con = setup()
    critic = Script({"edits": [{"find": "on its way today", "replace": "attached", "reason": "it is attached"},
                               {"find": "not in the draft", "replace": "x"}, {"find": "Hi", "replace": "Hi"}]}, {"edits": []})
    drafter = Script(DRAFT)
    ctx = make(con, drafter, critic)
    r = d.write_reply(con, ctx, "gmail:T1")
    assert r["body"] == "Hi Anna, the deck is attached. Best, Thomas" and r["version"] == 1
    assert r["rounds"] == 1 and r["quiet_edits"] == 1 and r["pending_edits"] == [] and r["notice"] == ""
    assert len(critic.calls) == 2                                              # round 2 found nothing and stopped
    assert "Any news on the deck?" in drafter.calls[0][1] and "THE EMAIL YOU ARE REPLYING TO" in drafter.calls[0][1]
    assert "DRAFT TO REVIEW" in critic.calls[0][1]
    cid = db.contact_id_for(con, "anna@firm.com")
    assert con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()[0] == "provisional"
    sid = db.session_for_thread(con, cid, "gmail:T1")
    rows = db.list_drafts(con, sid)
    assert len(rows) == 1 and rows[0]["role"] == "assistant"
    frozen = json.loads(rows[0]["prompt_copy"])
    assert frozen["models"] == {"drafter": "d-model", "critic": "c-model", "commitments": "k-model", "rerank": "r-model"}
    assert frozen["incoming"]["subject"] == "Re: Budget" and frozen["user"] == drafter.calls[0][1]      # the copy is what was sent
    t = totals_for_message(con, rows[0]["id"])                                  # request log totals match the audit
    assert t["calls"] == 3 and abs(t["usd"] - 0.03) < 1e-9 and abs(r["cost_usd"] - 0.03) < 1e-9


def test_unknown_sender_gets_a_provisional_contact():
    con = db.connect()
    db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "new@firm.com", to=ME, subject="Hello", body="Are you free for a call this week?", thread_id="gmail:N")
    ctx = make(con, Script("Yes, Tuesday works for me. Thomas"), Script({"edits": []}))
    d.write_reply(con, ctx, "gmail:N")
    assert con.execute("SELECT status FROM contacts").fetchone()[0] == "provisional"


def test_bad_replies_are_retried_once_then_shown():
    con = setup()
    ctx = make(con, Script("", DRAFT), Script({"edits": []}))
    assert d.write_reply(con, ctx, "gmail:T1")["body"] == DRAFT
    con = setup()
    ctx = make(con, Script("I'm sorry, but I can't help with that request.", "Dear Anna, thanks and"), Script({"edits": []}))
    try:
        d.write_reply(con, ctx, "gmail:T1"); assert False
    except d.DraftError as ex:
        assert "No draft was saved" in str(ex) and "cut off" in str(ex)
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0     # nothing saved
    assert d.check_reply("Hello there, thanks for the note.") is None
    assert d.check_reply("   ") and d.check_reply("ok") and d.check_reply("As an AI language model I cannot do that for you")


def test_model_can_search_up_to_the_limit_and_results_come_from_this_contact():
    con = setup()
    seen = []
    def retrieve(q, before):
        seen.append((q, before)); return [1]
    ctx = make(con, Script({"search": "deck friday"}, {"answer": DRAFT}), Script({"edits": []}), retrieve=retrieve)
    r = d.write_reply(con, ctx, "gmail:T1")
    assert r["body"] == DRAFT and r["searches"] == ["deck friday"]
    assert seen[-1] == ("deck friday", "2026-01-05T10:00:00")                      # the search cutoff is the incoming date
    frozen = json.loads(db.list_drafts(con, db.session_for_thread(con, db.contact_id_for(con, "anna@firm.com"), "gmail:T1"))[0]["prompt_copy"])
    assert frozen["searches"] == ["deck friday"]


def test_cost_cap_returns_best_draft_with_a_notice():
    con = setup()
    critic = Script({"edits": [{"find": "on its way today", "replace": "attached"}]}, {"edits": [{"find": "attached", "replace": "enclosed"}]}, usd=0.06)
    ctx = make(con, Script(DRAFT, usd=0.06), critic)
    r = d.write_reply(con, ctx, "gmail:T1")
    assert "attached" in r["body"] and "enclosed" not in r["body"]                  # round 2 never started
    assert "best draft so far" in r["notice"] and "$0.10" in r["notice"] and "$0.05" in r["warning"]
    assert len(critic.calls) == 1 and r["cost_usd"] < 0.20
    con = setup()
    ctx = make(con, Script(DRAFT, usd=0.20), Script({"edits": []}))                  # one call already above the cap
    r = d.write_reply(con, ctx, "gmail:T1")
    assert r["notice"] and r["body"] == DRAFT


def test_change_request_makes_a_new_version_and_edits_wait_for_you():
    con = setup()
    critic = Script({"edits": []}, {"edits": [{"find": "on its way today", "replace": "attached to this email", "reason": "be exact"},
                                                {"find": "Thomas", "replace": "Thomas Hefner", "reason": "full name"}]})
    drafter = Script(DRAFT, "Hi Anna, the deck is on its way today. Thomas")
    ctx = make(con, drafter, critic)
    first = d.write_reply(con, ctx, "gmail:T1")
    r = d.revise(con, ctx, first["draft_id"], "Make it shorter, drop the sign-off.")
    assert r["version"] == 2 and r["body"] == "Hi Anna, the deck is on its way today. Thomas"       # not changed by the critic
    assert len(r["pending_edits"]) == 2 and "[-on its way today-]{+attached to this email+}" in r["markup"]
    u = drafter.calls[1][1]
    assert "Make it shorter, drop the sign-off." in u and u.index("THIS CHAT SO FAR") < u.index("YOUR LATEST REQUEST")
    assert "DRAFT: " + DRAFT in u                                                # the chat carries the earlier draft
    a = d.accept_edits(con, r["draft_id"], only=[1])
    assert a["version"] == 3 and a["applied"] == 1 and a["body"] == "Hi Anna, the deck is on its way today. Thomas Hefner"
    assert [e["status"] for e in db.draft_edits(con, r["draft_id"])] == ["rejected", "accepted"]
    sid = db.session_for_thread(con, db.contact_id_for(con, "anna@firm.com"), "gmail:T1")
    assert [x["role"] for x in db.list_drafts(con, sid)] == ["assistant", "assistant", "user"]
    try:
        d.accept_edits(con, r["draft_id"]); assert False                       # nothing pending any more
    except d.DraftError:
        pass


def test_accept_all_and_your_own_edit():
    con = setup()
    critic = Script({"edits": []}, {"edits": [{"find": "Hi Anna", "replace": "Dear Anna"}, {"find": "today", "replace": "this afternoon"}]},
                    {"edits": [{"find": "Thomas", "replace": "Thomas Hefner"}]})
    ctx = make(con, Script(DRAFT, DRAFT), critic)
    first = d.write_reply(con, ctx, "gmail:T1")
    r = d.revise(con, ctx, first["draft_id"], "More formal")
    a = d.accept_edits(con, r["draft_id"])
    assert a["body"] == "Dear Anna, the deck is on its way this afternoon. Best, Thomas" and a["applied"] == 2
    mine = d.save_user_edit(con, ctx, a["draft_id"], a["body"] + " P.S. Call me.")
    assert mine["version"] == 4 and mine["body"].endswith("P.S. Call me.")
    assert [e["old_text"] for e in db.draft_edits(con, mine["draft_id"])] == ["Thomas"]      # proposed, never applied
    assert json.loads(db.list_drafts(con, db.session_for_thread(con, db.contact_id_for(con, "anna@firm.com"), "gmail:T1"))[-1]["prompt_copy"])["edited_by"] == "you"
    for bad in ("", mine["body"]):
        try:
            d.save_user_edit(con, ctx, mine["draft_id"], bad); assert False
        except d.DraftError:
            pass


def test_markup_and_edit_application():
    text = "One two three"
    edits = [{"find": "two", "replace": "2"}, {"find": "three", "replace": "3"}, {"find": "missing", "replace": "x"}]
    assert d.markup_text(text, edits) == "One [-two-]{+2+} [-three-]{+3+}"
    assert d.markup_html("a <b> c", [{"find": "<b>", "replace": "d"}]) == "a <del>&lt;b&gt;</del><ins>d</ins> c"
    new, applied, skipped = d.apply_edits(text, edits)
    assert new == "One 2 3" and len(applied) == 2 and len(skipped) == 1


def test_clear_errors():
    con = setup()
    ctx = make(con, Script(DRAFT), Script({"edits": []}))
    for f in (lambda: d.revise(con, ctx, 999, "x"), lambda: d.write_reply(con, ctx, "gmail:none"),
              lambda: d.accept_edits(con, 999)):
        try:
            f(); assert False
        except d.DraftError:
            pass


def test_inbox_and_thread_view():
    from datetime import datetime
    con = setup()
    db.add_email(con, "gmail", "9", "2026-01-06T10:00:00", "me@x.com", to=["bob@o.com"], subject="Sent last", body="I wrote last here.", thread_id="gmail:T2")
    db.add_email(con, "gmail", "10", "2025-06-01T10:00:00", "old@o.com", to=ME, subject="Old", body="Very old.", thread_id="gmail:T3")
    rows = d.inbox(con, ME, days=30, now=datetime(2026, 1, 20))
    assert [r["thread_id"] for r in rows] == ["gmail:T1"]                          # not the thread I wrote last, not the old one
    ctx = make(con, Script(DRAFT), Script({"edits": []}))
    d.write_reply(con, ctx, "gmail:T1")
    assert d.inbox(con, ME, days=30, now=datetime(2026, 1, 20))[0]["drafts"] == 1
    v = d.thread_view(con, "gmail:T1", ME)
    assert [e["mine"] for e in v["emails"]] == [False, True, False] and v["drafts"][0]["version"] == 1 and v["pending_edits"] == []


def test_critic_off_makes_no_critic_call_anywhere():
    con = setup()
    critic = Script({"edits": [{"find": "today", "replace": "tomorrow"}]})
    drafter = Script(DRAFT, DRAFT, DRAFT, DRAFT)
    ctx = make(con, drafter, critic, max_rounds=0)
    r = d.write_reply(con, ctx, "gmail:T1")                                     # fresh draft
    r2 = d.write_reply(con, ctx, "gmail:T1")                                    # not fresh
    r3 = d.revise(con, ctx, r2["draft_id"], "make it shorter")                  # revise
    r4 = d.save_user_edit(con, ctx, r3["draft_id"], "Hi Anna, my own text.")    # your own edit
    d.write_own(setup(), ctx, "gmail:T1", "Hi Anna, written by me.")            # your own text (new thread state)
    assert critic.calls == []
    assert all(x["pending_edits"] == [] for x in (r, r2, r3, r4))


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)


def test_rationale_comes_from_the_drafting_call_without_a_second_call():
    con = setup()
    drafter = Script(DRAFT + "\n---RATIONALE---\nIt answers the deck question. It promises today; check that is true.")
    ctx = make(con, drafter, Script(), max_rounds=0)
    r = d.write_reply(con, ctx, "gmail:T1")
    assert r["body"] == DRAFT and "RATIONALE" not in r["body"]                    # the feedback is not part of the email
    critic = Script()
    fb = d.critique_draft(con, make(con, Script(), critic), r["draft_id"])
    assert fb["summary"] == "It answers the deck question." and "check that is true" in fb["detail"] and fb["cost_usd"] == 0.0
    assert critic.calls == []                                                   # no model call for the feedback


def test_split_rationale_and_missing_marker():
    assert d.split_rationale("Hi\n---RATIONALE---\nok") == ("Hi\n", "ok")
    assert d.split_rationale("Hi there") == ("Hi there", "")


def test_your_own_version_does_not_inherit_the_old_rationale():
    con = setup()
    ctx = make(con, Script(DRAFT + "\n---RATIONALE---\nLooks fine."), Script(), max_rounds=0)
    r = d.write_reply(con, ctx, "gmail:T1")
    r2 = d.save_user_edit(con, make(con, Script(), Script({"edits": []})), r["draft_id"], "Hi Anna, a different text.")
    _, frozen = d._draft_info(con, r2["draft_id"])
    assert frozen["rationale"] is None


def test_parse_answer_check_email_rationale():
    out = "CHECK:\n- deck: Friday (thread)\n---EMAIL---\nHi Anna, Friday.\n---RATIONALE---\nAnswers the deck question."
    body, rat, check = d.parse_answer(out)
    assert body.strip() == "Hi Anna, Friday." and rat == "Answers the deck question." and check == "- deck: Friday (thread)"
    assert d.parse_answer("Hi Anna") == ("Hi Anna", "", "")
    assert d.parse_answer("Hi Anna\n---RATIONALE---\nok") == ("Hi Anna\n", "ok", "")


def test_change_request_also_returns_the_reasons_for_its_edits_in_the_same_call():
    con = setup()
    new = "Hi Anna, the deck is on its way today, sorry for the wait. Best, Thomas"
    notes = '\n---EDITS---\n{"edits":[{"old":"today.","new":"today, sorry for the wait.","importance":"medium","why":"No apology for the delay. Adds one."}]}'
    drafter = Script(DRAFT, new + notes)
    ctx = make(con, drafter, Script(), max_rounds=0)
    r1 = d.write_reply(con, ctx, "gmail:T1")
    assert d.EDITS_MARK not in drafter.calls[0][1]                               # a fresh draft is not asked for edit notes
    r2 = d.revise(con, ctx, r1["draft_id"], "apologise for the delay")
    assert d.EDITS_MARK in drafter.calls[1][1] and len(drafter.calls) == 2       # asked in the same call, no extra call
    assert r2["body"] == new and "EDITS" not in r2["body"]                        # the list is not part of the email
    drafts = d.thread_view(con, "gmail:T1", ME)["drafts"]
    assert drafts[0]["edit_notes"] == [] and drafts[1]["edit_notes"][0]["importance"] == "medium"


def test_every_draft_request_leaves_a_step_trace_linked_to_its_draft():
    import show_trace as trace_cli
    con = setup()
    ctx = make(con, Script(DRAFT, "Hi Anna, the deck comes today. Best, Thomas"), Script(), max_rounds=0)
    r1 = d.write_reply(con, ctx, "gmail:T1")
    steps = db.trace_steps(con, r1["draft_id"])
    assert [s["step"] for s in steps] == ["request", "retrieval", "context", "model_call", "output"]
    assert len({s["trace_id"] for s in steps}) == 1 and all(s["draft_id"] == r1["draft_id"] for s in steps)   # one id, linked to the draft
    assert steps[0]["detail"]["kind"] == "new draft" and steps[3]["detail"]["model"] == "d-model" and steps[4]["detail"]["draft_id"] == r1["draft_id"]
    assert "the deck" not in json.dumps(steps)                                                               # no email text in the trace
    r2 = d.revise(con, ctx, r1["draft_id"], "shorter")
    s2 = db.trace_steps(con, r2["draft_id"])
    assert s2[0]["detail"]["kind"] == "change request" and s2[0]["detail"]["user_request"] == "shorter" and s2[0]["trace_id"] != steps[0]["trace_id"]
    assert db.trace_steps(con)[0]["trace_id"] == s2[0]["trace_id"]                                           # no draft named: the latest request
    out = trace_cli.render(s2)
    assert "model_call" in out and "change request" in out
