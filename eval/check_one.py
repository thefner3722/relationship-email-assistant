"""Shows the CHECK list, the final email and the rationale for chosen cases, critic off.   python3 check_one.py [case ids...]  (a few cents)"""
import json, sys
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
seen = []
orig = drafting.parse_answer
def wrapped(text):
    """Wraps drafting.parse_answer and records every parsed answer for inspection."""
    out = orig(text); seen.append(out); return out
drafting.parse_answer = wrapped
out = []
for i in ids:
    seen.clear()
    r = A._run(cases[i])
    body, rationale, check = seen[-1] if seen else ("", "", "")
    out.append(f"=== {i} ===\nCHECK:\n{check or '(none: the model skipped the check)'}\n\nFINAL EMAIL:\n{r['draft']}\n\nRATIONALE:\n{rationale or '(none)'}\n")
text = "\n".join(out).replace("\\\n", "\n")
print(text)
(HERE / "results").mkdir(exist_ok=True)
p = HERE / "results" / f"check_one_{datetime.now():%Y%m%d-%H%M%S}.txt"
p.write_text(text); print("saved:", p)
