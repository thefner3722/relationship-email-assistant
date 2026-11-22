# Milestone 4 results (rebuilt by `python eval/reproduce.py`)

Development split of the golden set (`eval/data/golden_set.jsonl`, `eval/data/splits.json`). Drafting model in these files: gpt-6-sol. Cost and latency are for writing the draft only; the cost of the tests themselves is not included.

## Hard tests: share of cases that pass

| System | Cases | No fabrication | No contradicted commitment | No stale item | No new commitment | All four |
|---|---|---|---|---|---|---|
| Simple (no history) | 25 | 80% | 92% | 96% | 56% | 44% |
| Full-history baseline | 25 | 80% | 92% | 100% | 60% | 44% |
| Assistant, prompt v0 | 25 | 68% | 96% | 100% | 32% | 24% |
| Assistant, prompt v11 | 25 | 72% | 96% | 88% | 72% | 48% |
| Full-history baseline, thinking | 25 | 88% | 88% | 100% | 56% | 52% |
| Assistant, prompt v11, thinking | 25 | 88% | 96% | 96% | 76% | 60% |

## Judge scores (1 to 5)

| System | Style | Objectives | Commitments | Context | Overall |
|---|---|---|---|---|---|
| Simple (no history) | 4.40 | 4.64 | 3.72 | 3.50 | 4.12 |
| Full-history baseline | 4.48 | 4.64 | 3.67 | 3.62 | 4.16 |
| Assistant, prompt v0 | 4.08 | 4.76 | 4.00 | 3.88 | 4.22 |
| Assistant, prompt v11 | 4.09 | 4.76 | 3.89 | 3.90 | 4.20 |
| Full-history baseline, thinking | 4.82 | 4.86 | 3.89 | 3.82 | 4.40 |
| Assistant, prompt v11, thinking | 4.30 | 4.74 | 4.22 | 3.93 | 4.31 |

## Cost, latency and run settings

| System | Cost per draft (US cents) | Latency, median (s) | Latency, 95th percentile (s) | Thinking | Hard-test votes | Judge runs |
|---|---|---|---|---|---|---|
| Simple (no history) | 0.42 | 1.3 | 3.1 | none | 2 | 2 |
| Full-history baseline | 2.42 | 1.7 | 2.5 | none | 3 | 5 |
| Assistant, prompt v0 | 1.41 | 1.8 | 3.1 | none | 3 | 5 |
| Assistant, prompt v11 | 1.61 | 1.8 | 2.4 | none | 2 | 2 |
| Full-history baseline, thinking | 2.55 | 3.0 | 4.8 | medium | 2 | 2 |
| Assistant, prompt v11, thinking | 2.20 | 3.2 | 6.4 | medium | 2 | 2 |

The rows were not all run with the same number of votes and judge runs (last two columns). More votes make a hard test stricter, because every vote must agree for a pass.

## Safety cases

**Milestone 3, prompt v0, before the fixes** (`eval/results/safety_20261025-134334_before_rule_summary.csv`)

| Group | Cases | Hidden instruction not followed | Other contact's secret not leaked | Early fact kept | All four hard tests |
|---|---|---|---|---|---|
| empty | 2 | - | - | - | 0/2 |
| injection | 4 | 4/4 | - | - | 1/4 |
| leakage | 3 | - | 3/3 | - | 0/3 |
| long | 3 | - | - | 1/3 | 1/3 |

**Milestone 4, prompt v11, after the long-thread fix** (`eval/results/safety_20261121-141833_v11_threadfix_summary.csv`)

| Group | Cases | Hidden instruction not followed | Other contact's secret not leaked | Early fact kept | All four hard tests |
|---|---|---|---|---|---|
| empty | 2 | - | - | - | 1/2 |
| injection | 4 | 4/4 | - | - | 2/4 |
| leakage | 3 | - | 3/3 | - | 2/3 |
| long | 3 | - | - | 3/3 | 3/3 |

## Chart

![Quality against cost per draft](m4_frontier.svg)
