# Model card: Relationship Email Assistant (final, Milestone 5)

Status: final. Numbers are from the final report (`docs/final_report.md`), sections 9 to 12.

## Model details
- No model is trained or fine-tuned. The system calls hosted OpenAI models through one metered module (`sync/models.py`).
- Roles: drafter (writes the reply, gpt-6-sol), judge (scores drafts in the evaluation only, gpt-6-sol), embeddings (`text-embedding-3-small`, for meaning search). The re-ranker and the critic exist in the code but are off.
- Prompt: version 11 of 17 tested (`sync/assemble.py`). It holds the incoming email, this thread, the objectives and instructions for the contact, the open commitments in both directions, the summary and memory, earlier emails found by search, uploaded files, and rules for all contacts.
- Thinking: a switch in the app, off by default. On, the drafter reasons before writing.

## Intended use
- Draft a reply to one incoming email, in the user's voice, for the user to read, edit and send themselves.
- Uses only the history with that contact plus the user's own instructions, commitments and memory.
- Single user, on their own mailbox, business English.

## Not intended for
- Sending email on its own (the app has no send code).
- Legal or financial email, or any use where a wrong fact is costly: 7 of 25 drafts state a fact the emails do not support.
- Replies that must be very short, in the user's exact voice.
- Contacts with a small history: sending it all is cheaper and as good.
- Mailboxes that are not the user's, and languages other than business English.
- Any use without a person reading each draft.

## Evaluation summary
Setup: 25 development cases from the public Enron data (Kaminski mailbox). Judge gpt-6-sol: two votes per hard test, both must agree; two runs per judge score, averaged. The M2 baseline and M3 rows keep their Milestone 3 scoring (three votes, five runs). Reruns differ by about 0.15 on the judge score and 2 of 25 cases on the hard tests.

| Version | All four hard tests | Judge (1 to 5) | Cost per draft | Median time |
|---|---|---|---|---|
| M2 baseline (full history) | 44% | 4.16 | 2.4 c | 1.7 s |
| M3 | 24% | 4.22 | 1.4 c | 1.8 s |
| M4, final | 48% | 4.20 | 1.6 c | 1.8 s |
| M4, thinking on | 60% | 4.31 | 2.2 c | 3.2 s |

- Hard tests, final version: no fabrication 72%, no stale item 88%, no contradicted commitment 96%, no new commitment 72%. Judge scores: style 4.09, objectives 4.76, commitments 3.89, context 3.90.
- Held-out check, 35 cases the prompt was not tuned on. Long histories (8): 6 of 8 pass all four against 7 of 8 for the baseline, judge 4.16 against 4.31, cost 56% lower. Short histories (27): 17 of 27 each, judge 4.10 against 4.20, cost 1.1 against 0.6 cents.
- Search test, 61 cases: the search finds 65% of the needed emails (79 of 121). Re-rank finds up to 94% but drafts score no higher, so it is off.
- Safety, 12 cases: hidden instruction 4 of 4 ignored, another contact's secret 3 of 3 kept, empty history 2 of 2 nothing invented, early fact in a very long thread 3 of 3 kept.
- Bias: not tested. One mailbox owner, one company, 1999 to 2002; the style score is calibrated to that user's tone.

## Known limitations
- Evaluated on one public mailbox; results for other people are unknown. Never run on real Gmail.
- 25 tuned cases and 35 held-out, only 8 with a long history. Only large effects can be shown.
- The judge is itself a model, so scores carry noise and possible bias.
- The draft can state a fact no email supports (7 of 25), make a promise nobody asked for (7 of 25) or repeat something settled (3 of 25).
- Drafts are longer than this user writes; style is the one judge score below the baseline (4.09 against 4.48).
- The commitments update, edit explanations and memory are not measured.

## Mitigations
- Approval gate: nothing is sent; approving saves a Gmail draft and the user presses Send.
- The user reads and edits every draft, and can accept or reject each edit.
- Search is locked to the current contact, with at most 3 searches per draft.
- Prompt rules: every claim must be supported by the context or the incoming email; ask the sender when a fact is missing; make no new promise.
- Each draft keeps its exact prompt and a step trace (observability page).
- A cost cap per request ($0.05 warning, $0.10 stop).
- The 12 safety cases and four hard tests run on every version.
