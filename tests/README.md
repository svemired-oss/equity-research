# Tests

Everything here runs offline, on frozen inputs: the five data packs bundled with the skill, statement pages and
tagged facts saved from SEC EDGAR (`live_cases/pages/`), and simulated web sources. Python 3 with PyYAML and
openpyxl; the recalculation suite also needs LibreOffice.

```
python3 tests/run_tests.py                        75 offline cases, about three minutes
python3 tests/run_tests.py --recalc               24 cases that recalculate workbooks in LibreOffice, about 12 minutes
python3 tests/run_tests.py --list                 every case and what it shows
python3 tests/run_tests.py -k debt                only the cases whose name contains "debt"
python3 tests/run_tests.py [--recalc] --old PATH  the same cases on an older copy of the skill folder, side by side
```

A case states what it shows, prints its evidence, and with `--old` prints what the older version did. The offline
suite checks drafts and compiled models; it says "draft" where that is all it shows. Only the recalculation suite
reports a workbook as PASSED, and with no LibreOffice the checker labels the workbook UNVERIFIED.

| Group | Cases |
|---|---|
| Forecast dates and cash flow weights | Home Depot, Johnson & Johnson, Deere and Delta on their real fiscal calendars; valuation exactly at a year end and on a leap day; a 53-week year; a year that had ended on the valuation date |
| Debt | Total debt from five companies' real SEC facts; Adobe's ratio; Deere's real balance sheet page; a finance arm (Caterpillar, Deere) |
| Reported cash flow | Dividend and buyback tags, signs, a company that pays none, the bridge to the forecast's definition |
| Compiler and checker | Placeholder reasons, a reported figure changed in passing, a key written twice, a misspelt field, a same-day rerun with other inputs |
| Data pull | FRED failing after SEC answered; every market source failing |
| Stakes | Two small stakes that together pass the 2% test |
| Draft, on real SEC data | McDonald's share counts tagged in millions; Deere's financing receivables across three filings that tag them differently |
| Charts | Built for every shape of model (no switches, one, many revenue lines, four years of history); kept when the workbook cannot be recalculated; present and live after recalculation |
| Risk profile | The sheet order and tab colours; the five risk sheets for every shape of model, read by nothing outside them; the `risk:` block checked before it reaches the workbook; the register required exactly when the pull saved the risk text; the reader on five real 10-K filings (General Dynamics, Apple, Exxon, McDonald's, Deere); the uploaded-10-K path on a filing saved by a browser; the bundled example's own register; after recalculation, every risk figure against an independent calculation |
| Analysis sheets | Scenarios, Price Implied, Returns and Earnings Quality for thirteen shapes of model, read by nothing outside them; the `scenarios:` block checked before it reaches the workbook; the bundled example's own probabilities; after recalculation, the weighted value, the break-even probabilities, the multiples, the returns and the scan against an independent calculation, and the implied growth and cost of equity put back into the model to return the price |
| Version 2.3 | 19 sheets: each part on a shared sheet read by its own rows; the Start here guide links to every sheet and to the row where each lower part starts; the credit part without an operating income line; property depreciation drafted from the 10-K tags and read by Returns and the scan; after recalculation, return on equity n/a over negative or thin equity |
| Version 2.4 | A positive treasury line; the Cover dividend for every payer; EBITDA from the reported D&A; a complete maturity ladder; register citations; segment operating income drafted from Stryker's, Deere's and Exxon's SEC data (saved in `live_cases/pulls/`); one S&P 500 growth source; the brand on the Cover only; frozen panes; no text cut off; plain company names; number formats; reading notes; chart fixes; the scan count; clean-ups; after recalculation, the Cover's price sentence and the Risk Summary's valuation words at several prices |
| Recalculation | The General Dynamics baseline (382.57 / 400.79 / 7.43%), parity, three packs built with every scenario switch and rebuilt independently from dates and raw cash flows, a workbook rebuilt from its evidence bundle |

Other tools:

```
python3 tests/before_after.py PATH                General Dynamics, Coca-Cola, Costco, Adobe and Caterpillar built by two versions, line by line
python3 tests/published_timing.py examples        the four example workbooks: what the date fix alone changes
python3 tests/deere_debt_diagnostic.py "examples/DE model.xlsx"   the three Deere debt faults, one at a time
python3 tests/run_regression.py                   the General Dynamics baseline alone
```

`live_cases/` holds the real-page tests (McDonald's, Procter & Gamble, Deere, Exxon, Nike, UPS,
Salesforce); `run_tests.py` runs the ones that assert. Each began as a fault in a live run. The pages were saved
through a web connector that drops each row's XBRL tag, so those tests attach tags by label. All pages are public
SEC filings.
