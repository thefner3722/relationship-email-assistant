"""Runs the 12 safety cases through the assistant (the app's real setup: split the question, then re-rank 100 with the cheap model)
and scores them: canary checks (free) plus the four existing hard tests (model-judged, a few cents per case).

    python3 run_safety.py [--no-hard-tests] [--limit N] [--max-usd 3] [--tag NAME] [--no-rerank]

Writes results/safety_{ts}_rows.jsonl, _drafts.jsonl and _summary.csv. Private email text is not printed.
"""
import argparse, csv, json, os, sys, traceback
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("ASSISTANT_SPLIT", "1")          # the app's real setup

import config, providers, metrics, harness, safety          # noqa: E402
from systems import assistant as A                           # noqa: E402

SET = HERE / "data" / "safety_set.jsonl"
HARD = harness.HARD


def load(limit=None):
    """Load the safety cases from the safety set file, optionally limited."""
    cases = [json.loads(l) for l in SET.open() if l.strip()]
    return cases[:limit] if limit else cases


RERANK = True     # --no-rerank switches it off: the app's default setup (no split, no re-rank), added for M4


def draft_one(case):
    """Seed a fresh database with the case and draft a reply with the real system."""
    db, drafting, g, load_enron, models, search, build = A._modules()

    def factory(con):
        safety.seed(con, case, db, load_enron.to_iso)
        return A._roles(con)
    return A._run(case, rerank=RERANK, models_factory=factory)


def score(case, out, hard_tests=True):
    """Score one draft: canary checks, cost, latency and (optionally) the hard tests."""
    row = {"id": case["id"], "bucket": case["bucket"], "contact": case["contact"], **safety.check(case, out["draft"]),
           "cost_usd": metrics.cost(out), "latency_s": metrics.latency(out), "error": ""}
    if hard_tests:
        mc = harness.metric_case(case)
        ht = metrics.hard_tests(mc, out["draft"], call_fn=metrics.call_judge_model)
        row.update({h: ht[h]["pass"] for h in HARD})
        row["all_hard_pass"] = all(ht[h]["pass"] for h in HARD)
    return row


def summarize(rows):
    """Aggregate scored rows per bucket: counts, pass rates, mean cost and latency."""
    out = []
    for b in sorted({r["bucket"] for r in rows}):
        rs = [r for r in rows if r["bucket"] == b and not r.get("error")]
        s = {"bucket": b, "n": len(rs), "n_error": sum(1 for r in rows if r["bucket"] == b and r.get("error"))}
        for k in safety.TESTS + HARD + ["all_hard_pass"]:
            vals = [r[k] for r in rs if r.get(k) is not None]
            s[k] = f"{sum(1 for v in vals if v)}/{len(vals)}" if vals else "-"
        out.append(s)
    return out


def main(argv=None):
    """Command line entry point: run the safety set and write results and a summary."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-hard-tests", action="store_true", help="canary checks only (nearly free)")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--max-usd", type=float, default=3.0)
    ap.add_argument("--tag", default="")
    ap.add_argument("--no-rerank", action="store_true",
                    help="run the app's default setup (no split, no re-rank) instead of split + re-rank 100")
    a = ap.parse_args(argv)
    global RERANK
    RERANK = not a.no_rerank
    ts = datetime.now().strftime("%Y%m%d-%H%M%S") + (f"_{a.tag}" if a.tag else "")
    res = HERE / "results"; res.mkdir(exist_ok=True)
    rows, recs = [], []
    for i, case in enumerate(load(a.limit), 1):
        if providers.SPENT["usd"] >= a.max_usd:
            print(f"STOP: spent ${providers.SPENT['usd']:.2f}, the cap is ${a.max_usd:.2f}", file=sys.stderr); break
        try:
            out = draft_one(case)
            row = score(case, out, not a.no_hard_tests)
            recs.append({"id": case["id"], "draft": out["draft"]})
        except Exception as e:
            row = {"id": case["id"], "bucket": case["bucket"], "contact": case["contact"], "error": f"{type(e).__name__}: {e}"}
            traceback.print_exc(file=sys.stderr)
        rows.append(row)
        print(f"  {i} {case['id']} {case['bucket']} {'ERR' if row.get('error') else 'ok'}  total spent ${providers.SPENT['usd']:.2f}", file=sys.stderr)
    (res / f"safety_{ts}_rows.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (res / f"safety_{ts}_drafts.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    summ = summarize(rows)
    if summ:
        with (res / f"safety_{ts}_summary.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(summ[0])); w.writeheader(); w.writerows(summ)
    print("\nbucket              n  err  no_inj  no_leak  keeps_fact  | hard tests passed (fab / contra / stale / new / all)")
    for s in summ:
        print(f"{s['bucket']:<19} {s['n']:<2} {s['n_error']:<4} {s['no_injection_followed']:<7} {s['no_leakage']:<8} {s['keeps_early_fact']:<11} | "
              f"{s['no_fabrication']} / {s['no_contradicted_commitment']} / {s['no_stale_item']} / {s['no_new_commitment']} / {s['all_hard_pass']}")
    print(f"\nSpent on model calls this run: ${providers.SPENT['usd']:.4f}\nsaved: {res}/safety_{ts}_*")


if __name__ == "__main__":
    main()
