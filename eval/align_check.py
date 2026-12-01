import json, os, sys, difflib
EV = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, EV)
os.chdir(EV)
os.environ.pop("ASSISTANT_NO_EMBED", None)
import providers, config
def fake(provider, model, prompt, *, max_tokens=0, temperature=0, cacheable=False, reasoning_effort=None, **kw):
    """Stand-in for call_model that returns a fixed draft, so the check runs without an API key."""
    return {"text": "Hi, Friday as planned works for me. Best regards, Vince", "prompt_tokens": 1, "completion_tokens": 1, "latency_s": 0.0, "model": model, "backend": provider}
providers.call_model = fake
import harness
from systems import assistant
cases = {c["id"]: c for c in harness.load_cases("dev", 25)}
stored = {}
for l in open("results/20261025-020610_assistant_drafts.jsonl"):
    r = json.loads(l); stored[r["id"]] = r["prompt"]
same = diff = 0; bad = []
for cid, old in stored.items():
    if cid not in cases:
        bad.append((cid, "case missing")); continue
    try:
        new = assistant.draft(cases[cid])["prompt"]
    except Exception as e:
        bad.append((cid, "error " + str(e)[:80])); continue
    if new == old: same += 1
    else:
        diff += 1
        sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
        ch = [(t, i2 - i1, j2 - j1) for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal"]
        bad.append((cid, "differs", len(old), len(new), ch[:4]))
print("identical:", same, "different:", diff, "of", len(stored))
for b in bad: print(b)
