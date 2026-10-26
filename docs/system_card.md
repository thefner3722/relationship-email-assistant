# System card: Relationship Email Assistant (alpha, Milestone 3)

Status: draft. Items marked PENDING are updated after the final run.

## System components
- Gmail sync (`sync/gmail_sync.py`): read-only login; copies mail into a local SQLite database, skips automated mail (promotions, social, updates, forums), finishes contacts when the user has sent to them.
- Local database: emails, contacts, rules, memory facts, commitments, drafts and a request log.
- Search (`sync/search.py`): keyword plus meaning search, limited to one contact. If the whole history fits in the prompt (up to 12,000 tokens) it is sent whole, with no search. Optional re-rank by a small model.
- Prompt assembly (`sync/assemble.py`): puts rules, history and the incoming email into one prompt; freezes a copy for the audit.
- Drafting (`sync/drafting.py`): the drafter model writes the reply; it may search the contact's history up to 3 times; optional critic proposes edits.
- Interfaces: a local web app (Flask, 127.0.0.1) and a command line (`sync/assistant.py`).
- Gmail draft writer (`sync/gmail_draft.py`): the only code that writes to Gmail, and it can only create drafts.
- Evaluation harness (`eval/`): golden set of 70 cases, hard tests, judge.

## Data flow
1. Gmail messages are copied to the local database (read-only login).
2. The user opens a thread and asks for a draft.
3. The app finds earlier emails with that contact and builds the prompt.
4. The prompt text is sent to the OpenAI API; the reply comes back.
5. The draft, its frozen prompt and sources, and the cost are stored locally.
6. The user edits or asks for changes; each change repeats steps 3 to 5 or edits the stored draft.
7. On approval a Gmail draft is created in the same thread. The user sends it from Gmail.

Data leaving the machine: selected private email content (the incoming email and the contact's relevant history) and the user's rules go to the OpenAI API in the prompt. The database stays local. Keys are in a local `.env`, never committed.

## Safety and guardrails
- No sending: there is no send code; the only write to Gmail creates a draft.
- Per-contact lock: search and tools only see the current contact. This is an architectural safeguard, not proof that leakage is impossible; the leakage tests are in section 5 of the report.
- Search limit: 3 searches per draft.
- Cost cap: $0.05 warning and $0.10 stop per request; a daily total is shown.
- Frozen sources and a context audit for every draft.
- Errors instead of broken drafts: refusals and cut-off replies are not turned into drafts.
- Private data: mailbox databases, tokens, `credentials.json` and `.env` are gitignored; reports and the repository contain only aggregate numbers.

## Operational constraints
- Runs on the user's computer; needs an OpenAI key and, for real mail, a Google OAuth client.
- Operational limit of our setup, not a property of SQLite: the database file was damaged once in a cloud-synced folder, so it is kept outside one (not in Desktop, Dropbox or iCloud).
- Cost: about 1.4 cents and 2.0 seconds on average (P95 3.1 s) per draft with the default settings. Re-rank roughly doubles the cost and the average time; its slowest drafts, on long histories, take about 10 s. On long-history cases, search cut draft cost by about 72% against sending the full history, at similar judged quality; re-rank improved retrieval in a separate test but not draft quality, at higher cost and latency.
- Single user, single mailbox, business English.
- Gmail history loads in steps, so older mail may not be searchable yet on a new install.

## Failure modes and mitigations
| Failure mode | Mitigation today | Next step (M4) |
|---|---|---|
| Invented commitment or fact | Fact rules in the prompt; rationale flags guesses; frozen sources; user reviews every draft | Compare an in-prompt check with a separate critic |
| Leakage between contacts | Search locked to the current contact; audit shows sources | 3 leakage cases built; results PENDING |
| Instruction inside an incoming email | Approval gate only | Prompt rule and test cases |
| Needed email not found | Whole history sent when it fits; keyword plus meaning search | Split search, recency boost |
| Damaged database | Database kept outside the synced folder | Automatic backup before each sync |
| Cost runaway | Per-request cap; daily total | None planned |

Known gap: instructions inside an incoming email are not yet treated as untrusted in the prompt; the approval gate is the only protection (tests in section 5 of the report). The critic is off by default, because tests showed little benefit for roughly double the cost.

## Evaluation
See `docs/model_card.md` and `docs/results.md`.
