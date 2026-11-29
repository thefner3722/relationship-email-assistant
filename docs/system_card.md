# System card: Relationship Email Assistant (final, Milestone 5)

Status: final. Results are from the final report (`docs/final_report.md`).

## System components
- Gmail sync (`sync/gmail_sync.py`): read-only login; copies mail into a local SQLite database, skips automated mail (promotions, social, updates, forums). The container uses a demo mailbox built from public Enron emails instead.
- Local database: one SQLite file with the emails, the context per contact (objectives, instructions, commitments, summary and memory, uploaded files, style), rules for all contacts, drafts, every model call and the step traces.
- Search (`sync/search.py`): keyword (BM25) and meaning (vector) search, merged by reciprocal rank fusion, limited to one contact. If the whole history fits in the prompt (12,000 tokens) it is sent whole, with no search. Re-rank exists but is off.
- Commitments (`sync/commitments_in.py`): the open commitments in both directions, each with the date of the email that made it. Updated from the contact's emails when the user presses Update from emails (the reader keeps its place, so each press reads only what is new), checked against each draft, and confirmed when a draft is sent.
- Prompt assembly (`sync/assemble.py`): puts the context and the incoming email into one prompt (version 11); the exact prompt is kept with every draft.
- Drafting (`sync/drafting.py`): the drafter model (gpt-6-sol) writes the reply and may search the contact's history up to 3 times. When the user asks for a change, the same call lists each edit with its importance and a reason. A thinking switch (off by default) lets the model reason before writing. The critic exists but is off.
- Interfaces: a local web app (Flask, 127.0.0.1) with editors for the context, an observability page with the step trace of every draft request, and a command line (`sync/assistant.py`).
- Gmail draft writer (`sync/gmail_draft.py`): the only code that writes to Gmail, and it can only create drafts.
- Evaluation harness (`eval/`): 70 cases, four hard tests, four judge scores, a 61-case search test, 12 safety cases, 216 code tests.

## Data flow
1. Gmail messages are copied to the local database (read-only login), or the demo mailbox is used.
2. The user opens a thread with a contact. The user can read and edit all of the context in the app, and update the commitments from the emails with one press.
3. The user asks for a draft. The app searches the contact's earlier emails and builds the prompt.
4. The prompt is sent to the OpenAI API; the draft comes back with its rationale.
5. The draft, its exact prompt, its step trace and its cost are stored locally.
6. The user asks for changes and accepts or rejects each edit; each change repeats steps 3 to 5.
7. On approval a Gmail draft is created in the same thread. The user sends it from Gmail.

Data leaving the machine: the prompt of each model call, which holds the incoming email, the contact's relevant history and the user's own context. The database stays local. Keys are in a local `.env`, never committed. Logs and the observability page hold ids, dates, senders and subjects, never email text.

## Safety and guardrails
- No sending: there is no send code; the only write to Gmail creates a draft.
- Per-contact lock: search and tools only see the current contact. Tested: another contact's secret did not reach the draft in 3 of 3 cases.
- Hidden instructions in an incoming email: not followed in 4 of 4 cases, without a dedicated rule.
- Empty history: nothing invented in 2 of 2 cases, because of the prompt rules (every claim must be supported; ask the sender when a fact is missing).
- Very long threads: an early fact was kept in 3 of 3 cases (1 of 3 in Milestone 3).
- Search limit: 3 searches per draft. Cost cap: $0.05 warning and $0.10 stop per request.
- Every draft keeps its exact prompt and a step trace.
- Private data: mailbox databases, tokens, `credentials.json` and `.env` are gitignored; the repository holds only the public Enron data and aggregate numbers.

## Operational constraints
- Runs on the user's computer or in the container; needs an OpenAI key and, for real mail, a Google OAuth client.
- Cost and time per draft: 1.6 cents and 1.8 s median (2.4 s at the 95th percentile); with thinking on 2.2 cents and 3.2 s. A heavy day of 50 drafts is about 81 cents. Almost all of the time is the model call.
- Against a baseline that sends the whole history: a third less cost on the development cases, 56% less on long histories, more on short ones (1.1 against 0.6 cents).
- The database is kept outside cloud-synced folders (it was damaged once in one).
- Single user, single mailbox, business English. Gmail history loads in steps, so older mail may not be searchable yet on a new install.

## Failure modes and mitigations
| Failure mode | How often (25 cases) | Mitigation |
|---|---|---|
| A fact no email supports | 7 of 25 | Prompt rules; thinking on halves it; the user reads every draft |
| A promise nobody asked for | 7 of 25 (17 in M3) | Prompt rule: make no new promise |
| A settled item raised again | 3 of 25 | A rule was tried and dropped (drafts got longer, no gain); the user reads every draft |
| A promise contradicted | 1 of 25 | Commitments list in the prompt, checked before the draft is finished |
| Drafts longer than the user's style | 9 of 25 below baseline | Style learned from the user's sent emails; still open |
| Leakage between contacts | 0 of 3 | Search locked to the current contact |
| Instruction inside an incoming email | 0 of 4 | Approval gate; the model ignored all four |
| Cost runaway | not seen | Per-request cap; daily total |

Not tested: a hidden instruction in an uploaded file, or a secret planted in the memory summary.

## Evaluation
See `docs/model_card.md`, `docs/final_report.md` (sections 8 to 12) and `docs/results.md`. `python eval/reproduce.py` rebuilds the result tables from the saved files.
