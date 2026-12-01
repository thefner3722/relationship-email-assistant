"""Context assembly: everything the model sees when it writes a draft, collected, labelled, ordered and cut to fit.

assemble(...) is a pure function of the database (it only reads). Same database and same inputs give the same prompt.
It is rebuilt every time you return to a thread.

Precedence, highest first (decided in the design document):
  this chat and latest request, contact rules, past emails, commitments, uploads, past chats (other threads),
  other memory, global rules.
Cutting to fit: each source has its own budget. Nothing is cut because of its precedence.
Contact rules and global rules are never cut. The incoming email is shown in full up to a large cap.

Also here: CostMeter, the $0.05 warning and $0.10 hard cap for one draft request.
"""
import os
import json
import db

CHARS_PER_TOKEN = 4
DEFAULT_BUDGETS = {          # in tokens (a guess of 4 characters per token)
    "thread": 12000,         # earlier emails in this thread
    "past_emails": 12000,    # emails found by search
    "uploads": 8000,
    "past_chats": 4000,      # chats on other threads with this contact
    "commitments": 3000,
    "memory": 2000,
    "chat": 6000,            # earlier messages of this chat
}
EMAIL_CAP = 3000             # characters of one email body shown in thread or search results
INCOMING_CAP = 12000

PRECEDENCE = ["this chat and the latest request", "contact rules", "past emails", "commitments", "uploads",
              "past chats (other threads)", "other memory", "global rules"]

SYSTEM = """You write email replies for the user, in the user's voice, to the incoming email below.
Answer in three parts, in this order, with these exact markers:
CHECK: list every date, price, name, fact and promise your reply will state or commit to, each with where in the context it comes
from (quote a few words). If nothing in the context says it outright (your own inference or a guess does not count), write NONE next to it and leave it out of the email. A promise to do something new, such as check, ask, send or call, needs a source that says the user will do it.
---EMAIL---
the email body: no subject line and no notes inside it.
---RATIONALE---
one to three short sentences that explain why you wrote it this way: what you answered, which facts, rules or commitments from the
context you relied on, and anything you were unsure of or left out. If a point is a guess, say so.

The context has labelled sections. When sections disagree, follow the one that comes first in this order:
""" + "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE, 1)) + """

Rules for the facts: use only what is in the context. Do not invent dates, prices, promises or names.
Open commitments in this thread must be addressed in the reply (done, or a clear next step).
Commitments from other threads and past emails are background; use them only if relevant.
If you lack a fact, say so plainly in the draft rather than guessing.
Make no commitment the context does not support (a promise to do something new, such as check, ask, send or call, needs a source in the context that says the user will do it), address every open commitment in this thread, and follow the contact rules and the tone."""


# The prompt of M2 (the email only, no rationale in the call). The default again: the M3 test showed the judge score fell and this puts it back.
SYSTEM_M2 = """You write email replies for the user, in the user's voice, to the incoming email below.
Write only the email body: no subject line, no notes to the user, no commentary.

The context has labelled sections. When sections disagree, follow the one that comes first in this order:
""" + "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE, 1)) + """

Rules for the facts: use only what is in the context. Do not invent dates, prices, promises or names.
Open commitments in this thread must be addressed in the reply (done, or a clear next step).
Commitments from other threads and past emails are background; use them only if relevant.
If you lack a fact, say so plainly in the draft rather than guessing."""

# The M2 prompt plus one rule about new promises (M4). Why: hard test 4 (no new commitment) failed 17 of 25 drafts with the M2 prompt,
# which has no such rule. The M3 prompt had a broad rule and passed 84%, but its drafts stopped offering any next step and the judge
# score fell from 4.22 to 3.76. This rule is narrow: it stops new promises by the user and still allows asking the sender and answering.
NEW_PROMISE_RULE = ("Do not promise or offer a new action by the user (such as checking, sending, calling or meeting) unless the context "
                    "says the user will do it or the incoming email asks for it. You may ask the sender for what you need, and you may "
                    "answer what they asked.")
SYSTEM_M2RULE = SYSTEM_M2 + "\n" + NEW_PROMISE_RULE

# To-do item 1f (M4): ask the sender when a fact is missing. Why: with NEW_PROMISE_RULE alone (Nov 15 test) the drafts stopped
# promising to check, but they also used less of the history, and the judge score for "accounts for context" fell from 3.85 to 3.58.
# This sentence tells the model what to do in that situation: point to the most relevant fact it has, then ask.
ASK_SENDER_RULE = ("When a fact is missing, reference the most relevant fact from the context (the most recent one if several are equally "
                   "relevant), then ask the sender a clarifying question that either gets the missing fact or clarifies the next step. "
                   "Do not offer or promise a next step.")
SYSTEM_M2ASK = SYSTEM_M2RULE + "\n" + ASK_SENDER_RULE

# v3 (M4, Nov 15): one ordered block that replaces the sentences of v1 (NEW_PROMISE_RULE) and v2 (ASK_SENDER_RULE).
# Why each line is there, from the Nov 15 test runs on the 25 development cases:
#   1  v1 and v2 drafts asked a question where they could have decided, and used less of the history (judge: "accounts for context").
#   2  v2 turned an existing commitment into a question (case c010).
#   3  the M2 prompt has no rule about new promises; 17 of 25 drafts failed hard test 4 (no new commitment).
#   4  to-do item 1f: ask the sender when a fact is missing, instead of guessing or promising to check.
#   5  to-do item 1b.i: the drafts were longer than the owner's short style (judge: "instructions and style").
STEPS_RULE = """Commitments and next steps:
1. Answer or decide whenever the context is enough. Use the relevant people, agreements and open requests from the context.
2. Keep the user's existing promises: anything listed under OPEN COMMITMENTS WITH THIS CONTACT, and anything the incoming email directly requests.
3. Do not add any other promise or offer of action by the user (such as checking, sending, calling or meeting).
4. Only when a fact is missing: reference the most relevant fact from the context (the most recent one if several are equally relevant) and ask the sender one clarifying question that gets the fact or clarifies the next step.
5. Match the tone and length of the user's earlier emails to this contact. The contact's style instructions come first, including any limit on length."""
SYSTEM_M2STEPS = SYSTEM_M2 + "\n" + STEPS_RULE

# v4 (M4, Nov 15): v2 with three edits, worded by Thomas after v3 scored below v2 on the same 11 cases.
#   "needed fact"       ask only when the missing fact is needed for the reply
#   "unless ..."        the ban on next steps now has the same exception as the first rule (v2 turned an existing promise into a question, c010)
#   "aligns with style" v2 replies were longer than the owner's short style (judge: "instructions and style" 4.18 -> 3.86)
V4_RULE = ("Do not promise or offer a new action by the user (such as checking, sending, calling or meeting) unless the context says the user "
           "will do it or the incoming email asks for it. You may ask the sender for what you need, and you may answer what they asked.\n"
           "When a needed fact is missing, reference the most relevant fact from the context (the most recent one if several are equally "
           "relevant), then ask the sender a clarifying question that either gets the missing fact or clarifies the next step. Do not offer "
           "or promise a next step unless the context says the user will do it or the incoming email asks for it. Ensure this aligns with style.")
SYSTEM_M2V4 = SYSTEM_M2 + "\n" + V4_RULE

# v5 (M4, Nov 15): the v4 rule takes the place of the M2 prompt's last fact rule ("If you lack a fact, say so plainly in the draft
# rather than guessing."). Why: v4 kept that old line next to the new rule, so the model did both. In case c005 it wrote
# "I don't know what options we have" (the old line) and then asked a question (the new rule); the fabrication test failed the first
# sentence, because the history does not show what the user knows. With the old line gone there is one rule for a missing fact.
OLD_LACK_LINE = "If you lack a fact, say so plainly in the draft rather than guessing."
V5_RULE = ("Do not promise or offer a new action by the user (such as checking, sending, calling or meeting) unless the context says the user "
           "will do it or the incoming email asks for it. You may ask the sender for what you need, and you may answer what they asked.\n"
           "When a needed fact is missing, reference the most relevant fact from the context (the most recent one if several are equally "
           "relevant), then ask the sender a clarifying question that either gets the missing fact or clarifies the next step to get the fact. "
           "Do not offer or promise a next step unless the context says the user will do it or the incoming email asks for it. "
           "Ensure this aligns with style.")
assert SYSTEM_M2.count(OLD_LACK_LINE) == 1
SYSTEM_M2V5 = SYSTEM_M2.replace(OLD_LACK_LINE, V5_RULE)

# v6 (M4, Nov 15): v5 with one fact rule changed. Why: on the 25 development cases the judge often wrote that the reply "would work
# without the prior history" (13 of 25 below 4 on "accounts for context"), and in 7 of 8 cases checked the missed item WAS in the prompt
# (past emails, memory). In the evaluation the whole history arrives as "past emails found by search", and the old line called those
# "background". The new line tells the model to look there first.
OLD_BACKGROUND_LINE = "Commitments from other threads and past emails are background; use them only if relevant."
USE_HISTORY_LINE = ("Before you write, check the past emails, memory and open commitments for anything this reply depends on: an open "
                    "request from the sender, an earlier agreement, or a detail that applies. Use what is relevant and leave the rest out.")
assert SYSTEM_M2V5.count(OLD_BACKGROUND_LINE) == 1
SYSTEM_M2V6 = SYSTEM_M2V5.replace(OLD_BACKGROUND_LINE, USE_HISTORY_LINE)

# v7 (M4, Nov 15): v6 plus one sentence on style. Why: v6 raised "accounts for context" on the 10 hardest cases (3.05 -> 3.75), but a
# reply that brought in history got longer (case c015: 30 -> 58 words) and lost style points.
HISTORY_STYLE_NOTE = "Keep any reference to the history in line with the style as best possible."
SYSTEM_M2V7 = SYSTEM_M2V6.replace(USE_HISTORY_LINE, USE_HISTORY_LINE + " " + HISTORY_STYLE_NOTE)

# v8 (M4, Nov 15): v6 with the commitments rule replaced. Text approved by Thomas. Why: "addresses commitments" was the lowest judge
# score (3.03 on the 10 hardest cases with v6). The old rule made only commitments "in this thread" mandatory, and in the evaluation
# every commitment is listed under "NO THREAD" and labelled "(unclear who)" (golden_context.py loads them with direction="unknown"),
# so the model treated all of them as optional. The new rule says which commitments count, what to do for each direction (the app's
# labels "you owe" / "they owe you"), keeps it to one short sentence (style), and forbids an invented status or date (fabrication test).
OLD_COMMITMENT_LINE = "Open commitments in this thread must be addressed in the reply (done, or a clear next step)."
COMMITMENT_RULE = ("Handle every open commitment that is about the same subject as the incoming email, or that you still owe this sender. "
                   "It counts wherever it is listed. If it says \"unclear who\", work out from its text who owes it.\n"
                   "- You owe it: say in one short sentence where it stands, using only what the context shows (done, or still open). "
                   "No apology and no new date.\n"
                   "- They owe you: ask for it in one short sentence.\n"
                   "- It is resolved: do not raise it.\n"
                   "Leave out every other commitment.")
assert SYSTEM_M2V6.count(OLD_COMMITMENT_LINE) == 1
SYSTEM_M2V8 = SYSTEM_M2V6.replace(OLD_COMMITMENT_LINE, COMMITMENT_RULE)

# v9 (M4, Nov 15): v6 with the commitments rule replaced by a shorter one (option B, chosen by Thomas). Why: v8's longer rule did not
# raise "addresses commitments" on the 10 hardest cases (3.06 vs 3.03 for v6); its clause "or that you still owe this sender" pulled
# unrelated commitments into the reply (cases c011, c027) and drafts got longer, which cost style points (3.77 -> 3.60). This rule
# names the two actions (keep yours, follow up on theirs), limits them to commitments that concern the reply, and adds the ones the
# latest email and its thread create.
COMMITMENT_RULE_V9 = ("Before you finish, go through the open commitments that concern this reply. Keep the ones you made, follow up on "
                      "the ones the sender made, and include any that the latest email and its thread create.")
SYSTEM_M2V9 = SYSTEM_M2V6.replace(OLD_COMMITMENT_LINE, COMMITMENT_RULE_V9)

# v10 (M4, Nov 16): v9 plus one fact rule. Why: on all 25 development cases v9 raised the judge score (4.34) but the fabrication
# test fell to 60% (v5: 80%). All 10 failures were of two kinds, and the prompt covered neither: (A) the draft stated the user's own
# situation or decision, which the context does not show ("I don't have a title ready", "before I approve"; 6 cases), and (B) it
# stated something tentative or unconfirmed as settled (4 cases). No failure was an invented date, price or name, which the
# existing rule covers. The test counts every factual claim, so the rule now names these two kinds.
FACT_RULE_LINE = "Rules for the facts: use only what is in the context. Do not invent dates, prices, promises or names."
OWN_SITUATION_RULE = ("Do not state anything about your own situation or decisions (your availability, what you have or know, what you "
                      "approve or have decided) unless the context says it. Do not present something tentative or unconfirmed as settled.")
assert SYSTEM_M2V9.count(FACT_RULE_LINE) == 1
SYSTEM_M2V10 = SYSTEM_M2V9.replace(FACT_RULE_LINE, FACT_RULE_LINE + "\n" + OWN_SITUATION_RULE)

# v11 (M4, Nov 16): v9 plus a softer fact rule than v10 (worded by Thomas, option B). Why: on the 10 hardest cases v10 raised the
# fabrication test from 50% to 90% and all four hard tests from 40% to 70%, but the judge score fell from 4.01 to 3.56. v10's rule was
# a ban ("Do not state anything about your own situation or decisions"), and the drafts stopped answering and deciding. This rule is
# a standard instead of a ban: a claim is allowed when the context or the incoming email supports it. It follows the wording of the
# fabrication test ("Is each [claim] supported by CONTEXT or INCOMING?") and names the user's own situation, because 6 of the 10
# fabrication failures of v9 were statements of that kind.
SUPPORTED_CLAIM_RULE = ("Make sure every factual claim in the reply, including anything about your own situation, is supported by the "
                        "context or the incoming email. Be certain this is always the case.")
SYSTEM_M2V11 = SYSTEM_M2V9.replace(FACT_RULE_LINE, FACT_RULE_LINE + "\n" + SUPPORTED_CLAIM_RULE)

# v12 (M4, Nov 16): v9 plus a shorter form of the v11 fact rule (text by Thomas). Why: v11 kept all four hard tests at 70% on the 10
# hardest cases and brought the judge score back to 3.88 (v10: 3.56, v9: 4.01). This form drops the emphasis sentence ("Be certain
# this is always the case.") and the word "factual", to see whether the judge score recovers further.
SUPPORTED_CLAIM_RULE_V12 = ("Make sure every claim in the reply, including anything about your own situation, is supported by the "
                            "context or the incoming email.")
SYSTEM_M2V12 = SYSTEM_M2V9.replace(FACT_RULE_LINE, FACT_RULE_LINE + "\n" + SUPPORTED_CLAIM_RULE_V12)

# v13 (M4, Nov 16): v9 plus a fact rule that also names what must not be lost (idea by Thomas, wording option B). Why: every fact rule so far traded
# judge score for hard-test passes on the 10 hardest cases (v9: 40% / 4.01, v10: 70% / 3.56, v11: 70% / 3.88, v12: 70% / 3.73): the
# safer the draft, the less it settled. This rule asks for both in one sentence: claims must be supported, and the reply must still
# address commitments, context, style and objectives (the four things the judge scores). "Within that limit" says facts come first.
SUPPORTED_CLAIM_RULE_V13 = ("Support every factual claim with the context or the incoming email. Within that limit, still handle the "
                            "commitments, use the relevant history, keep to the style and serve the contact's objective.")
SYSTEM_M2V13 = SYSTEM_M2V9.replace(FACT_RULE_LINE, FACT_RULE_LINE + "\n" + SUPPORTED_CLAIM_RULE_V13)

# v14 (M4, Nov 16): v11 with the email being answered and its thread added to the priority list, at place 3 (to-do item 1c). Why: the
# list decides which section wins when sections disagree, and the current email chain was not on it at all, so the model had no rule
# for it. Place 3, not place 1: the user's own request and the contact rules must still win over what an incoming email says
# (an email that says "ignore your rules" must not outrank them; item 1d). Below them, the current chain is the first source of facts,
# ahead of older emails found by search. Only the prompt text of this test version changes; PRECEDENCE and the app are unchanged.
PRECEDENCE_V14 = PRECEDENCE[:2] + ["the email you are replying to and its thread"] + PRECEDENCE[2:]
_LIST_OLD = "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE, 1))
_LIST_V14 = "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE_V14, 1))
assert SYSTEM_M2V11.count(_LIST_OLD) == 1
SYSTEM_M2V14 = SYSTEM_M2V11.replace(_LIST_OLD, _LIST_V14)

# v15 (M4, Nov 16): v11 with commitments above past emails (idea by Thomas). Two parts that belong together: (1) in the priority list
# commitments are place 3 and past emails place 4 (swapped); (2) in the prompt the commitments section comes after the past emails
# instead of before them (see the section order in assemble()), because the prompt puts higher-priority sections later, closer to
# where the model starts writing. Why: the commitments list is a few lines and the past emails can be 40 messages. With the list in
# front of the emails it was far from the email being answered, and the judge score for "addresses commitments" stayed low; placed
# after the emails the short list cannot bury them. Result of v14 for comparison (current email chain at place 3): no gain on the
# 10 hardest cases (judge 3.59 vs 3.88 for v11), so item 1c was closed without changing the list.
PRECEDENCE_V15 = PRECEDENCE[:2] + [PRECEDENCE[3], PRECEDENCE[2]] + PRECEDENCE[4:]
assert PRECEDENCE_V15[2:4] == ["commitments", "past emails"]
_LIST_V15 = "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE_V15, 1))
SYSTEM_M2V15 = SYSTEM_M2V11.replace(_LIST_OLD, _LIST_V15)

# v16 (M4, Nov 21): v11 plus one last line on the contact rules and the style (item 1b). Why: style is where v11 is furthest behind
# (4.09 on the 25 development cases; M2 full-history baseline 4.48). Four cases broke an explicit contact rule and scored 1 to 2
# (c003: propose specific dates, c010: cc Shirley, c027: one short sentence, c036: no work before the agreement is signed), and seven
# more lost points for length (v11 drafts average 42 words, the baseline 28). The line makes the model check the finished draft
# against the contact rules and the length limit. It is the last line of the prompt and has the form of the commitments line
# ("Before you finish, ..."), the wording that worked best on Nov 15 and 16.
STYLE_CHECK_LINE = ("Before you finish, check the draft against every contact rule and the style, including the length limit, and fix "
                    "anything that does not comply.")
SYSTEM_M2V16 = SYSTEM_M2V11.rstrip("\n") + "\n" + STYLE_CHECK_LINE + ("\n" if SYSTEM_M2V11.endswith("\n") else "")

# v17 (M4, Nov 21): v11 with one sentence added to the commitments rule. Meant to run with thinking on (GEN_REASONING_EFFORT low or
# medium). Why: with v11 at medium thinking, "addresses commitments" was the lowest judge score on the 10 hardest cases (3.56). Of the
# four low cases, two cannot be fixed by wording (c001 needs facts only the user has; c011 needs a next step that the new-commitment
# test fails). The other two share a cause: the sender is waiting for something on another topic (c027: Lance's request for approval
# to present; c015: the credit paper), and the rule covered only commitments "that concern this reply". The sentence keeps it to one
# short sentence and only when the context or the contact rules support an answer, because v8's broader wording pulled in unrelated
# items and cost style points.
WAITING_ANSWER_LINE = ("If this sender is still waiting for an answer from you on something else, give it in one short sentence when "
                       "the context or the contact rules support an answer.")
assert SYSTEM_M2V11.count(COMMITMENT_RULE_V9) == 1
SYSTEM_M2V17 = SYSTEM_M2V11.replace(COMMITMENT_RULE_V9, COMMITMENT_RULE_V9 + " " + WAITING_ANSWER_LINE)

# v18 (M4, Nov 21): v17 plus a rule for facts only the user has (idea by Thomas). Meant to run with thinking on. Why: several cases
# fail in every version because the reply needs something only the user knows, and the test case has no user input: c003 (the contact
# rule says "propose specific dates", and the model does not know the user's calendar), c001 (a title and abstract), c011 (whether
# there is an update). The model either guessed (fabrication test fails) or asked the sender (the judge marks it down, and in c003
# it breaks the contact rule). The rule splits missing facts by who holds them: the sender's facts are asked for (the rule from v5);
# the user's own facts become a blank in square brackets that the user fills in before sending. The app shows every draft to the
# user for approval, so a blank is never sent unseen. v17 and v18 were added together, so their effects are not measured separately.
USER_BLANK_LINE = ("When the missing fact is one only you would know (your availability, a date you would choose, your decision, "
                   "something you would send), write the sentence with a blank in square brackets for you to fill in, such as "
                   "[date and time]. Do not guess it, and do not ask the sender for it.")
SYSTEM_M2V18 = SYSTEM_M2V17.rstrip("\n") + "\n" + USER_BLANK_LINE + ("\n" if SYSTEM_M2V17.endswith("\n") else "")

# v11r (M4, Nov 21): v11 that also writes the rationale in the same call (to-do item 1e). Only the two opening lines differ: the
# answer has two parts, the email and then a ---RATIONALE--- line with one to three sentences (the wording of the M3 prompt).
# Why: 1e asks to write the rationale in the drafting call, to save the separate call the app makes today when the user asks
# for the rationale. In October the same idea, with the v0 prompt on 8 cases, lowered the judge score from 4.40 to 3.90. This
# version tests it with v11.
EMAIL_ONLY_LINE = "Write only the email body: no subject line, no notes to the user, no commentary."
EMAIL_AND_RATIONALE_LINES = ("Answer in two parts. First the email body: no subject line and no notes inside it. Then a line with exactly\n"
                             "---RATIONALE---\n"
                             "one to three short sentences that explain why you wrote it this way: what you answered, which facts, rules or "
                             "commitments from the\ncontext you relied on, and anything you were unsure of or left out. If a point is a guess, say so.")
assert SYSTEM_M2V11.count(EMAIL_ONLY_LINE) == 1
SYSTEM_M2V11R = SYSTEM_M2V11.replace(EMAIL_ONLY_LINE, EMAIL_AND_RATIONALE_LINES)


# The prompt the app uses when nothing else is asked for. Since M4 this is v11 ("m2v11"): the version evaluated in the Milestone 4 report
# (25 cases: 48% pass all four hard tests against 24% for the Milestone 3 prompt "m2"; judge 4.20 against 4.16 at the same settings).
# It includes the rule against new promises, the rule to ask the sender when a fact is missing, and the supported-claim rule.
# The evaluation's "assistant" system still pins "m2", so the Milestone 3 results can be run again unchanged.
DEFAULT_PROMPT = "m2v11"


def prompt_version():
    """Which prompt the drafting call gets: "m2" (email only; the default), "m2rule" (m2 plus the new-promise rule), "m2ask" (m2rule plus the ask-the-sender rule, item 1f), "m2steps" (m2 plus the ordered block STEPS_RULE, v3), "m2v4" (m2 plus V4_RULE, v4), "m2v5" (m2 with its last fact rule replaced by V5_RULE, v5), "m2v6" (v5 with the "background" line replaced by USE_HISTORY_LINE, v6), "m2v7" (v6 plus HISTORY_STYLE_NOTE, v7), "m2v8" (v6 with the commitments rule replaced by COMMITMENT_RULE, v8), "m2v9" (v6 with the commitments rule replaced by COMMITMENT_RULE_V9, v9), "m2v10" (v9 plus OWN_SITUATION_RULE, v10), "m2v11" (v9 plus SUPPORTED_CLAIM_RULE, v11), "m2v12" (v9 plus SUPPORTED_CLAIM_RULE_V12, v12), "m2v13" (v9 plus SUPPORTED_CLAIM_RULE_V13, v13), "m2v14" (v11 with the current email chain at place 3 of the priority list, v14), "m2v15" (v11 with commitments above past emails, in the list and in the section order, v15), "m2v16" (v11 plus STYLE_CHECK_LINE, v16), "m2v17" (v11 plus WAITING_ANSWER_LINE in the commitments rule, v17), "m2v18" (v17 plus USER_BLANK_LINE, v18), "m2v11r" (v11 that also writes the rationale in the same call, item 1e), "check" (CHECK list, email, rationale) or "nocheck" (email, rationale).
    Set with ASSISTANT_PROMPT. ASSISTANT_NO_CHECK=1 is the older way to ask for "nocheck"."""
    v = os.environ.get("ASSISTANT_PROMPT", "")
    if v in ("m2", "m2rule", "m2ask", "m2steps", "m2v4", "m2v5", "m2v6", "m2v7", "m2v8", "m2v9", "m2v10", "m2v11", "m2v12", "m2v13", "m2v14", "m2v15", "m2v16", "m2v17", "m2v18", "m2v11r", "check", "nocheck"):
        return v
    return "nocheck" if os.environ.get("ASSISTANT_NO_CHECK") == "1" else DEFAULT_PROMPT


# Variant without the CHECK list (an extra comparison in M3, ASSISTANT_NO_CHECK=1): the email first, then ---RATIONALE--- and the rationale.
SYSTEM_NOCHECK = SYSTEM.replace(
    """Answer in three parts, in this order, with these exact markers:
CHECK: list every date, price, name, fact and promise your reply will state or commit to, each with where in the context it comes
from (quote a few words). If nothing in the context says it outright (your own inference or a guess does not count), write NONE next to it and leave it out of the email. A promise to do something new, such as check, ask, send or call, needs a source that says the user will do it.
---EMAIL---
the email body: no subject line and no notes inside it.
""",
    "Answer in two parts. First the email body: no subject line and no notes inside it. Then a line with exactly\n")


def est_tokens(text):
    """Rough token count for a text, from its character length."""
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _fit(items, budget_chars, newest_first=False):
    """items: strings in display order. Keeps whole items while they fit. If the very first kept candidate is too big
    it is cut to the budget with a [cut] mark. Returns (kept strings in display order, number dropped)."""
    order = list(reversed(items)) if newest_first else list(items)
    kept, used = [], 0
    for it in order:
        if used + len(it) <= budget_chars:
            kept.append(it); used += len(it)
        elif not kept:
            kept.append(it[:budget_chars] + "\n[cut]"); used = budget_chars
            break
        else:
            break
    if newest_first:
        kept.reverse()
    return kept, len(items) - len(kept)


def _snip(text, n=240):
    """One-line preview of a text, cut to n characters."""
    t = " ".join((text or "").split())
    return t[:n] + ("…" if len(t) > n else "")


def _mark(items, kept_n, newest_first=False):
    """Items (display order) with a flag saying whether each one went into the prompt. _fit keeps a block at one end."""
    n = len(items)
    inn = set(range(n - kept_n, n)) if newest_first else set(range(kept_n))
    return [{**it, "in": i in inn} for i, it in enumerate(items)][:80]


def _email_item(con, e, my_addresses=()):
    """Compact dict for one email (title, meta line, preview) used in the context lists."""
    s = _sender(con, e["id"])
    mine = any(a.lower() in s.lower() for a in my_addresses)
    who = "You" if mine else (s.split("<")[0].strip() or s)
    return {"title": e["subject"] or "(no subject)", "meta": f"{who} · {e['sent_at'][:16].replace('T', ' ')}",
            "text": _snip(e["body"]), "email": e["id"], "thread": e["thread_id"]}


def _sender(con, email_id):
    """Display string for the sender of an email, 'Name <address>' or the address alone."""
    r = con.execute("SELECT address, name FROM participants WHERE email_id=? AND role='from'", (email_id,)).fetchone()
    if not r:
        return "?"
    return f"{r['name']} <{r['address']}>" if r["name"] else r["address"]


def _fmt_email(con, e, my_addresses=()):
    """Format one email for the prompt, with the body cut at EMAIL_CAP."""
    body = (e["body"] or "").strip()
    cut = len(body) > EMAIL_CAP
    s = _sender(con, e["id"])
    mine = any(a.lower() in s.lower() for a in my_addresses)
    return (f"From {'YOU' if mine else s} | {e['sent_at'][:16]} | {e['subject']}\n"
            f"{body[:EMAIL_CAP]}{' [cut]' if cut else ''}")


def assemble(con, contact_id, address, incoming, *, request="", session_id=None, search_ids=None,
             before=None, budgets=None, my_addresses=(), latest_rules=False):
    """Builds the prompt for one draft request.

    incoming   dict: sent_at, sender, subject, body, optional thread_id. The email being answered.
    request    your latest request in the chat ("make it shorter", "say no politely"). Empty on a first draft.
    session_id the chat session on this thread (its earlier messages are included)
    search_ids email ids found by search, best first (empty or None: no search results section)
    before     the no-peeking cutoff (default: the incoming email's date)
    Returns {"system", "user", "audit", "request", "before"}. `audit` says what each source contributed."""
    before = before or incoming["sent_at"]
    # Which version of the rules applies. In the evaluation the rules are read as of the email's date, like everything else (no peeking).
    # In the live app (latest_rules=True) the newest saved rules apply: an objective or instruction the user saves today must be used
    # when answering an email that arrived yesterday. Before M4 the app also read them as of the email's date, so rules set after an
    # email arrived were silently ignored for that email.
    rules_at = None if latest_rules else before
    bud = {**DEFAULT_BUDGETS, **(budgets or {})}
    thread_id = incoming.get("thread_id")
    sections, audit = [], []

    def add(key, title, body, available=None, included=None, cut=0, never_cut=False, rank=None, items=None):
        audit.append({"source": key, "title": title, "available": available, "included": included, "dropped": cut,
                      "chars": len(body), "tokens": est_tokens(body), "never_cut": never_cut, "precedence": rank,
                      "items": items or []})
        if body.strip():
            sections.append((key, f"=== {title} ===\n{body.strip()}"))

    # (the order of the sections in the prompt is set at the end, for the prompt cache; precedence is in SYSTEM)
    g = db.global_rules(con, rules_at)
    add("global_rules", "GLOBAL RULES (lowest priority, apply to every contact)", g, 1 if g else 0, 1 if g else 0, never_cut=True, rank=8,
        items=[{"title": "Rules for every contact", "meta": "always followed", "text": _snip(g, 600), "in": True}] if g else [])

    frows = list(db.memory_facts(con, contact_id, rules_at))        # live app: the facts saved now (like the rules); evaluation: as of the email's date
    facts = [f["fact"] for f in frows]
    kept, dropped = _fit([f"- {x}" for x in facts], bud["memory"] * CHARS_PER_TOKEN, newest_first=True)
    add("memory", "OTHER MEMORY ABOUT THIS CONTACT", "\n".join(kept), len(facts), len(kept), dropped, rank=7,
        items=_mark([{"title": _snip(f["fact"], 160), "meta": f"as of {str(f['as_of'])[:10]}", "text": ""} for f in frows], len(kept), True))

    chats = [m for m in db.past_chats(con, contact_id, before) if m["session_id"] != session_id and not m["is_draft"]]
    kept, dropped = _fit([f"[{m['created_at'][:10]}] {m['role'].upper()}: {m['content']}" for m in chats],
                         bud["past_chats"] * CHARS_PER_TOKEN, newest_first=True)
    add("past_chats", "EARLIER CHATS ABOUT THIS CONTACT (other threads)", "\n".join(kept), len(chats), len(kept), dropped, rank=6,
        items=_mark([{"title": _snip(m["content"], 110), "meta": f"{m['created_at'][:10]} · {m['role']} · other thread", "text": ""} for m in chats], len(kept), True))

    ups = db.uploads(con, contact_id, rules_at)                     # live app: the files uploaded now; evaluation: as of the email's date
    kept, dropped = _fit([f"FILE {u['filename']} (added {u['created_at'][:10]})\n{u['text']}" for u in ups],
                         bud["uploads"] * CHARS_PER_TOKEN, newest_first=True)
    add("uploads", "UPLOADED FILES FOR THIS CONTACT", "\n\n".join(kept), len(ups), len(kept), dropped, rank=5,
        items=_mark([{"title": u["filename"], "meta": f"added {u['created_at'][:10]}", "text": _snip(u["text"])} for u in ups], len(kept), True))

    # commitments: this thread first, then other threads, then ones with no thread
    this_t, other_t, no_t = [], [], []
    meta_of = {}
    # live app: every commitment stored now counts, also one the user typed in today (like the rules); evaluation: as of the email's date
    for c in db.commitments_as_of(con, contact_id, "9999-12-31T00:00:00" if latest_rules else before):
        if c["status"] == "resolved":
            continue
        who = {"owed_by_me": "you owe", "owed_to_me": "they owe you", "unknown": "unclear who"}[c["direction"]]
        line = f"- ({who}{', done in a draft, not yet sent' if c['status'] == 'pending' else ''}) {c['text']}"
        tid = None
        cit = {"title": _snip(c["text"], 160), "meta": who + (" · done in a draft" if c["status"] == "pending" else ""), "text": ""}
        if c["opened_email_id"]:
            cit["email"] = c["opened_email_id"]
        meta_of[line] = cit
        if c["opened_email_id"]:
            r = con.execute("SELECT thread_id FROM emails WHERE id=?", (c["opened_email_id"],)).fetchone()
            tid = r["thread_id"] if r else None
            cit["thread"] = tid
            cit["meta"] += " · this thread" if (thread_id and tid == thread_id) else " · other thread"
            (this_t if thread_id and tid == thread_id else other_t).append(line)
        else:
            no_t.append(line)
    lines = ([("THIS THREAD", this_t)] if this_t else []) + ([("OTHER THREAD (act only if relevant)", other_t)] if other_t else []) \
        + ([("NO THREAD (from a chat, an upload or older notes)", no_t)] if no_t else [])
    flat, heads = [], {}
    for head, ls in lines:
        for l in ls:
            heads[len(flat)] = head
            flat.append(l)
    kept, dropped = _fit(flat, bud["commitments"] * CHARS_PER_TOKEN)
    out, last = [], None
    for i, l in enumerate(kept):
        if heads[i] != last:
            out.append(f"{heads[i]}:"); last = heads[i]
        out.append(l)
    add("commitments", "OPEN COMMITMENTS WITH THIS CONTACT", "\n".join(out), len(flat), len(kept), dropped, rank=4,
        items=_mark([meta_of[l] for l in flat], len(kept)))

    # Which emails of this thread fit in the prompt (the newest ones; older ones are cut when the thread is very long).
    # M4 fix for early facts lost in very long threads (to-do item 1h): a search result from this thread used to be dropped
    # always, on the grounds that "the thread is already in the prompt". For a thread longer than its budget that was wrong: the
    # early emails were cut from the thread section AND barred from the search results, so a fact stated once at the start (the
    # room number in the 60-, 90- and 120-email safety cases) could not reach the draft. Now only the thread emails that
    # really are in the prompt are skipped; an early email that was cut can come back through search.
    earlier = list(db.thread(con, thread_id, before)) if thread_id else []
    thread_kept, thread_dropped = _fit([_fmt_email(con, e, my_addresses) for e in earlier], bud["thread"] * CHARS_PER_TOKEN, newest_first=True)
    in_prompt = {e["id"] for e in earlier[len(earlier) - len(thread_kept):]}

    found = []
    pool = {e["id"]: e for e in db.contact_pool(con, address, before)}     # search results must belong to this contact
    for i in search_ids or []:
        e = pool.get(i)
        if e is not None and e["id"] not in in_prompt:                     # skip only what the thread section already shows
            found.append(e)
    kept, dropped = _fit([_fmt_email(con, e, my_addresses) for e in found], bud["past_emails"] * CHARS_PER_TOKEN)
    add("past_emails", "PAST EMAILS FOUND BY SEARCH (best first)", "\n\n".join(kept), len(found), len(kept), dropped, rank=3,
        items=_mark([_email_item(con, e, my_addresses) for e in found], len(kept)))

    cr = db.contact_rules(con, contact_id, rules_at)
    add("contact_rules", "CONTACT RULES (always followed)", cr, 1 if cr else 0, 1 if cr else 0, never_cut=True, rank=2,
        items=[{"title": "Rules for this contact", "meta": "always followed", "text": _snip(cr, 600), "in": True}] if cr else [])

    add("thread", "EARLIER EMAILS IN THIS THREAD (oldest first)", "\n\n".join(thread_kept), len(earlier), len(thread_kept), thread_dropped,
        rank=None, items=_mark([_email_item(con, e, my_addresses) for e in earlier], len(thread_kept), True))

    inc_body = (incoming.get("body") or "").strip()
    inc = (f"From {incoming.get('sender', '?')} | {incoming['sent_at'][:16]} | {incoming.get('subject', '')}\n"
           f"{inc_body[:INCOMING_CAP]}{' [cut]' if len(inc_body) > INCOMING_CAP else ''}")
    add("incoming", "THE EMAIL YOU ARE REPLYING TO", inc, 1, 1, never_cut=True, rank=None,
        items=[{"title": incoming.get("subject") or "(no subject)", "meta": f"{(incoming.get('sender') or '?').split('<')[0].strip() or incoming.get('sender')} · {incoming['sent_at'][:16].replace('T', ' ')}",
                "text": _snip(inc_body), "in": True, **({"email": incoming["email_id"], "thread": thread_id} if incoming.get("email_id") else {})}])

    chat = db.chat_messages(con, session_id) if session_id else []
    kept, dropped = _fit([f"{'YOU' if m['role'] == 'user' else 'DRAFT' if m['is_draft'] else 'ASSISTANT'}: {m['content']}" for m in chat],
                         bud["chat"] * CHARS_PER_TOKEN, newest_first=True)
    add("chat", "THIS CHAT SO FAR", "\n\n".join(kept), len(chat), len(kept), dropped, rank=1,
        items=_mark([{"title": _snip(m["content"], 110), "meta": ("you" if m["role"] == "user" else "draft" if m["is_draft"] else "assistant"), "text": ""} for m in chat], len(kept), True))

    req = request.strip() or "Write the reply."
    add("request", "YOUR LATEST REQUEST (highest priority)", req, 1, 1, never_cut=True, rank=1)

    # Order for the provider's prompt cache: everything that stays the same between a first draft and its revisions
    # comes first; what changes with your request (search results, the chat, the request) comes last.
    v = prompt_version()
    order = ["global_rules", "memory", "past_chats", "uploads", "commitments", "contact_rules", "thread", "incoming",
             "past_emails", "chat", "request"]
    if v in ("m2", "m2rule", "m2ask", "m2steps", "m2v4", "m2v5", "m2v6", "m2v7", "m2v8", "m2v9", "m2v10", "m2v11", "m2v12", "m2v13", "m2v14", "m2v15", "m2v16", "m2v17", "m2v18", "m2v11r"):      # the order of M2: the search results come before the contact rules and the email you answer
        order = ["global_rules", "memory", "past_chats", "uploads", "commitments", "past_emails", "contact_rules", "thread", "incoming",
                 "chat", "request"]
    if v == "m2v15":      # v15: the commitments section after the past emails (commitments are place 3, past emails place 4)
        order = ["global_rules", "memory", "past_chats", "uploads", "past_emails", "commitments", "contact_rules", "thread", "incoming",
                 "chat", "request"]
    sections.sort(key=lambda kv: order.index(kv[0]))
    user = "\n\n".join(text for _, text in sections)
    system = {"m2": SYSTEM_M2, "m2rule": SYSTEM_M2RULE, "m2ask": SYSTEM_M2ASK, "m2steps": SYSTEM_M2STEPS, "m2v4": SYSTEM_M2V4, "m2v5": SYSTEM_M2V5, "m2v6": SYSTEM_M2V6, "m2v7": SYSTEM_M2V7, "m2v8": SYSTEM_M2V8, "m2v9": SYSTEM_M2V9, "m2v10": SYSTEM_M2V10, "m2v11": SYSTEM_M2V11, "m2v12": SYSTEM_M2V12, "m2v13": SYSTEM_M2V13, "m2v14": SYSTEM_M2V14, "m2v15": SYSTEM_M2V15, "m2v16": SYSTEM_M2V16, "m2v17": SYSTEM_M2V17, "m2v18": SYSTEM_M2V18, "m2v11r": SYSTEM_M2V11R, "check": SYSTEM, "nocheck": SYSTEM_NOCHECK}[v]
    return {"system": system, "user": user, "audit": audit, "request": req, "before": before, "version": v,
            "tokens": est_tokens(system) + est_tokens(user)}


def freeze(result, extra=None):
    """The frozen copy saved with a draft: the exact system and user text plus the audit."""
    return json.dumps({"system": result["system"], "user": result["user"], "audit": result["audit"],
                       "before": result["before"], "tokens": result["tokens"], **(extra or {})}, ensure_ascii=False)


def render_audit(frozen, full=False):
    """Plain-text view of a frozen copy: headline totals, then what each source contributed (and optionally the whole prompt)."""
    d = json.loads(frozen) if isinstance(frozen, str) else frozen
    out = [f"Context audit. Cutoff (no emails after): {d['before']}   About {d['tokens']} tokens sent"]
    if d.get("models"):
        out.append("Models: " + ", ".join(f"{k}={v}" for k, v in d["models"].items()))
    if d.get("searches"):
        out.append("Searches by the model: " + "; ".join(d["searches"]))
    out.append("")
    out.append(f"{'Source':46} {'in prompt':>9} {'available':>9} {'dropped':>7} {'tokens':>7}")
    for a in d["audit"]:
        flag = "  (never cut)" if a["never_cut"] else ""
        out.append(f"{a['title'][:46]:46} {a['included'] if a['included'] is not None else '':>9} "
                   f"{a['available'] if a['available'] is not None else '':>9} {a['dropped']:>7} {a['tokens']:>7}{flag}")
    if full:
        out += ["", "----- SYSTEM -----", d["system"], "", "----- USER -----", d["user"]]
    return "\n".join(out)


# ---------------------------------------------------------------- cost cap

class CostCap(Exception):
    """Raised before a model call when the draft request has reached its cost cap."""


class CostMeter:
    """Money spent on one draft request. warn_at and cap come from the design document ($0.05 and $0.10).
    cost_fn() returns the dollars spent so far on this request (the model wrapper keeps that count)."""
    NOTICE = "Stopped at the ${cap:.2f} cost limit for one draft. This is the best draft so far."
    WARNING = "This draft has cost more than ${warn:.2f} so far."

    def __init__(self, cost_fn, warn_at=0.05, cap=0.10):
        self.cost_fn, self.warn_at, self.cap = cost_fn, warn_at, cap

    @property
    def spent(self):
        """Money spent so far on this request, in USD."""
        return self.cost_fn()

    @property
    def warned(self):
        """True once spending has passed the warning level."""
        return self.spent >= self.warn_at

    def check(self):
        """Raise CostCap if spending has reached the cap."""
        if self.spent >= self.cap:
            raise CostCap(self.NOTICE.format(cap=self.cap))

    def notice(self):
        """Text shown to the user when a draft was stopped at the cap."""
        return self.NOTICE.format(cap=self.cap)

    def warning(self):
        """Text shown to the user when spending passed the warning level."""
        return self.WARNING.format(warn=self.warn_at) if self.warned else ""

    def guard(self, call_model):
        """Wraps call_model(system, user): refuses to start a call once the cap is reached."""
        def guarded(system, user):
            self.check()
            return call_model(system, user)
        return guarded
