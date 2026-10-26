# Model card: Relationship Email Assistant (alpha, Milestone 3)

Status: draft. Numbers marked PENDING are updated after the final run.

## Model details
- No model is trained or fine-tuned. The system calls hosted OpenAI models through one metered module (`sync/models.py`).
- Roles: drafter (writes the reply), judge (scores drafts in the evaluation only), re-ranker (optional, a small model), embeddings (`text-embedding-3-small`, for meaning search).
- Prompt: a plain system prompt plus the incoming email, the history with that contact, and the user's own rules, memory facts and commitments (`sync/assemble.py`).

## Intended use
- Draft a reply to one incoming email, in the user's voice, for the user to read, edit and send themselves.
- Uses only the history with that contact plus the user's own rules, memory facts and commitments.
- Single user, on their own mailbox, business English.

## Not intended for
- Sending email on its own (the app has no send code).
- Replying to mail the user has not read.
- Legal or financial commitments without review.
- Mailboxes that are not the user's.
- Languages other than business English.
- Any use where a wrong reply would cause serious harm without a human check.

## Evaluation summary
Setup: 25 development cases from the public Enron data (Kaminski mailbox), judge gpt-6-sol with 5 valid runs, temperature 0, drafter without reasoning, 800-token output cap. The 20 held-out test contacts are unused.

| System | Judge score (1-5) | All four hard tests | Cost per draft | Mean time (P95) |
|---|---|---|---|---|
| Simple prompt (limited context) | 4.08 | 32% | 0.42 cents | 1.6 s (2.4 s) |
| Alpha, default (no re-rank) | 4.22 | 24% | 1.41 cents | 2.0 s (3.1 s) |
| Alpha with re-rank | 4.26 | 20% | 2.55 cents | 4.4 s (10.1 s) |
| Alpha, M3 prompt | 3.76 | 52% | 1.71 cents | 3.5 s (4.7 s) |

- Hard tests are four pass/fail checks: no fabricated fact, no contradicted commitment, no stale item, no new commitment. For the default alpha the pass rates are 68%, 96%, 100% and 32%; "no new commitment" is the weakest.
- Noise: the standard error of the judge score is about 0.06 over 25 cases (about 0.10 over the 9 long-history cases). Differences below roughly twice that are not strong evidence.
- Search test (61 cases, synthetic incoming emails built around known earlier emails): the default search finds 65% of the needed emails (79 of 121); re-rank 86%; split plus re-rank 94% (full-size model). These percentages are shares of the needed emails retrieved in this test; the judge scores and hard-test rates above are for drafts on the 25 development cases. Better retrieval did not give a clear improvement in draft quality.
- Cost per draft counts every model call (drafter, re-rank, critic, commitments).
- The M2 full-history baseline (the whole history in every prompt) scored 4.16 with 44% of drafts passing all four hard tests, at 2.42 cents and 1.8 s on average (P95 2.5 s).
- Time is wall-clock for the whole drafting request, judge excluded. Safety results: PENDING (section 5 of the report). Bias note: no bias evaluation was run. The data is one corporate mailbox (Enron, business English), so other groups, languages and norms are untested; the judge is a model and may favor its own style; the drafter may copy tone or errors from the history. The user reviews every draft.

## Known limitations
- Evaluated on one public mailbox (Enron, business English); results for other people are unknown.
- 25 cases; several differences are inside the noise.
- The judge is itself a model, so scores carry noise and possible bias.
- Search still misses about 35% of the needed emails with the default search (79 of 121 found).
- The default prompt passes all four hard tests in only 24% of drafts; a prompt that passes more (52%) scores lower on judged quality (3.76).
- With the critic off (default), nothing reviews the content automatically: only the prompt rules, basic output checks (a refused or cut-off reply is an error) and the user.
- The assistant can invent a fact or a commitment, or follow an instruction written inside an incoming email.

## Mitigations
- Approval gate: nothing is sent; approving saves a Gmail draft and the user presses Send.
- The user reads and edits every draft; edits can be unticked; the critic is available (off by default).
- Search and tools are limited to the current contact, with at most 3 searches per draft.
- Each draft keeps a frozen copy of its prompt and sources (context audit).
- A cost cap per request ($0.05 warning, $0.10 stop).
- Refused or cut-off model replies raise an error instead of producing a broken draft.
- Planned (M4): hard-test fixes, a rule for instructions inside incoming mail, comparing a critic with an in-prompt check.
