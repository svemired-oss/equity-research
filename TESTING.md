# Test record

The skill is tested on claude.ai against live SEC data, in two ways. In a **paired round** (versions up to 1.17)
each company is run twice in separate chats and the two values are compared: "gap" is the difference over the
lower value, and the target is a gap under 10%. Starting with version 1.22, selected builds had **single runs** on companies chosen to test
the changes in each build. Stryker was also run three times on the same day on version 2.5.
Versions 1.24, 2.1, 2.4.1 and 2.5.3 were tested on frozen inputs only.
Faults found in live runs are fixed at the cause in the next build.

Totals to December 9, 2026: **78 logged live runs, 19 companies** (AAPL, ADBE, AMZN, CAT, COST, CRM, DAL, DE,
HD, JNJ, KO, LIN, MCD, NFLX, NKE, NVDA, PG, UPS, XOM), across 18 versions. Since then, 23 single live runs on
versions 1.22 to 2.5.2 (set out below), which added Stryker, Union Pacific and Philip Morris: **101 logged live
runs on 22 companies** to December 16, 2026.

Two kinds of evidence are kept apart on this page:

- **Live runs.** Real runs on claude.ai against live data. The figures below are transcribed from each run's
  checker report. Up to version 1.20 the inputs behind a run stayed in its chat, so a live run cannot be replayed.
  From version 1.21 each run writes an evidence bundle that can be.
- **Tests on frozen inputs.** 99 tests that anyone can run with two commands, 75 offline and 24 that recalculate the workbook (see [tests/](tests/)). They use the
  data packs bundled with the skill and pages saved from SEC filings, so they give the same answer every time.

Each round is scored on two measures, because they can disagree: how close the two values are, and whether the
two runs reach the same rating.

| Round | Pairs within 10% on value | Pairs with the same rating |
|---|---|---|
| v1.17 (7 companies) | 5 of 7 | 5 of 7 |
| v1.16 (9 companies) | 8 of 9 | 7 of 9 |
| Both | 13 of 16 | 12 of 16 |

A rating can change inside the 10% band: the two Delta runs on v1.16 were 8.0% apart and still split, because
the rating compares the 12-month return with the cost of equity and one run cleared that test at only one of the
two market premiums.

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

5 of 7 pairs within 10%, and 5 of 7 with the same rating: the two that missed on value are the two that split
on rating. Both come from growth judgment. What differed between the runs:

| Pair | Assumptions that differed |
|---|---|
| NVDA | Fiscal 2028 revenue growth +40% against +63%; the stake in other companies valued at $65.5 billion against $109.7 billion; return on new equity 33% against 30% |
| MCD | Revenue built as growth per segment against restaurants x revenue per restaurant; cost of equity 8.08% against 7.89%; later-year buybacks |

No rule was added to force them together: a rule that removed that judgment would make the model worse.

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

8 of 9 pairs within 10%, and 7 of 9 with the same rating. What differed in the two pairs that split on rating:

| Pair | Assumptions that differed |
|---|---|
| XOM | Structure: one run kept a U.S. / non-U.S. revenue split, the other rebuilt four business segments; cost of equity 6.18% against 7.06% |
| DAL | 8.0% apart on value. The weights of the three cost of equity estimates (71 / 18 against 43 / 43 on the two main ones), so one run cleared the rating test at both premiums and the other at one |

v1.17 fixed the cause of the XOM split and its gap fell to 2.8%.

## Fixes that held from one round to the next

| Ticker | Gap before | Gap after | What changed |
|---|---|---|---|
| XOM | 56% (v1.16) | 2.8% (v1.17) | Draft gives the reportable segments, so both runs start from the same structure |
| CRM | 21.3% (v1.15) | 1.3% (v1.16) | Revenue lines taken from the income statement when no note split ties |
| DAL | 8.0% (v1.16) | 1.3% (v1.17) | Steadier starting points for margins and the terminal value |
| NKE | 11.4% (v1.15) | 7.1% (v1.16) | One rule per call that the runs had made differently |

## Outside review of v1.18, fixed in v1.21

An independent reviewer read version 1.18 and its four example workbooks and reported faults in how the method
was implemented. Each finding was reproduced on the earlier version before anything was changed. All but one
reproduced; that one was a deliberate rule, and the checker now shows its figures more clearly. The method was
not changed: FCFE from net income and the changes in the balance sheet, discounted at the cost of equity.

| Area | What was wrong | What v1.21 does |
|---|---|---|
| Forecast dates | A company whose year ends in January had its forecast years dated a year early (Home Depot, J&J); a year that had partly passed was counted in full (Deere) | Forecast years end on the company's own fiscal year ends, 52/53-week years included, and only the part of a year still ahead of the valuation date is counted |
| Debt | Deere: 13.8 of 63.9 billion of borrowings treated as debt. Adobe: the current part of its notes left out of the leverage ratio | Every borrowing line on the balance sheet is debt; one reconciled figure feeds interest, borrowing and leverage; a company with a finance arm is flagged and its lending is compared with its borrowings |
| Reported cash flow | J&J's history left dividends in, so the forecast looked 3.6x history when it was 1.25x | Dividends and buybacks are found whatever tag the company uses, and history is bridged to the forecast's definition |
| Compiler and checker | A placeholder passed as a reason; a reported figure could be changed in passing; a key written twice or misspelt was dropped in silence | Each stops the run with a message that names the line |
| Data pull | A failed yield source was reported as a failed SEC pull; a same-day rerun reused the first company's data | The failed source is named, the yield comes from the Treasury's own feed, and cached data is tied to the inputs it was fetched with |

Tests (`python3 tests/run_tests.py`, then `--recalc`): the review's **33** offline cases and **11** recalculation
cases all pass from v1.21 on. On v1.20, 28 and 8 of them fail; the rest are controls that pass on both.

Before and after on identical frozen inputs (`tests/before_after.py`). The packs carry test decisions, so these
show what the code changes, not an analyst's view:

| | Value | 12-month target | Cost of equity | Rating | Cause |
|---|---|---|---|---|---|
| General Dynamics (bundled example) | 382.57, unchanged | 400.79, unchanged | 7.43% | BUY, unchanged | December 31 year end, same debt |
| Coca-Cola | 66.22, unchanged | 67.95 to 67.94 | 6.87% | DO NOT BUY, unchanged | Debt taken from the balance sheet (0.2% higher) |
| Costco | 368.70 to 368.57 | 387.50 to 387.57 | 8.74% | DO NOT BUY, unchanged | Years end on Costco's own Sundays, one of them a 53-week year |
| Adobe | 245.02 to 243.33 | 268.08 to 266.22 | 12.80% to 12.87% | BUY, unchanged | Dates (245.02 to 244.87), then debt 4,766 to 6,363 million in the leverage ratio |

FCFE by year, terminal-year FCFE and share counts are the same before and after in all four.

What the fixes mean for the four published examples is in [examples/README.md](examples/README.md): on the date
correction alone Home Depot's value would be about 9% lower and J&J's about 6% lower, Deere's 0.8% lower and
Delta's unchanged, with no rating change. Those workbooks cannot be rebuilt (their inputs were not saved), so the
figures come from changing one thing at a time in the published files.

**Not yet tested:** a full live round on v1.21 to v2.1 (v1.22 and v1.23 have had single runs, below). The
data sources are blocked where the build is made, so the failure paths of the data pull are simulated and the
fixes are tested on saved filings, not on fresh runs.

## v1.22: a finance arm's lending starts held, like its borrowings

A company with a finance arm (Deere, Caterpillar) borrows to lend. The v1.21 draft held every borrowing line flat
and let the lending move with sales, so the two started on different bases and the difference passed through
owners' cash flow without anyone deciding it. From v1.22 the draft starts both held flat: the borrowing lines, the
lending to customers and the equipment leased to them. It is a starting point; a run that expects the arm's book
to grow changes both sides the same way and gives the reason, and the checker still compares the two.

Two tests were added (one offline on Caterpillar's pack and Deere's real balance sheet lines, one recalculated on
Caterpillar's pack built end to end), which makes **34** offline and **12** recalculation cases. Both new cases
fail on v1.21 and pass on v1.22; the other 44 pass on both.

| On identical frozen inputs, v1.21 to v1.22 | Value | 12-month target | Cost of equity | Rating |
|---|---|---|---|---|
| General Dynamics, Coca-Cola, Costco, Adobe (no finance arm) | unchanged | unchanged | unchanged | unchanged |
| Caterpillar (test decisions, not a view of the company) | 168.90 to 172.93 | 173.67 to 177.70 | 14.79%, unchanged | DO NOT BUY, unchanged |

On Caterpillar's pack the lending stays at 24,921 million over the forecast beside borrowings of 43,330 million;
under v1.21 it drifted to 27,007 million and owners' cash flow carried the 2,086 million.

## v1.22 live, and v1.23: charts and two draft faults

Version 1.22 was run live once each on McDonald's and Deere on December 13, 2026. These are single runs, not a
round of pairs.

| Company | Value per share | 12-month target | Cost of equity | Price | Rating | Checker | Earlier runs |
|---|---|---|---|---|---|---|---|
| McDonald's | 236.23 | 242.91 | 8.03% | 283.78 | DO NOT BUY | Passed with 6 warnings | 231.50 and 232.71 on v1.18 |
| Deere | 254.17 | 264.26 | 11.32% | 629.22 | DO NOT BUY | Passed with 8 warnings | 288.63 and 288.91 on v1.17 |

McDonald's moved by 1.5 to 2%, inside what two runs of one version differ by. Deere is 12% lower, and the cause is
the review's debt correction: all three borrowing lines are now counted (63.9 billion, where the earlier runs
counted 13.8 billion and grew it with sales) and held beside 59.0 billion of lending.

Both runs still had to repair figures the draft misread, each as a recorded correction. Version 1.23 fixes the two
largest at the cause, each with a test on the company's own SEC data that v1.22 fails:

| Company | What the draft did | Cause | From v1.23 |
|---|---|---|---|
| McDonald's | Year-end share count read as 0.001 million | The weighted average is tagged in millions and the cover count in single shares; the two were compared as if on one scale | Every share figure is brought to single shares before any comparison: 710.4 million, from the cover |
| Deere | Financing receivables empty for 2022 to 2025 | The 2021 filing shows the two lines on the face of the balance sheet; later filings report them under one tag on rows headed Unrestricted and Securitized, which the draft dropped as a breakdown | A row under a heading is dropped only when a face line holds the same years; otherwise it continues the face line. All five years read, and the totals foot |

Version 1.23 also adds the charts described in the README. They are drawn by the build script from the model's own
cells and need no decision in a run. Two of them (the value range and "What moves the value most") show scenario
results, which a formula cannot hold; the checker writes those values in dated "as of build", recalculates, and
confirms that every number outside the Charts sheet equals the workbook it checked.

Five tests were added, which makes **38** offline and **13** recalculation cases: the two above, the charts built
for every shape of model (no scenario switches, one, more than seven revenue lines, four years of history, no
forward beta), the charts kept when the workbook cannot be recalculated, and the charts still present and still
live after recalculation. The four new offline cases fail on v1.22; the other 34 pass on both.

| On identical frozen inputs, v1.22 to v1.23 | Value | 12-month target | Cost of equity | Rating |
|---|---|---|---|---|
| General Dynamics, Coca-Cola, Costco, Adobe, Caterpillar | unchanged | unchanged | unchanged | unchanged |

**Not yet tested:** the charts in Excel itself (they were checked as LibreOffice draws them), and a live run on
v1.23 (both followed on December 14: next section). **Still open** from the two v1.22 runs: McDonald's other comprehensive income off by rounding ($1 to 2
million), and Deere's segment operating profit, which the run typed in.

## v1.23 live on four companies, and v1.24

Version 1.23 was run live once each on four companies of different kinds on December 14, 2026 (prices of
December 11). These are single runs, not a round of pairs.

| Company | Value per share | 12-month target | Cost of equity | Price | Rating | Checker | Earlier runs |
|---|---|---|---|---|---|---|---|
| Deere | 222.64 | 231.40 | 12.07% | 629.22 | DO NOT BUY | PASSED, 7 warnings, 23.9 min | v1.22: 254.17 |
| McDonald's | 236.63 | 243.89 | 7.91% | 283.78 | DO NOT BUY | PASSED, 7 warnings, about 15 min | v1.22: 236.23 |
| Nvidia | 93.71 | 101.77 | 19.01% | 127.53 | DO NOT BUY | PASSED, 18 warnings, about 16 min | v1.17: 93.86 and 108.25 |
| Exxon Mobil | 147.27 | 152.32 | 6.29% | 152.54 | BUY ONLY AT TODAY'S PREMIUM | PASSED, 12 warnings, about 17 min | v1.17: 121.29 and 124.69, both DO NOT BUY |

**What held.** Both v1.23 draft fixes worked on live data: McDonald's share count needed no correction, and
Deere's financing receivables were read with no corrected figure (the v1.22 run restored eight). Every workbook
carried its charts (12 to 14), and in each the checker confirmed that the delivered workbook is the one it checked.
The charts have since been opened in Excel.

**What moved, and why.** Deere came out 12% lower and Exxon about 20% higher than earlier runs, and in both the
cause was a cost of equity choice made by the run, not the draft or the forecast. On Deere the run left two of five
peers out of the peer beta because their full borrowings were not tagged (peer beta 1.50 against about 1.15). On
Exxon the run led with the company's own five-year beta where the earlier run led with the peers (cost of equity
6.29% against 7.68%); the checker's figure test disagreed and said so as a warning. Which betas count is now the
largest source of spread between runs, and it is open.

**Still open:** the two cost of equity points above; the Exxon data pull took the June quarter's 10-Q although the
September quarter was out; segment operating income is still typed by the run on Deere and Exxon; McDonald's
rounding ties of $1 to 2 million; and three chart items (blank leading years when segment history is shorter than
five years, a stretched value-range scale when the cost of equity is low, a last Charts page with one chart).

**Version 1.24** changes one thing: the Charts sheet sits at the end of the workbook, just before Sources. The
General Dynamics workbook built by v1.23 and by v1.24 on the same date has all 14,656 cells equal, as formulas and
as recalculated values. All 51 tests of that version pass; one of them (the sheet position) fails on v1.23.
**Not yet tested:** a live run on v1.24.

## v2.1: a risk profile in five sheets

Version 2.1 adds five sheets (Risk Summary, Risk Register, Credit and Liquidity, Market Risk, Stress Tests), a new
sheet order and tabs in three colours. It has been tested on frozen inputs and on saved SEC filings. **Not yet
tested:** a live run, and the new sheets in Excel itself (they were checked in LibreOffice).

**The valuation is untouched.** The risk sheets report; no cell of the model reads them.

| Check | Result |
|---|---|
| General Dynamics baseline | 382.57 / 400.79 / 7.43%, as on every release; parity holds |
| Coca-Cola, Costco, Adobe, Caterpillar on frozen inputs, v1.24 against v2.1 | Value, target, cost of equity, rating, warnings and bull and bear values identical |
| The 13 older sheets of the General Dynamics workbook, v1.24 against v2.1 | All 5,209 filled cells equal as written; only the sheet order differs |
| The same model with and without a risk section | No cell outside the five risk sheets changes; no formula or chart outside them reads them |

**The risk figures are recomputed by the test.** On the General Dynamics example the recalculated workbook's
volatility, worst month, largest fall from a peak, debt, net debt, EBITDA, interest cover, liquidity, every stress
test row, each register risk's dollars a share, impact, score and rating, the area ratings, the overall rating and
the top five all equal a calculation the test makes on its own from the price history, the statements and the
checker's scenario runs.

**The reader was tested on five real 10-K filings** (fiscal 2025, saved in [tests/](tests/)), because companies lay
this part of a filing out differently:

| Company | Risk factors found | What was different |
|---|---|---|
| General Dynamics | 14 | Legal proceedings only point to a note; the note is brought in |
| Apple | 28 | Page headers and footers inside the text |
| Exxon Mobil | 23 | Short italic lead-ins as captions; market risk and litigation both point elsewhere |
| McDonald's | 25 | The annual report is filed as the 10-K, so Item 1A gives only a page number |
| Deere | 28 | A different filing agent's layout; market risk points elsewhere |

**The bundled General Dynamics example carries a real register**: 15 risks read from the fiscal 2025 10-K and from
S&P's research update of May 28, 2026 (rated A, outlook positive). On it the checker reports an overall rating of
Moderate, with market and model risk Elevated because most of the value lies beyond the forecast years: one more
point of cost of equity takes the value from 382.57 to 314.72. Every driver at its bear case gives 344.51, and the
severe case (all of it together) 271.75.

**Also fixed:** the uploaded-10-K path stopped on a filing that a browser had written back out, because the tag
names arrive in lower case there. It now reads them, with a test on a real filing that v1.24 fails.

All 60 tests pass (46 offline, 14 that recalculate workbooks); nine of them are new and fail on v1.24.

## v2.2: four analysis sheets

Version 2.2 adds four sheets after the charts: Scenarios, Price Implied, Returns and Earnings Quality. It has been
tested on frozen inputs. **Not yet tested:** a live run, and the new sheets in Excel itself (they were checked in
LibreOffice).

**The valuation is untouched.** The four sheets report; no cell of the model reads them.

| Check | Result |
|---|---|
| General Dynamics baseline | 382.57 / 400.79 / 7.43%, as on every release; parity holds |
| Coca-Cola, Costco, Adobe, Caterpillar on frozen inputs, v2.1 against v2.2 | Value, target, cost of equity, rating and bull and bear values identical; one warning more each, because the test inputs give no probabilities |
| The 18 older sheets of the General Dynamics workbook, v2.1 against v2.2 | All 6,808 filled cells equal as written, with their formats, print areas and tab colours |
| The same model built with the four sheets left empty | No cell anywhere else changes; no formula or chart outside the four sheets reads them |
| Thirteen shapes of model (no switches, one switch, no forward beta, no price history, no reported cash flow, four years of history, four other companies) | All four sheets build; every formula on them reads the model's own sheets only |

**The figures are recomputed by the test.** On the General Dynamics example after the full check:

- **Scenarios.** The three values equal the checker's own scenario runs. The weighted value, the gain and loss
  around the price and the two break-even probabilities equal a calculation the test makes from those runs and the
  example's probabilities.
- **Price Implied.** The implied terminal growth (2.31%) and the implied cost of equity (7.53%) are each typed into
  the model's own cell on a copy of the workbook; the copy is recalculated, and the DCF sheet returns the price,
  374.17, to the cent both times. The checker makes the same two solves in Python on every run and fails the model
  if the sheet disagrees.
- **Returns and Earnings Quality.** Return on equity, return on assets, net margin, the tax rate, cash conversion,
  accruals, free cash flow and share-based pay equal figures computed from the reported numbers in the model file.
  Every result of the ten-test scan follows from the printed thresholds.
- **Live.** With one Cover switch set to bull, the Scenarios sheet says its bear and bull figures are out of date
  and Price Implied follows the new value.

**The bundled General Dynamics example carries its own probabilities**: bull 20%, base 55%, bear 25%, with the
reason beside them. On it the checker reports bear 344.51, base 382.57 and bull 422.64, a probability-weighted value
of 381.07 (1.8% above the price), and a scan that reads Clear on all ten tests. The weights are an example of the
judgment a run states, not a rule.

**What a run cannot get past.** Probabilities that do not add to 1, a case left out or 25 written for 25% stop the
model from compiling. Missing probabilities are listed at every compile and warned by the checker, and the sheet
then shows 25 / 50 / 25 marked as a starting point, not a judgment. A base case that is not the most likely of the
three draws a warning, because then the base assumptions are the thing to change.

All 64 tests pass (49 offline, 15 that recalculate workbooks); four of them are new, and six fail on v2.1 (the new
ones, and those that name the sheet order).

## v2.2 live, and v2.3: 19 sheets and a Start here guide

Version 2.2 was run live on claude.ai on December 14, once each on three companies chosen to differ (a franchisor
with negative equity, a software company, a manufacturer with a finance arm). All three passed the checker, filled
the nine new sheets, and delivered the workbook that was checked.

| Company | Value / 12-month target | Cost of equity | Rating | Price | Weights (bull / base / bear) | Weighted value | Run time |
|---|---|---|---|---|---|---|---|
| McDonald's | 231.83 / 238.59 | 8.02% | DO NOT BUY | 283.78 | 20 / 55 / 25 | 230.69 | about 19 min |
| Adobe | 216.57 / 231.61 | 12.97% | BUY ONLY AT TODAY'S PREMIUM | 207.89 | 20 / 50 / 30 | 212.83 | about 18 min |
| Deere | 256.72 / 267.55 | 11.38% | DO NOT BUY | 629.22 | 25 / 50 / 25 | 258.16 | about 27 min |

Reading the 10-K's risk factors adds three to five minutes to a run. The live runs showed three faults on the
report sheets, none of which touched a value, and the workbook read as too many sheets for a first-time reader.
Version 2.3 answers both:

| Found live on 2.2 | Fixed in 2.3 |
|---|---|
| Deere's credit risk read "not measured": its income statement has no operating income line | the credit part takes pretax income plus interest expense, on the same consolidated basis as the debt, and says so |
| McDonald's return on equity read 2,902.6% in 2027 and leverage 190x, over equity that is barely positive | return on equity and leverage read n/a when equity is negative at either year end or assets exceed ten times equity |
| Adobe's capital spending / depreciation read 28% (a Flag), because the depreciation line held the amortization of acquired intangibles; Deere's held leased-equipment depreciation | the draft records property depreciation from the 10-K's tags, and Returns and the scan read it: Adobe now 1.01x |
| 22 sheets, each looking equally important | 19 sheets (three pairs of report sheets share a sheet, the second part below and printed from a new page) and a Start here guide on the Cover with a link to every sheet |

**The valuation is untouched.** Every change is on the report sheets or the Cover's layout.

| Check | Result |
|---|---|
| General Dynamics baseline | 382.57 / 400.79 / 7.43%, as on every release; parity holds |
| Coca-Cola, Costco, Adobe, Caterpillar on frozen inputs | Value, target, cost of equity and rating as on v2.2 |
| General Dynamics, v2.2 against v2.3 | The model sheets, Charts, Risk Register, Stress Tests and Sources equal cell for cell; each merged part holds the same values as the v2.2 sheet it came from |
| The guide | Names every sheet once and links to it; each part below another links to the row where it starts |
| Thin or negative equity, typed into the model and recalculated | Return on equity reads n/a for the three years it should and a ratio once equity recovers |
| Adobe and Caterpillar drafts | Property depreciation recorded (Adobe 226 of 818 in the last year); Coca-Cola and Costco, whose filings split nothing out, keep the depreciation line |

Tests: 52 on frozen inputs (8 of them fail on v2.2) and 16 that recalculate the workbook, all passing. **Not yet
tested:** a live run of 2.3, and the merged sheets in Excel itself (they were checked in LibreOffice).

## v2.3 live, and v2.4: eighteen fixes chosen one at a time

Version 2.3 was run live on claude.ai on December 14, once each on three companies never run before: a railroad, a
medical technology company that grows by acquisition, and a tobacco company with negative equity. All three passed
the checker with the 19 sheets and the Start here guide, in 18 to 21 minutes each.

| Company | Value / 12-month target | Cost of equity | Rating | Price | Weighted value |
|---|---|---|---|---|---|
| Union Pacific | 157.41 / 162.91 | 10.66% | DO NOT BUY | 286.60 | 158.11 |
| Stryker | 167.36 / 174.56 | 9.39% | DO NOT BUY | 300.61 | 168.68 |
| Philip Morris | 160.48 / 165.23 | 7.91% | BUY ONLY AT TODAY'S PREMIUM | 179.46 | 160.46 |

An outside review of the three workbooks, together with the project's own open items, gave a ranked list of 48.
Each was decided on its own: eighteen were applied in 2.4, and the rest were skipped or left as the method has them
(among them a change to how forecast capital spending is counted in the DCF, which stays as it is).

| Found on 2.3 | Fixed in 2.4 |
|---|---|
| Philip Morris shows treasury stock as a positive line it subtracts; the report sheets added it, so return on equity read 29 to 46% on negative book equity | the line keeps the company's own sign, buybacks add to it, and Returns, Earnings Quality and the P/B multiple subtract it |
| Stryker pays a dividend but its Cover showed none; the dividend per share was not tagged | every payer's Cover shows a dividend: the declared run rate, or else the last reported figure, and the checker says which |
| Stryker's, Deere's and Exxon's segment operating income was typed by hand in the run | the draft writes it from the 10-K segment note with its source, also when the income statement has no operating income line |
| Union Pacific's Risk Summary gave 82% beside words describing a 45% fall | the figure is price / value - 1 and the words give the fall to the value, from the same cells |
| EBITDA in the credit part used the model's depreciation, not what the 10-K reports | history years add back the D&A the cash flow statement reports |
| A debt maturity ladder could leave years out; register risks could cite a press release for a 10-K item | the checker warns on both |
| Runs on the same day took S&P 500 growth from different sources | one series (LSEG I/B/E/S long-term growth as Yardeni charts it); the cost of equity formula and its 15% cap are unchanged |
| 113 cells of the General Dynamics workbook had text cut off; brand colours on every sheet; names in capitals ("STRYKER CORP") | no cell cut off (a checker warning names any), the brand on the Cover only with fixed tab colours, the company named as readers know it, frozen titles, one number format rule, a reading line under each analysis title, chart and clean-up fixes |

**The valuation is untouched.**

| Check | Result |
|---|---|
| General Dynamics baseline | 382.57 / 400.79 / 7.43%, as on every release; parity holds |
| Coca-Cola, Costco and Adobe on frozen inputs | Value, target, cost of equity and rating rebuilt independently, as on 2.3 |
| A positive treasury line against the same company with a negative one | Balance sheet, value and equity total equal after recalculation |
| Stryker, Deere and Exxon drafts from SEC data saved on December 15 | Segment operating income drafted with its source; Stryker's dividend per share estimated from dividends paid, with a to-do to confirm it |

Tests: 67 on frozen inputs and 19 that recalculate the workbook, all passing; eighteen are new and fail on
2.3. **Not yet tested:** a live run of 2.4, and the new layout in Excel itself (it was checked in LibreOffice).

## v2.4 live, and v2.4.1

Version 2.4 was run live on December 15 on the two companies whose faults it fixed. Both passed the checker.

| Company | Value / 12-month target | Cost of equity | Rating | Price |
|---|---|---|---|---|
| Stryker | 190.99 / 197.15 | 9.12% | DO NOT BUY | 292.94 |
| Philip Morris | 182.19 / 188.00 | 7.47% | BUY ONLY AT TODAY'S PREMIUM | 181.98 |

The fixes held: Stryker's Cover shows its dividend, Philip Morris's return on equity reads n/a on negative equity,
segment operating income was drafted for both, and S&P 500 growth came from the one source. Most of the change in
value against 2.3 comes from each run's own calls (Stryker's run added back the amortization of acquired
intangibles). One new fault: neither draft had a depreciation line, so a credit ratio showed #VALUE! and each run
built a schedule to get past the checker. Version 2.4.1 makes that ratio read n/a, with a test that fails on 2.4.

## v2.5: the rating on the cost of equity used, seven years, the terminal year in the cash flow

After the two v2.4 runs, an outside review of their workbooks and Sravan's own points led to six proposals, all
approved, and one more choice: forecast seven years for every company.

- **Rating.** BUY when the 12-month appreciation plus the dividend yield reaches the cost of equity used, otherwise
  DO NOT BUY, as in the hand-built General Dynamics model. On 2.4 Philip Morris read BUY ONLY AT TODAY'S PREMIUM; on
  this rule it reads DO NOT BUY. A new test fails on 2.4.1.
- **Seven forecast years.** Coca-Cola's demo moved from 66.22 to 67.46 and the terminal value's share of the value
  from 80.5% to 77.3%. The General Dynamics example keeps its own six years.
- **Terminal year.** A column at the end of the Derived Cash Flow: net income, working capital and debt grow at the
  terminal rate and capital spending takes the reinvestment the return on new equity requires. Same value as the
  rows it replaces (General Dynamics 382.57 / 400.79 / 7.43%).
- **New checks, each from a fault in the v2.4 runs.** Philip Morris kept a capex schedule nothing read: an idle
  assumption is now listed. Stryker's rationale said the value sat above the price and quoted a cost of equity near
  9.6% while the Cover showed 9.12%: such a line now blocks the model. Philip Morris's maturity ladder added up to
  its own total but not to the 10-K's: the ladder is now compared with the maturities the 10-K tags. And no asset
  line may go below zero, in the base case or any scenario.

Item D of the review, repeatability, is a live test: one company run three times on the same day once 2.5 is on
claude.ai.

## v2.5 live: Stryker three times on one day, and v2.5.1

Stryker was run three times on 2.5 on December 15 (Opus 4.8, the prompt "Build a valuation model for Stryker."):
178.00, 178.91 and 184.22 a share, a 3.5% spread, cost of equity 9.31% to 9.38%, all three DO NOT BUY and all three
passed the checker. Each v2.5 check held. An outside review of the three workbooks then found four faults, fixed in
2.5.1, each with a test that fails on 2.5:

- **Empty Schedules sheet.** Two runs passed with no PP&E schedule, so forecast investing cash flow was zero and
  forecast EBITDA blank. Stryker's balance sheet shows gross property less accumulated depreciation, a layout the
  draft did not read; Delta's capital spending is split over flight and ground equipment. The draft now builds the
  schedule in both, and runs Stryker's intangibles off from the 10-K's expected amortization (699 in 2026), as the
  third run did by hand. The checker blocks a model without these schedules.
- **Dividend.** All three passed with $3.52 or $3.60 a year when Stryker had declared $0.92 a quarter a week
  earlier. The Cover dividend now comes from the newest declaration on a primary source, and the checker blocks a
  missing, secondary or out-of-date one.
- **Scenario markers.** Cutting a bear growth input from 6% to 3% moved the bear value while the saved scenarios
  still read "Current". The markers now compare every bull, base and bear input with the build.

## v2.5.1 live: Delta, Salesforce and Home Depot, and v2.5.2

Each was run once on 2.5.1 on December 15 (Opus 4.8, the prompt "Build a valuation model for X."): Delta 72.99 a
share against a price of 81.72, Salesforce 130.00 against 164.50, Home Depot 200.04 against 339.63, all three DO NOT
BUY and all three passed the checker, with the new schedule and dividend checks holding on each. An outside review
of the three workbooks then found four faults that had passed, fixed in 2.5.2, each with a test that fails on 2.5.1:

- **Expense signs.** Salesforce's forecast cost of revenues went negative, so gross margin read 122% and the
  balancing sales and marketing line grew larger than revenue; the value did not move, because the operating margin
  sets operating income. The checker now blocks a cost line that flips its reported sign or outgrows revenue, and a
  gross margin above 100%.
- **Revenue parts.** Delta's passenger, cargo and other revenue added up to 88.67 billion against total revenue of
  73.13 billion: the draft had given each part the whole company's year-to-date change. Each part is now a share of
  the total, and the checker blocks parts that stop adding up.
- **Depreciation counted twice.** Home Depot's schedule showed amortization of intangibles of 3,514, the
  depreciation figure, when the 10-K's was 607: the draft had read "Depreciation and amortization, excluding
  amortization of intangible assets" as the amortization line. Fixed, and the checker blocks amortization that
  carries the depreciation figure or exceeds the cash flow statement's own line.
- **Completed buyback.** Salesforce's 25 billion accelerated buyback, delivered before the valuation date (133
  million shares at 187.91), was re-priced at today's price, retiring 194 million shares in year 1 where the 10-Q
  shows 144 million. Year 1 now keeps the shares the 10-Q reports and prices only the rest of the year's buyback.
  This moves the 12-month target; the value per share divides by today's share count and does not move.

## v2.5.2 live: Delta, Salesforce and Home Depot, and v2.5.3

Each was run once on 2.5.2 on December 16 (Opus 4.8, the prompt "Build a valuation model for X."): Delta 85.12 a
share against a price of 80.37 (BUY), Salesforce 133.69 against 161.10 and Home Depot 178.73 against 330.34 (both
DO NOT BUY). All three passed the checker, and the four checks added in 2.5.2 held on each; Salesforce's completed
buyback kept the 144 million shares its 10-Q reports. Delta's rating moved from DO NOT BUY on 2.5.1 because the run
took the airline's margin above its five-year range, a judgment the checker warned about, not because of the fixes.
That run found no web tool and typed the S&P 500 growth and the analysts' cost of equity from memory, marked
provisional.

An outside review of the three workbooks then found three report faults, fixed in 2.5.3 with a test each. None
moves a value:

- **Debt due within 12 months.** Salesforce's ladder is dated October 2026 and starts in 2028, yet its first
  bucket was read as due within 12 months. The line now reads the ladder's own date and shows none due when the
  ladder starts later; a ladder that skips the coming years is flagged so the run lists them.
- **Credit EBITDA.** Home Depot reports depreciation and amortization "excluding amortization of intangible
  assets", so the 607 of amortization was left out of EBITDA: debt to EBITDA read 2.29x instead of 2.23x. The
  amortization line is now added when the depreciation line excludes it.
- **Cover dividend.** Delta's Cover used 0.20 a quarter, an estimate, and passed as the latest declaration; the
  company had declared 0.215. The checker now compares the Cover with what the latest 10-Q quarter declared and
  blocks a lower figure unless the run says why (a cut since, or dividend equivalents in the 10-Q's total).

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

Versions 1.19 and 1.20 fix the draft faults found in the v1.17 and v1.18 rounds: McDonald's (lease lines, share
counts, the liabilities and equity total, the third segment's name), Procter & Gamble (the current-assets subtotal,
preferred stock, treasury stock, a sign that changed between filings), Deere (segments, financing receivables) and
Exxon (segments by business, the diluted share line, the filer lookup). Each fix is tested against the company's
real SEC pages, saved in [tests/](tests/); the earlier version fails each test and the new one passes. Version 1.21 fixes the faults
found by the outside review (above). A full live rerun on these tickers, and on Home Depot, J&J, Deere and Delta,
is still to do.

Still open:

- JNJ: balance-sheet subtotals around the Kenvue separation, and the treasury stock sign.
- DAL: the loyalty program line and its two balance checks.
- The S&P 500 growth figure differed by source between runs (fixed in 2.4: one series).
- High-beta companies: the cost of equity sits well above what analysts use (NVDA about 20% against 10 to 11%).
- Companies with a finance arm (Deere, Caterpillar): whether the leverage ratio keeps the arm's borrowings is
  stated by each run; the peers' ratios still come from tagged figures.
- P&G: a DO NOT BUY rating with the price inside the value range. UPS: the Supply Chain segment's label.

In each case the checker flagged the problem and the run repaired it before delivering, at a cost of several
minutes.
