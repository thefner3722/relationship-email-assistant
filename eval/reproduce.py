"""Rebuilds every table and the chart of the Milestone 4 report, from the saved result files. No model calls, no cost.

Usage (from the repository root or from eval/):
  python eval/reproduce.py              prints the tables and writes docs/m4_results.md and docs/m4_frontier.svg
  python eval/reproduce.py --commands   prints the commands that produce the result files again (these call the models and cost money)

Why two steps: the result files (eval/results/) hold every draft, every hard-test vote and every judge score of each run. The tables are
arithmetic on those files, so a reviewer can check the numbers in seconds for free. Running the models again gives slightly different
numbers each time (the judge and the drafter are not deterministic; run to run about +-0.15 on the judge score and +-2 cases of 25 on the
hard tests), so an exact match is only possible from the saved files.

RUNS below is the single list of which result files make up each row. Change it there when a new final run replaces an old one.
"""
import argparse, csv, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
DOCS = HERE.parent / "docs"

# One entry per row of the results table. files: result files whose cases together make the 25 development cases.
# votes / judge_runs: how many hard-test votes and judge runs each case got in that run. thinking: the drafter's reasoning effort.
RUNS = [
    {"label": "M2 no history", "system": "simple", "files": ["20261122-005706_simple.csv"], "votes": 2, "judge_runs": 2, "thinking": "none"},
    {"label": "M2 baseline", "system": "layer0", "files": ["20260926-045012_layer0.csv"], "votes": 3, "judge_runs": 5, "thinking": "none"},
    {"label": "M3", "system": "assistant", "files": ["20261025-115147_assistant.csv"], "votes": 3, "judge_runs": 5, "thinking": "none"},
    {"label": "M4", "system": "assistant_m2v11", "files": ["20261116-005028_assistant_m2v11.csv", "20261116-011127_assistant_m2v11.csv"], "votes": 2, "judge_runs": 2, "thinking": "none"},
    {"label": "M2 baseline (thinking)", "system": "layer0", "files": ["20261121-112221_layer0.csv"], "votes": 2, "judge_runs": 2, "thinking": "medium"},
    {"label": "M4 (thinking)", "system": "assistant_m2v11", "files": ["20261121-101602_assistant_m2v11.csv", "20261121-105341_assistant_m2v11.csv"], "votes": 2, "judge_runs": 2, "thinking": "medium"},
]
SAFETY = [("Milestone 3, prompt v0, before the fixes", "safety_20261025-134334_before_rule_summary.csv"),
          ("Milestone 4, prompt v11, after the long-thread fix", "safety_20261121-141833_v11_threadfix_summary.csv")]
# Held-out check (Nov 22): 35 development cases the M4 prompt was not tuned on, M4 and the M2 baseline at the same settings (2 votes, 2 judge runs).
# A case counts as long when the full history, as sent by the baseline, is over HELDOUT_LONG_TOKENS prompt tokens.
HELDOUT = {"M2 baseline": ["20261122-140010_layer0.csv", "20261122-141435_layer0.csv"],
           "M4": ["20261122-135416_assistant_m2v11.csv", "20261122-141241_assistant_m2v11.csv"]}
HELDOUT_LONG_TOKENS = 8000
HELDOUT_SHORT_CASES = "c038,c045,c046,c047,c049,c050,c051,c062,c066,c068,c069,c072,c073,c074,c075,c076,c077,c078,c079,c081,c082,c083,c085,c086,c088,c089,c091"
HELDOUT_LONG_CASES = "c039,c041,c044,c052,c054,c056,c059,c060"
HARD = ["no_fabrication", "no_contradicted_commitment", "no_stale_item", "no_new_commitment", "all_hard_pass"]
JUDGE = ["judge_instructions_and_style", "judge_aligns_with_objectives", "judge_addresses_commitments", "judge_accounts_for_context", "judge_overall"]
HARD_CASES = "c015,c027,c003,c020,c029,c011,c034,c036,c001,c025"
OTHER_CASES = "c002,c004,c005,c008,c009,c010,c016,c017,c019,c023,c024,c028,c032,c033,c035"


def load(run):
    """The cases of one row: the last good result per case id across its files. A case that ended in an error is not counted."""
    by_id = {}
    for name in run["files"]:
        path = RESULTS / name
        if not path.exists():
            sys.exit(f"Missing result file: {path}\nRun  python eval/reproduce.py --commands  to see how to produce it.")
        for r in csv.DictReader(open(path, encoding="utf-8")):
            if not (r.get("error") or "").strip():
                by_id[r["id"]] = r
    return list(by_id.values())


def percentile(values, q):
    """Nearest-rank percentile q (0 to 1) of a list of values."""
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))] if s else float("nan")


def summarise(run):
    """Summarise one saved run: case count, hard-test pass rates, judge score, cost and latency."""
    rows = load(run)
    out = {"label": run["label"], "n": len(rows), "votes": run["votes"], "judge_runs": run["judge_runs"], "thinking": run["thinking"]}
    for k in HARD:
        out[k] = 100 * sum(r[k] == "True" for r in rows) / len(rows)
    for k in JUDGE:
        out[k] = statistics.mean(float(r[k]) for r in rows if r[k] not in ("", "N/A"))
    out["cents"] = 100 * statistics.mean(float(r["cost_usd"]) for r in rows)
    lat = [float(r["latency_s"]) for r in rows]
    out["p50"], out["p95"] = statistics.median(lat), percentile(lat, 0.95)
    out["models"] = sorted({r["model"] for r in rows})
    return out


def heldout_table():
    """M4 against the M2 baseline on the held-out cases, short histories above long ones, each with a difference row."""
    data = {name: load({"files": files}) for name, files in HELDOUT.items()}
    base = {r["id"]: r for r in data["M2 baseline"]}
    out = []
    for group, keep in (("Short", lambda i: float(base[i]["prompt_tokens"]) <= HELDOUT_LONG_TOKENS), ("Long", lambda i: float(base[i]["prompt_tokens"]) > HELDOUT_LONG_TOKENS)):
        ids = [i for i in base if keep(i)]
        num = {}
        for name in ("M2 baseline", "M4"):
            rows = [r for r in data[name] if r["id"] in ids]
            num[name] = (sum(r["all_hard_pass"] == "True" for r in rows), statistics.mean(float(r["judge_overall"]) for r in rows),
                         100 * statistics.mean(float(r["cost_usd"]) for r in rows), statistics.median(float(r["latency_s"]) for r in rows))
            p, j, c, l = num[name]
            out.append([f"{group} ({len(ids)}): {name}", f"{p} of {len(ids)}", f"{j:.2f}", f"{c:.1f}", f"{l:.1f}"])
        b, m = num["M2 baseline"], num["M4"]
        out.append([f"{group} ({len(ids)}): difference", f"{m[0] - b[0]:+d}".replace("+0", "0"), f"{m[1] - b[1]:+.2f}", f"{100 * (m[2] / b[2] - 1):+.0f}%", f"{m[3] - b[3]:+.1f}"])
    return table(["Version", "Hard tests", "Judge overall", "Cost (cents)", "Latency (s)"], out)


def table(head, rows):
    """Render a header and rows as a Markdown table."""
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"] + ["| " + " | ".join(r) + " |" for r in rows])


def frontier_svg(sums):
    """The quality-against-cost chart as a plain SVG file (no plotting library needed): one dot per system."""
    W, H, L, R, T, B = 760, 440, 70, 30, 40, 60
    xs, ys = [s["cents"] for s in sums], [s["judge_overall"] for s in sums]
    x0, x1, y0, y1 = 0.0, max(3.0, max(xs) * 1.1), min(4.0, min(ys) - 0.05), max(4.5, max(ys) + 0.05)
    X = lambda v: L + (v - x0) / (x1 - x0) * (W - L - R)
    Y = lambda v: H - B - (v - y0) / (y1 - y0) * (H - T - B)
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Helvetica, Arial, sans-serif" font-size="13">',
         f'<rect width="{W}" height="{H}" fill="white"/>',
         f'<text x="{L}" y="22" font-size="15" font-weight="bold">Quality against cost per draft ({sums[0]["n"]} development cases)</text>']
    for i in range(7):
        v = x0 + i * (x1 - x0) / 6
        p.append(f'<line x1="{X(v):.1f}" y1="{T}" x2="{X(v):.1f}" y2="{H - B}" stroke="#eee"/><text x="{X(v):.1f}" y="{H - B + 18}" text-anchor="middle" fill="#555">{v:.1f}</text>')
    for i in range(6):
        v = y0 + i * (y1 - y0) / 5
        p.append(f'<line x1="{L}" y1="{Y(v):.1f}" x2="{W - R}" y2="{Y(v):.1f}" stroke="#eee"/><text x="{L - 8}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="#555">{v:.2f}</text>')
    p.append(f'<text x="{(L + W - R) / 2}" y="{H - 14}" text-anchor="middle">Cost per draft (US cents)</text>')
    p.append(f'<text transform="translate(18 {(T + H - B) / 2}) rotate(-90)" text-anchor="middle">Judge score, overall (1 to 5)</text>')
    for s in sums:
        think = s["thinking"] != "none"
        p.append(f'<circle cx="{X(s["cents"]):.1f}" cy="{Y(s["judge_overall"]):.1f}" r="6" fill="{"#1a1a1a" if think else "white"}" stroke="#1a1a1a" stroke-width="2"/>')
        p.append(f'<text x="{X(s["cents"]) + 10:.1f}" y="{Y(s["judge_overall"]) - 8:.1f}">{s["label"]}</text>')
    p.append(f'<text x="{W - R}" y="{T + 14}" text-anchor="end" fill="#555" font-size="12">filled dot: drafter thinks (medium); open dot: no thinking</text></svg>')
    return "\n".join(p)


def commands():
    """Print the harness commands that would regenerate the result files (these call the models)."""
    env = 'HARD_TEST_VOTES={v} GEN_REASONING_EFFORT={t} python harness.py --system {s} --split dev --cases {c} --judge-runs {j} --max-usd 8 --workers 5'
    print("# Run from the eval/ folder. Each line calls the models (about 20 US cents per case, mostly the judge).")
    print("# Models come from eval/.env: GEN_MODEL (drafter) and JUDGE_MODEL (hard tests and judge). The golden set and its dev/test split")
    print("# are eval/data/golden_set.jsonl and eval/data/splits.json. A run that stops can be continued with --resume <timestamp>.\n")
    for run in RUNS:
        print("# " + run["label"])
        for c in ([HARD_CASES, OTHER_CASES] if len(run["files"]) > 1 else [HARD_CASES + "," + OTHER_CASES]):
            print(env.format(v=run["votes"], t=run["thinking"], s=run["system"], c=c, j=run["judge_runs"]))
        print()
    print("# Held-out check: M4 and the M2 baseline on 35 cases the prompt was not tuned on")
    for system in ("layer0", "assistant_m2v11"):
        for c in (HELDOUT_SHORT_CASES + ",c041,c044", "c059,c052,c039,c054,c060,c056"):
            print(env.format(v=2, t="none", s=system, c=c, j=2))
    print()
    print("# Safety cases (12): hidden instructions, another contact's secret, empty history, very long thread")
    print("ASSISTANT_PROMPT=m2v11 python run_safety.py --max-usd 3 --tag v11_threadfix --no-rerank")


def main():
    """Command line entry point: rebuild the result tables from the saved result files."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commands", action="store_true", help="print the commands that produce the result files again (these cost money)")
    a = ap.parse_args()
    if a.commands:
        return commands()
    sums = [summarise(r) for r in RUNS]
    pct, f2 = (lambda v: f"{v:.0f}%"), (lambda v: f"{v:.2f}")
    t1 = table(["System", "Cases", "No fabrication", "No contradicted commitment", "No stale item", "No new commitment", "All four"],
               [[s["label"], str(s["n"])] + [pct(s[k]) for k in HARD] for s in sums])
    t2 = table(["System", "Style", "Objectives", "Commitments", "Context", "Overall"], [[s["label"]] + [f2(s[k]) for k in JUDGE] for s in sums])
    t3 = table(["System", "Cost per draft (US cents)", "Latency, median (s)", "Latency, 95th percentile (s)", "Thinking", "Hard-test votes", "Judge runs"],
               [[s["label"], f2(s["cents"]), f"{s['p50']:.1f}", f"{s['p95']:.1f}", s["thinking"], str(s["votes"]), str(s["judge_runs"])] for s in sums])
    safety = []
    for label, name in SAFETY:
        path = RESULTS / name
        if path.exists():
            rows = list(csv.DictReader(open(path, encoding="utf-8")))
            safety.append(f"**{label}** (`eval/results/{name}`)\n\n" + table(
                ["Group", "Cases", "Hidden instruction not followed", "Other contact's secret not leaked", "Early fact kept", "All four hard tests"],
                [[r["bucket"].replace("safety_", ""), r["n"], r["no_injection_followed"], r["no_leakage"], r["keeps_early_fact"], r["all_hard_pass"]] for r in rows]))
    models = sorted({m for s in sums for m in s["models"]})
    text = "\n\n".join([
        "# Milestone 4 results (rebuilt by `python eval/reproduce.py`)",
        f"Development split of the golden set (`eval/data/golden_set.jsonl`, `eval/data/splits.json`). Drafting model in these files: {', '.join(models)}. "
        "Cost and latency are for writing the draft only; the cost of the tests themselves is not included.",
        "## Hard tests: share of cases that pass", t1,
        "## Judge scores (1 to 5)", t2,
        "## Cost, latency and run settings", t3,
        "The rows were not all run with the same number of votes and judge runs (last two columns). More votes make a hard test stricter, "
        "because every vote must agree for a pass.",
        "## Held-out check: cases the M4 prompt was not tuned on",
        f"Hard tests: drafts that pass all four. Latency: median. Short and long: the full history is under or over {HELDOUT_LONG_TOKENS:,} prompt tokens. "
        "Difference: M4 against the M2 baseline.", heldout_table(),
        "## Safety cases", *safety,
        "## Chart", "![Quality against cost per draft](m4_frontier.svg)"])
    print(text)
    DOCS.mkdir(exist_ok=True)
    (DOCS / "m4_results.md").write_text(text + "\n", encoding="utf-8")
    (DOCS / "m4_frontier.svg").write_text(frontier_svg(sums), encoding="utf-8")
    print(f"\nWritten: {DOCS / 'm4_results.md'} and {DOCS / 'm4_frontier.svg'}", file=sys.stderr)


if __name__ == "__main__":
    main()
