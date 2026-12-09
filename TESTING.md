# Test record

Every build is tested the same way: the skill is run on claude.ai against live SEC data, twice per ticker in
separate chats, and the two values are compared. "Gap" is the difference over the lower value. The target is a
gap under 10%. Faults found in a round are fixed at the cause in the next build, and the round is run again.

Totals to December 9, 2026: **78 logged live runs, 19 companies** (AAPL, ADBE, AMZN, CAT, COST, CRM, DAL, DE,
HD, JNJ, KO, LIN, MCD, NFLX, NKE, NVDA, PG, UPS, XOM), across 18 versions.

## Round on v1.17 (7 companies, 14 runs)

| Ticker | Value, run a | Value, run b | Gap | Rating (a / b) | Minutes (a / b) |
|---|---|---|---|---|---|
| DE | $288.63 | $288.91 | 0.1% | DO NOT BUY / DO NOT BUY | 22.8 / 22.3 |
| DAL | $92.86 | $94.05 | 1.3% | BUY / BUY | 21.8 / 23.7 |
| NFLX | $44.04 | $45.21 | 2.7% | DO NOT BUY / DO NOT BUY | 15.0 / 13.2 |
| XOM | $121.29 | $124.69 | 2.8% | DO NOT BUY / DO NOT BUY | 22.7 / 16.7 |
| PG | $143.79 | $150.84 | 4.9% | DO NOT BUY / DO NOT BUY | 22.1 / 19.6 |
| MCD | $224.84 | $258.25 | 14.9% | DO NOT BUY / BUY ONLY AT TODAY'S PREMIUM | 31.9 / 35.2 |
| NVDA | $93.86 | $108.25 | 15.3% | DO NOT BUY / BUY ONLY AT TODAY'S PREMIUM | 11.7 / 12.0 |

5 of 7 pairs within 10%. The two misses come from growth judgment (NVDA: fiscal 2028 growth of +40% against
+63%; MCD: growth per segment against restaurants x revenue per restaurant). No rule was added to force them
together: a rule that removed that judgment would make the model worse.

## Round on v1.16 (9 companies, 18 runs)

| Ticker | Value, run a | Value, run b | Gap | Rating (a / b) | Minutes (a / b) |
|---|---|---|---|---|---|
| JNJ | $256.68 | $257.97 | 0.5% | BUY ONLY AT TODAY'S PREMIUM (both) | 33.4 / 32.3 |
| CRM | $142.15 | $140.26 | 1.3% | DO NOT BUY (both) | 24.4 / 20.5 |
| UPS | $102.93 | $104.66 | 1.7% | BUY ONLY AT TODAY'S PREMIUM (both) | 14.2 / 20.4 |
| LIN | $247.04 | $241.94 | 2.1% | DO NOT BUY (both) | 15.0 / 13.7 |
| HD | $206.70 | $199.61 | 3.6% | DO NOT BUY (both) | 16.9 / 11.9 |
| NKE | $24.53 | $26.26 | 7.1% | DO NOT BUY (both) | 17.9 / 20.7 |
| DAL | $85.84 | $79.50 | 8.0% | BUY / BUY ONLY AT TODAY'S PREMIUM | 26.1 / 23.1 |
| NVDA | $118.69 | $108.15 | 9.7% | BUY ONLY AT TODAY'S PREMIUM (both) | 17.1 / 14.3 |
| XOM | $209.24 | $134.00 | 56% | BUY / DO NOT BUY | 18.9 / 24.5 |

8 of 9 pairs within 10%. The XOM miss was a structure split: one run kept a U.S. / non-U.S. revenue split, the
other rebuilt four business segments. v1.17 fixed the cause and the XOM gap fell to 2.8%.

## Fixes that held from one round to the next

| Ticker | Gap before | Gap after | What changed |
|---|---|---|---|
| XOM | 56% (v1.16) | 2.8% (v1.17) | Draft gives the reportable segments, so both runs start from the same structure |
| CRM | 21.3% (v1.15) | 1.3% (v1.16) | Revenue lines taken from the income statement when no note split ties |
| DAL | 8.0% (v1.16) | 1.3% (v1.17) | Steadier starting points for margins and the terminal value |
| NKE | 11.4% (v1.15) | 7.1% (v1.16) | One rule per call that the runs had made differently |

## Benchmarks against hand-built models

- **General Dynamics (regression test).** The bundled GD example rebuilds to exactly $382.57 a share, a 12-month
  target of $400.79 and a cost of equity of 7.43% on every release. The hand-reviewed model it replays is at
  $397.80 (3.8% apart).
- **Apple, against a professor's model.** Same rating (DO NOT BUY), cost of equity 13.28% against 12.4 to 12.6%.
  See [docs/apple-benchmark.md](docs/apple-benchmark.md). The professor's workbook is not part of this repository.

## What the checker enforces

A model is blocked unless the balance sheet balances, history ties to the filings, every input has a reason and a
source, every cited source id resolves, and no number is hidden inside a forecast formula. Softer checks
(year-1 net income within 25% of the last actual, final-year capex against depreciation, growth against the
5-year trend) are warnings that the run must answer with a reason.

## Open faults

Version 1.18 fixes a crash in the draft on McDonald's filings. It was tested on a rebuilt copy of the filing
layout; the live rerun on MCD is still to do. Still open from the v1.17 round:

- MCD: share counts read a million times too small; the total liabilities and equity subtotal built from the
  wrong lines; lease lines dropped or doubled across label changes.
- PG: the current-assets subtotal omits cash and receivables; the September quarter's debt is carried forward.
- DE: segments mis-mapped in the draft; about $51B of financing receivables untagged.
- XOM: the ticker first resolves to the wrong SEC entity, so the data pull runs twice.
- High-beta companies: the cost of equity sits well above what analysts use (NVDA about 20% against 10 to 11%).

In each case the checker flagged the problem and the run repaired it before delivering, at a cost of several
minutes.
