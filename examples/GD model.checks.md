# Checker report: GD model.xlsx

Model file: `references/examples/GD.model.yaml` (the skill's bundled example, valuation date 2026-12-05)  
Checked: 2026-12-16 17:27, skill version 2.5.3  
**PASSED with 7 warning(s)**

## Headline numbers

| Item | Value |
|---|---|
| Formulas | 5108 |
| Value with the plain terminal formula | 357.17 a share (final-year FCFE x (1+g) / (Ke - g)); the model's 382.57 uses net income x (1+g) x (1 - g / return on new equity) |
| Reverse DCF (what the price implies) | at 374.17: terminal growth 2.31% with Ke held at 7.43%, or Ke 7.53% with g held at 2.50%; the model uses 2.50% and 7.43% |
| Terminal bridge | 2031E FCFE 5,484.5, net borrowing -247.0; terminal-year FCFE 6,108.1 on the Derived Cash Flow's terminal year (constant leverage) |
| Terminal FCFE | net income x (1+g) x (1 - 14.3% reinvestment) = 6,108.1, at a 17.5% return on new equity; cash-flow bridge for reference 6,003.5 |
| Final-year reinvestment | capex / depreciation 1.66x in 2031E; terminal method: return on new equity; terminal-year FCFE 6,108.1 on the return on new equity (in use), 6,003.5 on the cash-flow bridge |
| FCFE: reported 3-yr avg / first forecast year | 2,737.7 / 3,648.6 |
| Current price | 374.17 |
| Value per share | 382.57 |
| 12-month target | 400.79 |
| Cost of equity | 7.43% |
| Rating | BUY |
| All bull / all bear value | 422.64 / 344.51 |
| Switch spreads (bull - bear) | Gulfstream deliveries 2.6% (core segment), Marine revenue 3.6% (core segment), Combat revenue 1.1% (core segment), Technologies revenue 1.0% (core segment), Aerospace margin 5.0% (core segment), Marine margin 3.3% (core segment), Combat margin 1.7% (core segment), Technologies margin 2.3% (core segment) |
| Risk profile (report only) | overall Moderate: Strategic Low, Operational Moderate, Legal and regulatory Moderate, Financial: credit Low, Financial: liquidity Low, Market Elevated, Valuation Low, Model Elevated |
| Stress tests | all bear 344.51 (-9.9%); severe 271.75 (-29.0%); cost of equity +1 point 314.72 (-17.7%) |
| Probability-weighted value | 381.07 a share (+1.8% against the price 374.17) at bull 20%, base 55%, bear 25% |
| Earnings quality scan (report only) | overall Clear, 10 of 10 measured |
| Sheets | 19 tabs; parts on a shared sheet: Price Implied (below Scenarios), Earnings Quality (below Returns and Quality), Market Risk (below Credit and Market) |

## Warnings (for review)

| Check | Rule | Detail |
|---|---|---|
| Company EPS growth is the 5-year consensus | 0.3 | 9.4% marked 1y: replay of Sravan's GD V4, which used next year's EPS growth; kept so the example matches it |
| S&P 500 EPS growth is a 5-year rate | 0.3 | S&P 500 EPS growth 16.4% is not marked `horizon: 5y`; a one-year figure (e.g. FactSet's next-year growth) treated as perpetual inflates the implied market return. Cite a 5-year consensus growth rate and set `horizon: 5y` |
| Valuation date is today | 0.12 | model is fixed at 2026-12-05 |
| Debt held unless the company guides lower | 0.15 | debt 8,013.0 in 2025 -> 5,147.0 in 2031E (64%): the method default holds debt flat after any stated target; the debt reason should cite the guidance |
| S&P 500 growth is the LTEG consensus | 0.3 | 16.4% from another series: replay of Sravan's GD V4, which used this growth figure; kept so the example matches it |
| Terminal value share of PV | 5 | 83.4% (flag above 75%) |
| Cash lines step from reported history | 0.7 | Capital expenditures: 2025 -1,161 -> 2026E -1,984 (+71%). Check the driver's reason |

## Passed

| Check | Rule | Detail |
|---|---|---|
| Every input has a reason and a source | 0.1 | all inputs carry both |
| Every borrowing line counts as debt | 0.15 | 2025: Short-term debt and current portion of long-term debt 1,006 + Long-term debt 7,007 = 8,013 |
| Per-share lines are not a share of sales | 0.1 | 1 per-share line(s), none forecast from revenue |
| Source ids resolve | 0.12 | 20 cited ids, all in the sources list |
| No numbers hidden in formulas | 0.1 | forecast formulas use only assumption rows and unit constants |
| Typed history has a source | 0.12 | every typed history line names its filing |
| Operating income built on the Revenue sheet | 0.17a | income statement balances to Rev:Operating earnings |
| Forward EPS growth is a long-run rate | 0.3 | company 9.4% |
| Revenue, margins and capex are Claude's calls | 0.7 | no draft default left on the Revenue sheet or capex |
| Lines on draft defaults | 0.7 | none |
| Required schedules are built | 0.34 | capital spending, depreciation and amortization run through the Schedules sheet |
| Cover dividend is the latest declaration | 0.34 | 1.59 x 4 = 6.36 a share, declared 2026-12-02 (S18) |
| Depreciation and amortization are counted once | 0.35 | amortization of intangibles has its own history, within the cash flow statement's line where it has one |
| Completed buybacks keep their reported shares | 0.35 | no buyback this year worth 5% of market value or more |
| Stops approved | 0.1 | stop 1 and stop 2 approved (review mode) |
| Risk register | 0.30 | 15 risks over 5 areas, each with a source, a likelihood and its reason, a driver or a typed impact, a mitigant and a warning sign |
| Debt maturity ladder is complete | 0.30 | ladder 8,074 over 2026 to 2030, no year skipped; 101% of the balance sheet's debt 8,013; basis principal |
| Register risks cite the filing they were read in | 0.30 | 13 risks name a 10-K item, each from a 10-K or 10-Q |
| Register risks are measured by the model | 0.30 | 9 of 15 risks name the driver they hit |
| Scenario probabilities | 0.31 | bull 20%, base 55%, bear 25%; reason: 20 / 55 / 25. The bull and bear ends of every switched driver sit the same distance from its base (rule 0.10), so the weights start at 25 / 50 / 25. Five points move from the bull case to the base: th |
| Every assumption moves the value | 0.1 | every forecast assumption feeds the value per share; display only by design: Products cost of sales, General and administrative, Diluted shares (cost lines split operating income built on the Revenue sheet; diluted shares serve earnings per share) |
| Forecast cells are formulas | design | no typed numbers in any forecast line |
| Switchboard set to base | 0.10 | 8 switch(es) at 2 (base) |
| No formula errors | design | 0 errors after recalculation |
| Balance sheet balances, every year | 5 | 11 years, history and forecast |
| History ties to reported figures | 5 | 100 reported figures and 66 cross-sheet links tie |
| Revenue build sums to income statement revenue | 3 | every year |
| Costs keep their reported signs | 0.35 | 3 cost line(s) keep the sign they have in every reported year; no cost line above revenue; gross margin at most 100% |
| Operating income ties to the Revenue sheet | 0.17a | income statement = Rev:Operating earnings, every forecast year |
| Cash rolls forward into the balance sheet | 5 | opening + net cash flow = closing = balance sheet cash, every forecast year |
| Cash never negative | 5 | lowest closing cash 3,888.9 |
| No asset below zero | 5 | every balance-sheet asset line stays at or above zero in every forecast year |
| Long-run capex within its history | 0.17b | 2031E capex 2.5% of revenue vs 1.9%-2.8% in the last 5 years |
| Revenue is built from operating drivers | 0.11 | 1 line(s) as volume x price: Aircraft manufacturing |
| Tax rate near the 3-year average | 0.21 | 3-year average effective rate 17.0%; forecast 17.5%-17.5% |
| Final-year capex at its 5-year median | 0.21 | 2031E capex 2.5% of revenue; median of the last 5 years 2.2% |
| Debt grows no faster than operating income | 0.21 | debt / operating income 1.50x in 2025; debt 8,013.0 -> 5,147.0 in 2031E |
| Cash stays above its minimum | 0.22 | minimum cash 3.2% of revenue (lowest of the last 5 years); forecast lowest 6.9% |
| No new debt while cash is spare | 0.22 | new borrowing only when cash is near its minimum (3.2% of revenue) |
| Final-year operating margin inside the 5-year range | 0.26 | 2031E 11.2%; the last 5 years ran 10.0% to 10.8% (0.4 points above the range, inside the 1-point allowance) |
| Equity lines tie to Changes in Equity | 5 | retained earnings, treasury stock, APIC |
| Share counts are sensible (diluted >= basic) | 5 | every year |
| Peer beta weights carry a reason | 0.2 | peer_weights: equal |
| Ke weights follow rule 0.2 | 0.2 | forward 8.62% w 33%, comparable 6.60% w 33%, historical 7.05% w 33%; median 7.05% |
| Rationale agrees with the Cover | 0.6 | 0 statement(s) of value against price and 0 cost of equity figure(s) agree with the Cover |
| Terminal growth in 2-3% and below Ke | 0.4 | g 2.50%, Ke 7.43% |
| Valuation produces a positive value | 4 | value 382.57, 12-month target 400.79 |
| Forecast years are dated after the last reported year | 0.12 | calendar fiscal year: 2025 ended December 31; forecast years end 2026-12-31, 2027-12-31, 2028-12-31, 2029-12-31, 2030-12-31, 2031-12-31 |
| Forecast horizon of at least 4.5 years | 0.16 | the last forecast year ends 2031-12-31, 5.07 years after the valuation date 2026-12-05 |
| DCF timing rebuilt from dates and raw FCFE | 0.16 | value today at 2026-12-05: PV of the forecast years 17,180.5 on the sheet, 17,180.5 rebuilt from the dates and raw FCFE (part of the year counted: 2026E 0.071); 12-month target at 2027-12-05: PV of the forecast years 15,617.1 on the sheet, 15,617.1 rebuilt from the dates and raw FCFE (part of the year counted: 2026E 0.000, 2027E 0.071) |
| Price Implied agrees with the checker's own solve | 0.31 | implied terminal growth and implied cost of equity match to 0.001 point; the sheet's value formula returns the DCF value |
| Terminal year financing is sustainable | 0.4 | constant leverage |
| Terminal year follows its rule | 0.15a | terminal-year FCFE 6,108.1 on the Derived Cash Flow; 2031E net income 6,952.3 x (1+g) x (1 - g / return on new equity) = 6,108.1 |
| Terminal return on new equity | 0.4 | 17.5%, reinvestment rate 14.3% |
| Final-year capex covers depreciation | 0.4 | capex / depreciation 1.66x in 2031E; terminal-year FCFE 6,108.1 on the return on new equity (in use), 6,003.5 on the cash-flow bridge. The steady-state test (above 1.3x with growth of 3% or less) applies to the cash-flow terminal only |
| Depreciation reaches operating income | 0.17a | depreciation at most 1.5% of revenue (checked above 5%) |
| FCFE positive every year | 5 | all positive |
| Forecast FCFE in line with reported history | 0.7 | 2026E derived FCFE 3,648.6 is 1.33x the 2023-2025 reported average 2,737.7 (flag outside 0.67-1.5x) |
| Value / price within 0.5-2x | 5 | 1.02x |
| Implied P/E within 5-40x | 5 | price / 2026E EPS 21.5x, target / 2027E EPS 20.9x |
| Forecast growth near the 5-year trend | 0.7 | every forecast year within 10 points of the 8.1% history CAGR |
| Operating margin steps smoothly | 0.7 | 2025 10.2% -> 2026E 10.5%; 2031E 11.2% |
| Effective tax rate within 10-30% | 5 | 17.5%-17.5% |
| Year-1 net income within 25% of the last actual | 5 | 2025 4,210.0 -> 2026E 4,754.2 (+12.9%) |
| Dividends covered by net income | 5 | every year |
| Every scenario balances, with no errors or negative cash | 5 | 20 scenario runs |
| No asset below zero in any scenario | 5 | 20 scenario runs: every asset line stays at or above zero |
| Bear <= base <= bull | 4 | value per share 344.51 / 382.57 / 422.64 |
| Each switch points the right way | 0.10 | bull raises and bear lowers value, every switch |
| Each switch earns its place | 0.10 | bull-bear spread: Gulfstream deliveries 2.6% (core segment), Marine revenue 3.6% (core segment), Combat revenue 1.1% (core segment), Technologies revenue 1.0% (core segment), Aerospace margin 5.0% (core segment), Marine margin 3.3% (core segment), Combat margin 1.7% (core segment), Technologies margin 2.3% (core segment) |
| The delivered workbook is the one that was checked | charts | rebuilt with the scenario values on the Charts sheet, the Scenarios sheet and the risk sheets: every other number unchanged, 0 errors |
| Risk sheets read the checked model | 0.30 | stress base 382.57 = the DCF value; 15 register risk(s) scored |
| Scenarios sheet reads the checked runs | 0.31 | bear 344.51, base 382.57, bull 422.64; weighted 381.07 |
| Charts are in the workbook | charts | 20 charts after recalculation; scenario values written as of build |
| No text is cut off | design | 19 sheets: every label, note and sentence shows in full or wraps |
