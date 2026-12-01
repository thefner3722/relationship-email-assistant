"""Prints the step trace of one draft request: what happened, in order, with timings.

Usage:
  python show_trace.py            the latest request        [uses ASSISTANT_DB, or assistant.db]
  python show_trace.py 412        the request that produced draft 412
  python show_trace.py 412 path/to/file.db

Each line: milliseconds since the request started, the step, and its facts. Steps: request (the user's input), commitments_update,
retrieval (search), context (what went into the prompt), model_call (one per call), search_tool, output (the draft), error.
The trace holds counts, ids, models, tokens and cost, never email text. The full prompt of a draft is shown by the Context pop-over.
"""
import json, sys
import db


def render(steps):
    """Render trace steps as text, one line per step."""
    if not steps:
        return "No trace found."
    lines = [f"trace {steps[0]['trace_id']}  draft {steps[0]['draft_id']}  started {steps[0]['at']} UTC"]
    for s in steps:
        facts = "  ".join(f"{k}={json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
                          for k, v in s["detail"].items() if v not in (None, "", [], {}))
        lines.append(f"{s['ms']:>7} ms  {s['step']:<18} {facts}")
    return "\n".join(lines)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] in ("-h", "--help"):
        print(__doc__); sys.exit(0)
    draft = int(a[0]) if a and a[0].isdigit() else None
    con = db.connect(a[1] if len(a) > 1 else db.default_path())
    print(render(db.trace_steps(con, draft)))
