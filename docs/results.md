# Results (Milestone 3, 25 development cases)

Setup: 25 development cases from the public Enron data; judge gpt-6-sol, 5 valid runs; temperature 0; drafter without reasoning; 800-token output cap. All 70 golden cases come from development contacts; the 20 held-out test contacts are unused. Time is wall-clock for the whole drafting request (all model calls except the judge). Cost counts every model call. Raw files: `eval/results/`.

## Main comparison

| System | Judge (1-5) | All four hard tests | Cost per draft | Mean time (P95) |
|---|---|---|---|---|
| Simple prompt (limited context) | 4.08 | 32% | 0.42 cents | 1.6 s (2.4 s) |
| M2 full-history baseline | 4.16 | 44% | 2.42 cents | 1.8 s (2.5 s) |
| Alpha, default (no re-rank, A) | 4.22 | 24% | 1.41 cents | 2.0 s (3.1 s) |
| Alpha with re-rank (B) | 4.26 | 20% | 2.55 cents | 4.4 s (10.1 s) |
| Alpha, M3 prompt (A) | 3.76 | 52% | 1.71 cents | 3.5 s (4.7 s) |
| Alpha, M3 prompt with re-rank (B, 24 cases) | 3.62 | 46% | 3.0 cents | 6.9 s |

Hard-test pass rates for the default alpha: no fabrication 68%, no contradicted commitment 96%, no stale item 100%, no new commitment 32%.

## Noise
The standard error of a score difference is the standard deviation of the paired differences divided by the square root of the number of cases. A against B: 0.30 / 5 = 0.06 (25 cases); 0.10 for the 9 long-history cases. On the 24 cases both scored, the M3 prompt A scores 3.73 and B 3.62 (standard error 0.14). Differences below about twice the standard error are not strong evidence.

## Long and short histories
- Long (9 cases): simple 4.31 at 0.36 cents; M2 full history 4.37 at 5.38; A 4.30 at 1.51; B 4.43 at 4.67.
- Short (16 cases): simple 3.95 at 0.45; M2 full history 4.04 at 0.76; A 4.18 at 1.36; B 4.16 at 1.36 (search is skipped, so A and B are the same system).

## Prompt change test (21 cases both runs scored)
Earlier setup (M2 prompt, critic on): 4.25, 29% all hard tests, 2.87 cents. Restored prompt without critic: 4.20, 29%, 1.43 cents. Removing the critic alone does not explain the drop to the M3 prompt; the other changes were not isolated.

## Search test (61 cases, synthetic incoming emails built around known earlier emails)
Share of the needed emails found (121 in total): keyword 57%, meaning 64%, combined (default) 65% (79 of 121); with re-rank on the top 50, 80%; top 100, 86%; split plus re-rank, 94%. Re-rank and split used the full-size model; the cheaper re-ranker was checked on only 29 of the 61 cases. A message from the same thread counts as found. Because the incoming emails were model-generated, this measures retrieval of known supporting emails, not performance on natural correspondence.

## Safety and leakage
PENDING (section 5 of the report).
