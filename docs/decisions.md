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
