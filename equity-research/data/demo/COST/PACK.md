# Demo pack: COSTCO WHOLESALE CORP /NEW (COST)

Data for a run without network access. `pull_data.py COST OUTDIR` copies this folder into OUTDIR (the default
`--source auto` uses it first). Pulled 2026-12-05; history years [2022, 2023, 2024, 2025, 2026].

| File | What it is | Source |
|---|---|---|
| `statements.json` | Statement pages (IS, BS, CF, equity) of the 10-Ks and the latest 10-Q | SEC EDGAR R pages |
| `facts.json` | Annual XBRL figures for each history year | SEC EDGAR company facts (https://data.sec.gov/api/xbrl/companyfacts/CIK0000909832.json) |
| `notes_*.md` | Every detail table of the latest two 10-Ks and the latest 10-Q | SEC EDGAR R pages |
| `releases/*.txt` | The latest earnings releases (8-K exhibit 99.1) | SEC EDGAR |
| `market.json` | FRED DGS10 (5.08% on 2026-12-03), FRED SP500 month-end closes, prices, 60-month betas, peer debt-to-equity and tax rates | FRED; price snapshot; SEC |
| `price_snapshot.json` | Month-end closes for COST and its peers, plus COST's close of 1095.26 on 2026-12-03 | Nasdaq, pulled 2026-12-04 |
| `cited_inputs.json` | S&P 500 forward P/E and EPS growth; consensus forward EPS and growth for the forward beta, each with the page it came from | FactSet Earnings Insight; consensus pages |
| `pull.json`, `pull_report.md` | Index of the above with every source URL; what is missing | — |

Peers: WMT, TGT, BJ, DG. The prices are a snapshot: a model built from this pack
is valued at 2026-12-03 prices, and its summary should say so.
