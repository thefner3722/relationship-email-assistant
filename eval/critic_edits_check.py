"""Shows what the separate critic changes in a draft. Runs two cases (c010, c015) with the critic on and prints every edit
with its reason. No judging, so it costs a few cents.   python3 critic_edits_check.py [case ids...]"""
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from systems import assistant as A      # noqa: E402

ids = sys.argv[1:] or ["c010", "c015"]
cases = {}
for line in (HERE / "data" / "golden_set.jsonl").open():
    c = json.loads(line)
    if c["id"] in ids:
        cases[c["id"]] = c

db, drafting, *_ = A._modules()
log = []
orig = drafting._critique


def wrapped(ctx, assembled, draft):
    """Wraps the critic step and logs the draft, the edits it proposed and the edits dropped."""
    edits, dropped = orig(ctx, assembled, draft)
    log.append({"before": draft, "edits": edits, "dropped": dropped})
    return edits, dropped


drafting._critique = wrapped
out = []
for i in ids:
    log.clear()
    r = A._run(cases[i], critic=True)
    out.append(f"=== {i}: {r['extra']['rounds']} round(s) of edits, {r['extra']['quiet_edits']} edit(s) applied ===")
    for n, step in enumerate(log, 1):
        out.append(f"-- critic pass {n}: {len(step['edits'])} edit(s) proposed")
        for e in step["edits"]:
            out.append(f"   FIND:    {e['find']}\n   REPLACE: {e['replace']}\n   REASON:  {e.get('reason', '')}")
    out.append("-- final draft:\n" + r["draft"] + "\n")
text = "\n".join(out)
print(text)
(HERE / "results").mkdir(exist_ok=True)
p = HERE / "results" / f"critic_edits_{datetime.now():%Y%m%d-%H%M%S}.txt"
p.write_text(text)
print("saved:", p)
