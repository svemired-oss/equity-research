# Checker report: DE model.xlsx (v1.17 run b)
Checked: 2026-12-09 03:22, skill version 1.17. PASSED with 6 warning(s).

## Headline numbers
| Item | Value |
|---|---|
| Formulas | 1850 |
| At today's market premium | cost of equity 9.28%, value per share 357.28 (main: 11.02%, 288.91) |
| 12-month value range | 294.75 to 364.61 (6.5% premium to today's premium); price 652.69 is above the range |
| Rating test | expected 12-month return against the cost of equity: -53.9% vs 11.02%; -43.1% vs 9.28% (from chat) |
| Analyst cost of equity range | 7.8%-8.6% |
| Value with the plain terminal formula | 343.58 a share |
| Reverse DCF | at 652.69: terminal growth 8.95% with Ke held at 11.02%, or Ke 6.09% with g held at 2.50% |
| Terminal bridge | 2031E FCFE 8,672.2, net borrowing 0.0; terminal-year FCFE 6,794.3 (constant leverage) |
| Terminal FCFE | net income x (1+g) x (1 - 10.5% reinvestment) = 6,794.3, at a 23.8% return on new equity |
| FCFE: reported 3-yr avg / first forecast year | 6,901.7 / 4,108.2 |
| Current price | 652.69 |
| Value per share | 288.91 |
| 12-month target | 294.75 |
| Cost of equity | 11.02% |
| Rating | DO NOT BUY |
| All bull / all bear value | 357.44 / 226.26 |
| Switch spreads | PPA net sales growth 13.7%, SAT net sales growth 3.9%, CF net sales gr... (cut) |

## Warnings
| Check | Rule | Detail |
|---|---|---|
| Sources never cited | 0.12 | S6, S7, S8 |
| Typed history has a source | 0.12 | Revenue Model / Operating income |
| Revenue is built from operating drivers | 0.11 | growth per line only: Deere does not disclose unit volumes (tractors or combines shipped) in its fil... (cut) |
| Cost of equity beside the analyst range | 0.2 | analysts 7.8%-8.6% (valueinvesting.io, alphaspread, as of 2026-12-08, S17, S16); main Ke 11.02% outs... (cut) |
| Forecast FCFE in line with reported history | 0.7 | 2026E derived FCFE 4,108.2 is 0.60x the 2023-2025 reported average 6,901.7 (flag outside 0.67-1.5x) |
| Value / price within 0.5-2x | | 0.44x |

## Passed (selected details)
- Segment lines add up to total revenue in the restated years: 2023, 2024, 2025.
- Company EPS growth 10.0% (5-year); S&P 500 growth 12.5% ("as of 2026-12: S&P 500 consensus long-term (5-year) EPS growth, ~12.5%", source tagged yardeni).
- Lines on draft defaults: 40. 6 switches.
- Balance sheet balances 11 years; History ties: 388 reported figures and 11 cross-sheet links.
- Cash never negative: lowest closing cash 10,006.9. Minimum cash 9.1% of revenue; forecast lowest 21.0%.
- No new debt while cash is spare: listed under Passed with "2026E debt +3,319.0 with cash 21..." (cut).
- Long-run capex: 2031E 2.5% of revenue; median 2.4%.
- Debt: 13,796.0 in 2025 -> 17,115.0 in 2031E (124%).
- Tax: 3-year average 21.6%; forecast 23.5%-24.8%; year-1 24.8%.
- Final-year operating margin: 2031E 16.7%; the last 3 years ran 13.7% to 21.3%.
- Later buybacks: 2031E 46% of net income vs 50% average.
- Guidance recorded: revenue, margin_or_eps.
- Today's implied premium: 4.62% as of 2026-12-01 (S14); main premium 6.50%. Damodaran's headline figure: 4.62%, trailing 12 month with adjusted payout.
- Lead beta: historical; 60 months of prices.
- Ke weights: forward 8.96% w 10%, comparable 12.07% w 30%, historical 10.84% w 60%; median 10.84%.
- Analyst figures: valueinvesting.io 7.85%, alphaspread 8.62%.
- Terminal growth 2.50%. Terminal value share of PV 61.4%.
- Terminal return on new equity 23.8% vs the anchor 23.9%; reinvestment rate 10.5%.
- Depreciation at most 2.7% of revenue.
- Implied P/E: price / 2026E EPS 36.6x, target / 2027E EPS 15.2x.
- Year-1 net income: 2025 5,027.0 -> 2026E 4,823.5 (-4.0%). Year-1 interest: 3,170.0 -> 3,251.8 (+2.6%).
- Bear / base / bull: 226.26 / 288.91 / 357.44. 14 scenario runs.

## Run log
- pull_data 03:00:01; draft_model 03:01:05; first compile 03:14:08 (13.0 min before it); research done 03:14:12.
- checker failed 03:14:48 and 03:15:05: No formula errors; Balance sheet balances, every year; History ties to reported figures.
- checker failed 03:18:34: No formula errors; History ties to reported figures.
- first check passed 03:21:07; scenarios done 03:22:17.
- Total: 22.3 min start to end (20.9 min Claude time). 3 checker failures, 0 compile failures.

## Notes from the chat
- Peers CNH, AGCO, CAT, PCAR, OSK.
- FY2026 actuals and FY2027 guidance from the Nov 25, 2026 release; year 1 reproduces reported FY2026.
- Draft had mis-parsed the segments; revenue rebuilt on the 10-K segment note (PPA / SAT / CF net sales + finance income + other).
- Finance arm's about $51B of financing receivables were untagged in the XBRL; added by hand so the balance sheet ties.
- PPA FY2027 +10%; PPA margin 11.3% -> 18% by FY2031.
- FY2027 pension settlement charge excluded as a one-off.
