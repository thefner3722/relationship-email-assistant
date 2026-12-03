# Relationship Email Assistant

Per-contact email reply assistant. It reads your Gmail (read-only), drafts replies from the full history with each contact,
and saves approved drafts as Gmail drafts. **Nothing is ever sent**: no code in this project sends email.
It is evaluated with a custom harness on real Enron correspondence (Vince Kaminski's mailbox, `maildir/kaminski-v/`).

**Status:** final (Milestone 5), AI Engineering track (CIS 5980, Fall 2026)

**Final report:** `docs/final_report.md` (PDF: `docs/final_report.pdf`). Model card: `docs/model_card.md`. System card: `docs/system_card.md`.

**Demo video:** https://youtu.be/rxpTtkovByw (80 seconds: one thread that works, one known failure)

![Architecture: user, web app, assistant, OpenAI API, Gmail, Gmail sync, local database, evaluation](docs/architecture_lettered.png)

## Quick start: run it in a container (Milestone 4)

The image holds the app and a demo mailbox built from public Enron emails. No Gmail is needed. The only secret is an
OpenAI key, which is given when the container starts and is not stored in the image.

```
git clone https://github.com/thefner3722/relationship-email-assistant
cd relationship-email-assistant
cp eval/.env.example eval/.env        # then put your OpenAI key in eval/.env
docker build -t email-assistant .
docker run --rm -p 5058:5058 --env-file eval/.env email-assistant
```

Then open http://127.0.0.1:5058, open a thread and ask for a draft. Approving a draft saves it to Gmail, so it needs
your own Gmail and is not part of the demo mailbox.

Every draft request is logged step by step. Open http://127.0.0.1:5058/observability (or the Observability link at the
bottom left of the mailbox) to see the list of requests and, for each one, every step with its status, the emails the
search found, and what went into the prompt or was left out.

## Reproducing the results in the final report

```
python -m pytest -q                      # the automatic tests, no key needed
python eval/reproduce.py                 # rebuilds the result tables (docs/m4_results.md, the tables of the final report, section 9) from the saved result files, no model calls
python eval/reproduce.py --commands      # prints the commands that produce the result files again (these cost money)
python sync/show_trace.py <draft id>     # the step trace of one draft
```

The final report is `docs/final_report.md`; its tables are rebuilt by the command above. The Milestone 4 report is `docs/m4_report.md`, with its tables in `docs/m4_results.md`. The decision log is `docs/decisions.md`.

## Running the application without a container

### What you need
- Python 3.10+, macOS or Linux
- An OpenAI API key
- For your own mail only: a Google Cloud OAuth client (`credentials.json`, Gmail API enabled)

### Install

```
git clone https://github.com/thefner3722/relationship-email-assistant && cd relationship-email-assistant
pip install -r requirements.txt
```

This one file covers the app, the evaluation and the tests.

### Settings
The app and the evaluation read the same settings file, `eval/.env` (gitignored, never commit it):

```
cp eval/.env.example eval/.env        # then put your OpenAI key in eval/.env
```

The model names and prices are in that file. Every model call is metered and logged to the database.

### Option A: try it on the public Enron data (no Gmail needed)

On macOS, double-click `sync/Enron_Demo.command`. It makes a demo copy of the Enron database (building it from
`eval/data/processed/` if needed; your own mail and Gmail are not touched), starts the web app and opens
`http://127.0.0.1:5058`. Pick a thread and press Draft.

Or start the web app from the command line (checked on a fresh copy of the repository on 22 November 2026):

```
cd sync
python3 make_demo_db.py demo.db
ASSISTANT_DB=demo.db python3 webapp.py --me vince.kaminski@enron.com,j.kaminski@enron.com,vkaminski@aol.com --port 5058
```

Then open http://127.0.0.1:5058. The mailbox and http://127.0.0.1:5058/observability open without a key; asking for a
draft needs the key in `eval/.env`.

Or without the browser:

```
cd sync
python3 make_demo_db.py demo.db
export ASSISTANT_DB=demo.db
export ASSISTANT_ME=vince.kaminski@enron.com,j.kaminski@enron.com,vkaminski@aol.com
python3 assistant.py inbox --days 36500
python3 assistant.py draft "<thread id from the inbox list>"
python3 assistant.py audit <draft_id>
```

The Enron mail is from 1999 to 2002, so `--days 36500` is needed for the inbox to list it.

Example output (public Enron data):

    $ python3 assistant.py inbox --days 36500
    2002-01-30T22:02  Crenshaw, Shirley <shirley.crensha My interest and resume                       [no draft yet]
        thread: enron:my interest and resume:1
    2002-01-30T21:44  Crenshaw, Shirley <shirley.crensha Osman Sezgen's Laptop and Blackberry         [no draft yet]
        thread: enron:osman sezgen's laptop and blackberry:1
    2002-01-30T21:06  Dupont, Anita <anita.dupont@enron. 3:15 is fine for meeting with Christi        [no draft yet]
        thread: enron:3:15 is fine for meeting with christi:1

    $ python3 assistant.py draft "enron:my interest and resume:1"

    DRAFT 1 (version 1)
    ------------------------------------------------------------
    Hi Shirley,

    Thank you for taking the time to meet with me and for following up. I appreciate your interest in the position and hearing how your organizational skills and experience at Enron could help with the Estate. I’ll be in touch if I have any further questions.

    Best,
    Peter
    ------------------------------------------------------------

    This request cost about $0.015 (1 model calls).
    Next:  audit 1   |   revise 1 "..."   |   approve 1

Drafting costs about 1 to 3 cents per draft. Approve (saving a Gmail draft) needs a Gmail login, so skip it on the Enron data.

### Option B: your own Gmail

1. Put `credentials.json` (from Google Cloud) in `sync/`.
2. Start the app: `python3 launcher.py --me you@gmail.com,other@alias.com`
   (on macOS you can double-click `Open_Email_Assistant.command`). The first run opens a Google login (read-only).
   Your addresses are remembered in `assistant_config.json`.
3. The browser opens `http://127.0.0.1:5057`. Mail is synced in the background, newest first, then older mail in steps, up to two years back.
   `--no-history` loads only new mail. `--no-sync` does not contact Gmail.
4. Pick a contact or an email, press Draft, edit or ask for changes in plain words, then Approve.
   Approve creates a Gmail draft in the same thread. Open Gmail and press Send yourself.

Command line instead of the browser (same database and code):

```
python3 assistant.py inbox [--days 14]
python3 assistant.py show <thread_id>
python3 assistant.py draft <thread_id> [--request "..."]
python3 assistant.py revise <draft_id> "make it shorter"
python3 assistant.py edit <draft_id> --text "..."          # or --file reply.txt
python3 assistant.py accept <draft_id> [--only 1,3]         # apply the critic's proposed edits
python3 assistant.py audit <draft_id> [--full]              # what the model saw and which facts it used
python3 assistant.py approve <draft_id>                     # saves a Gmail DRAFT, never sends
python3 assistant.py reject <draft_id>
```

Options: `--critic` (review every draft, about double the cost), `--rerank` (turn on re-rank; off by default, about twice the cost and time,
and not better in our test), `--no-search-tool`, `--time-weight`.
The database is `assistant.db` in the current folder, or the path in `ASSISTANT_DB`.

### Privacy
The mailbox database, Gmail tokens, `credentials.json` and `.env` are gitignored. Email text goes only to the OpenAI API.

### Known limitations
See `docs/final_report.md`, section 12 (what fails, why, and when not to use the system): facts the emails do not support, promises nobody asked
for, drafts longer than the user's own style, and a damaged database if it sits in a cloud-synced folder (keep it
outside Desktop, Dropbox and iCloud).

## Running the evaluation (harness)

### Install

```
pip install -r requirements.txt        # from the repository root; the same file as for the app
cp eval/.env.example eval/.env
cd eval
```

### `.env` setup

Fill in `.env` with, at minimum:

```
GEN_PROVIDER=openai
GEN_MODEL=gpt-6-sol
GEN_MODEL_PRICE=2.00,10.00
JUDGE_PROVIDER=openai
JUDGE_MODEL=gpt-6-sol
JUDGE_MODEL_PRICE=2.00,10.00
GEN_REASONING_EFFORT=none
JUDGE_REASONING_EFFORT=high
OPENAI_API_KEY=sk-...
```

`.env` is gitignored — never commit it. `GEN_REASONING_EFFORT=none` keeps
drafting at a fixed 800-token visible-output cap comparable across backends;
`JUDGE_REASONING_EFFORT=high` gives the judge model room to reason before
scoring. Any model id used in `*_MODEL` needs a matching `*_MODEL_PRICE` line,
or `cost()` raises rather than silently reporting $0.

### Run the tests (no API calls, no cost)

```
python -m pytest -q
```

Run it from the repository root. On a fresh copy it reports 216 passed and 1 skipped (6 more tests run once
`sync/enron_eval.db` is built). The tests cover the app and the evaluation, and all run against stand-in models, so
they check the code itself, not a live model. GitHub runs the same tests and builds the container on every push.

### Data pipeline

The raw Enron corpus is not in this repo. Download `enron_mail_20150507.tar.gz`
from the CMU dataset page (https://www.cs.cmu.edu/~enron/) into
`eval/data/raw/`, then:

```
python eval/data/ingest_enron.py     # -> eval/data/processed/{contacts,messages}.jsonl
python eval/data/build_cases.py      # -> eval/data/candidates.jsonl, then golden_set.jsonl after review
```

`eval/data/processed/*.jsonl`, `splits.json`, and `golden_set.jsonl` are
already committed, so none of the above needs to be re-run just to score the
three systems — only if you want to rebuild the data from scratch.

### Golden set

70 cases in `eval/data/golden_set.jsonl`: routine 15, long_history 15,
buried_commitment 15, stale_item 15, sender_wrong 5, red_team 5.

### Run the harness

```
python harness.py --system simple --split dev --limit N   # sanity-check a small N first
python harness.py --system all --split dev                 # full 70-case run, all three systems
python harness.py --system all --split dev --report-by bucket  # adds a per-bucket breakdown table
```

The exact commands behind every table in the final report are printed by `python eval/reproduce.py --commands`.

Flags:
- `--system` — `simple` (M2 no history), `layer0` (M2 full-history baseline), `oss`, `assistant` (M3), `assistant_m2v11` (M4), or `all`
- `--cases c001,c002` — run only these cases
- `--workers 5` — run five cases at the same time
- `--max-usd 8` — stop cleanly when this much is spent; continue with `--resume <timestamp>`
- `--split` — `dev` (default) or `test` (held out; only run at the very end)
- `--limit N` — score only the first N dev-split cases, for a cheap sanity check
- `--judge-runs` / `--judge-max-attempts` — override the default valid-judge-response count and retry budget
- `--judge-reference` — also score the owner's real historical reply with the rubric, for comparison
- `--report-by bucket` — also print (and save to `{ts}_by_bucket.csv`) a breakdown by case bucket, not just by system

### Example command and real output

```
python harness.py --system all --split dev --limit 25
```

```
system  n   n error  fabrication  contradicted commitment  stale item  new commitment  all hard pass  specificity  mean prompt facts  j overall  j instructions and style  j aligns with objectives  j addresses commitments  j accounts for context  mean cost usd  p50 latency s
simple  25  0        0.68         0.84                     1.00        0.52            0.32           0.08         37.76              4.08       4.48                      4.64                      3.50                     3.40                    0.0042         1.45
oss     25  0        0.28         0.84                     1.00        0.28            0.12           0.07         37.76              2.85       3.24                      3.22                      2.50                     2.32                    0.00           8.22
layer0  25  0        0.80         0.92                     1.00        0.60            0.44           0.05         91.32              4.16       4.48                      4.64                      3.67                     3.62                    0.02           1.68

results: eval/results/20260926-045012_*.csv, summary appended to eval/results/summary.csv
```

### Where results land

- `eval/results/{ts}_{system}.csv` — one row per case
- `eval/results/{ts}_{system}_drafts.jsonl` — every draft, prompt, and judge/hard-test reasoning (preserved even when a case's evaluation fails partway through, for error analysis)
- `eval/results/summary.csv` — one aggregate row per (timestamp, system) run, appended
- `eval/results/{ts}_by_bucket.csv` — per-bucket breakdown, only written when `--report-by bucket` is used

### Pulling failures for error analysis

```
python analysis/pull_failures.py
```

Pulls every case that failed at least one hard test, plus the 10 lowest
judge-overall scores, deduped, capped at 30, from the most recent run. Writes
`analysis/failures.md`.

### How to add a system

Add a new file under `systems/` with a `draft(case) -> dict` function
returning `{"draft", "prompt_tokens", "completion_tokens", "latency_s",
"model", "backend", "prompt"}`, then register it in `systems/__init__.py`'s
`SYSTEMS` dict under a new name. It becomes available immediately as
`--system <name>` and is included automatically when running `--system all`.

## License

MIT
