# Decisions

| Decision | Why | Evidence |
|---|---|---|
| Keyword and meaning search merged into one list | Each alone found 57% and 64% of needed emails; together 65% | Search test, 61 cases |
| Skip search when the whole history fits in the prompt (12,000 tokens) | No email can be left out; saves a model call | Short histories: A and B are the same system |
| Re-rank off by default (`--rerank` turns it on) | About twice the cost and, on long histories, much slower; no clear gain in draft quality (4.26 against 4.22, inside the noise) | Section 4 ablation |
| Query splitting not in the headline | Tested in the search test only; not tested in drafting | Search test |
| Restored M2 prompt and section order as the default | The M3 prompt lowered the judge score by 0.46 (4.22 to 3.76) | Prompt change test |
| M3 prompt kept as a documented alternative | It passes all four hard tests more often (52% against 24%) | Trade-off, M4 priority |
| Critic off by default | About doubled the cost (1.4 to 2.9 cents) and changed 2 of 21 drafts | Critic test |
| Rationale made by a separate call, on request | Keeps the default drafting call short | Design choice; folding it in is on the M4 list |
| Search locked to the current contact, at most 3 searches per draft | Avoids leakage between contacts and runaway cost | Leakage tests: PENDING |
| No send code; approve saves a Gmail draft | The user sends mail themselves | Design |
| Per-request cost cap ($0.05 warning, $0.10 stop) | Limits cost of a bad request | Design |
| Database kept outside cloud-synced folders | The file was damaged once in one | Incident, 25 Oct |

## Milestone 4 and 5 (final report, section 6.4)

| Decision | Why | Evidence |
|---|---|---|
| Passing the hard tests comes before the judge score | Safer drafts are longer, and longer drafts score lower on style. A wrong fact or promise costs more than a long sentence | M3 scored 4.22 with 24% passing all four; M4 4.20 with 48% |
| Focus on optimizing the context: search over earlier emails instead of the whole history | Highest quality and lowest cost when the model sees only what it needs | Long histories, 8 held-out cases: same quality, 56% lower cost. Short histories cost more (1.1 against 0.6 cents) |
| Re-rank off | Finds more needed emails (86% instead of 65%) but drafts are no better, and 13 seconds slower | Search test, 61 cases; 9 timed cases |
| Search only the current contact's emails | No leakage between contacts | 3 of 3 safety cases |
| Focus on prompt engineering, 17 versions, v11 kept | Search had found the facts; the model did not use them. In 7 of 7 weak drafts the fact was in the prompt | Judge reasons on the 25 cases |
| Commitments list read from the emails, updated when the user asks (an automatic update before each draft was tried and dropped: on a long unread history it used the draft's cost limit before the draft was written) | Promises are seen even when the email that made them is not found | No contradicted commitment 96%; commitments score 3.89 against 3.67 |
| Rationale on fresh drafts not added; edit explanations added to the edit call | A rationale in the drafting call lowered the judge score from 4.20 to 3.96 | Prompt test, 25 cases |
| Thinking available, off by default | 60% pass all four instead of 48%, for 0.6 cents and 1.4 s more per draft | 25 cases, thinking on |
| No critic | Doubled the cost (1.4 to 2.9 cents), changed 2 of 21 drafts | M3 critic test |
| Rule against repeating settled items dropped | Drafts got longer with no better score | 25 cases |
