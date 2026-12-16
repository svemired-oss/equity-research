---
name: equity-research
description: Builds an editable Excel equity valuation model (FCFE DCF, three statements, cited assumptions) for a U.S. non-financial stock. Use when asked for a model, DCF, valuation or price target.
---

# Equity research model (GD V4 method), skill version 2.5.3

A ticker goes in; an Excel model comes out, in the house style of Sravan's GD V4 and FedEx models (company
logo and colours on the Cover), with these 19 sheets, in this order: Cover, DCF, Ke, Revenue Model, Income
Statement, Balance Sheet, Schedules, Changes in Equity, Derived Cash Flow, Reported Cash Flow, Beta Data, Charts,
Scenarios (Price Implied below it), Returns and Quality (Returns, then Earnings Quality below), Risk Summary, Risk
Register, Credit and Market (Credit and Liquidity, then Market Risk below), Stress Tests, Sources. The company's
colours are on the Cover only (v2.4); the other tabs carry three fixed colours (navy for the model, blue for Charts
and the analysis sheets, purple for the risk sheets), and red, amber and green mean a rating. The Cover ends with a
Start here guide: one line per sheet on the question it answers, each name a link to its sheet (v2.3). When you
report sheet names to the user, use these tab names, and count sheets by their tabs (19).

**You decide, code calculates, the checker blocks.** You never type into the workbook. You write your calls in a short
`decisions.yaml`, each with a reason and a source; code compiles them onto the draft into the full model file
(`model.yaml`), which keeps every call, reason and source as the audit trail. The scripts copy history from SEC filings,
build the workbook and check it. You never retype a history number.

## Before you start

- **SKILL** below means the folder that contains this file (for example `/mnt/skills/user/equity-research` or
  `.claude/skills/equity-research`). Write its full path in every command.
- **Run folder:** `runs/TICKER/` in your working directory, unless you were given another folder. Every file
  for the run goes there.
- **Python packages:** the scripts import two packages outside the standard library: `pyyaml` (imported as
  `yaml`) and `openpyxl`. If a script fails with `ModuleNotFoundError`, run `pip install -q pyyaml openpyxl` once,
  then run the script again.
- **Scope:** U.S.-listed, non-financial companies. Banks, insurers and REITs need a different model: say so and stop.
- **Mode:** run straight through to the final model. Do not stop to ask for approval. Review mode is on **only** if
  the request says "review mode". It adds two stops (see the end of this file).
- **Long steps:** every script finishes within about two minutes and saves its results to files. If a script
  prints `NOT DONE`, run the **same command** again; it carries on where it stopped. If a run was interrupted
  (new session, timeout), run `python SKILL/scripts/next_step.py runs/TICKER`. It reads the files and prints the
  next command.
- **Keep the user posted:** the user cannot see the scripts run. At the start of each step (1 to 6) and after each
  checker run, write one short line saying what you are doing and what came back, for example "Step 3 of 6:
  building revenue by segment (4 segments)" or "Checker: BLOCKED, 2 fixes needed in the balance sheet". Each script
  also appends its timing to `runs/TICKER/run_log.jsonl`.
- **Step markers:** each compile now logs which calls are still on draft defaults, and "revenue done (auto)" /
  "capex done (auto)" when those become yours (v1.4), so compile after each group of calls, not once at the end.
  Also log each step as you finish it with
  `python SKILL/scripts/runlog.py runs/TICKER "<marker>"`. Use these names, in order: `research done`,
  `revenue done`, `margins done`, `capex and balance sheet done`, `equity and Ke done`, `terminal done`,
  `first check passed`, `risk profile done`, `scenarios done`, `delivered`. Each takes a second. At delivery, run
  `python SKILL/scripts/runlog.py runs/TICKER --report` and put its table at the end of the checks file's summary
  so the slow calls can be found.
- **Read first:** Section 0 of `SKILL/references/gd-v4-method.md` (the method's decisions; they override everything
  else). Copy patterns from `SKILL/references/examples/GD.model.yaml`, a finished model. Every key the builder reads
  is listed in `SKILL/references/assumptions.yaml`.

## Step 1. Get the data

Use the first source that works, in this order.

**Live SEC data is the default (v1.13).** Run path B for every ticker, including KO, ADBE, COST, DAL and CAT. A demo
pack is old data: it is used only when you ask for it (`--source demo`, for an offline test) or when SEC cannot be
reached, in which case the script prints `DEMO PACK USED, NOT LIVE DATA` and you must say so in the summary.

**A. Demo pack (no network, tests only).** Packs ship for KO, ADBE, COST, DAL and CAT:

```
python SKILL/scripts/pull_data.py TICKER runs/TICKER/data --source demo
```

If it prints `demo pack ... DONE`, you are done with step 1. The pack's prices are a snapshot (see
`runs/TICKER/data/PACK.md`). The draft therefore sets `valuation_date` to the snapshot's price date, so the price
and the discounting match. Leave that date as it is, and say in your final summary that the model is valued at it. `cited_inputs.json` in the pack gives the S&P 500
forward P/E and the consensus EPS, each with the page it came from. The draft fills both into `cost_of_equity`
with their sources; replace them only with a newer page you can cite.

**B. Live from SEC (network).** For every ticker. SEC requires a User-Agent with a name and an email address.
The script sends the project's own contact (automatedcfproject@gmail.com) unless `--user-agent` or the
`SEC_USER_AGENT` environment variable gives another, so do not ask the user for one. First choose 4–6 peers that
earn money the way the company does, with one line of reason for each. Weight the set toward the segments that carry
the value, not the largest by revenue (for Amazon, AWS peers such as MSFT, GOOGL and ORCL, not only WMT and COST).
Then:

```
python SKILL/scripts/pull_data.py TICKER runs/TICKER/data --source live --peers P1,P2,P3,P4
```

Repeat the same command while it prints `NOT DONE`. It ends with `DONE`. Prices come from Nasdaq; when Nasdaq
refuses (it answers 403 to many cloud machines), the script uses Yahoo Finance instead. `pull_report.md` names
the source for each ticker, and the draft cites it.

**When a market source fails (v1.21).** Only SEC being unreachable sends you to path C. If FRED does not answer,
the script reads the 10-year yield from the U.S. Treasury's own daily yield curve feed (the series FRED republishes)
and its last lines say so: use that yield. If both fail it prints `YIELD MISSING`: cite the yield and its date from
treasury.gov or a market data page (one lookup) under `set:` as `cost_of_equity.risk_free_rate` and
`cost_of_equity.risk_free_source`. The filings are saved either way: do not pull again for it and never ask the
user for 10-Ks because of it. To change the filer (`--cik`) or the price snapshot (`--prices`), run the same
command with the new value: nothing fetched for the first filer or price is reused.

The script first checks, in a few seconds, which sites this machine can reach. If it prints `NETWORK ERROR`
(exit code 5), SEC EDGAR is blocked. Do not stop the run. Copy its `FIX` line to the user in one sentence (Settings >
Capabilities, Manage beside "Allowed websites", "Any website"; the next run then pulls in 30 seconds), then go to path C.

**C. The user uploads the 10-K.** If the live pull printed `NETWORK ERROR`, ask the user to upload the 10-K
as the `.htm` file from SEC EDGAR, not a PDF. For five years of history, ask for the latest 10-K plus the 10-Ks
from two and four years earlier. Ask for the current share price and its date too. Then:

```
python SKILL/scripts/ingest_10k.py runs/TICKER/data FILE1.htm FILE2.htm FILE3.htm --ticker TICKER --price 123.45 --price-date YYYY-MM-DD
```

A 10-K has no prices, Treasury yield or peer data. `pull_report.md` lists them as missing. Fill each one from a
page you can cite, or leave it out with the reason.

**C, without the user (v1.4).** If the user is not there to upload but your web tools can read SEC and price pages,
do it in two parallel batches, not one page at a time: (1) the three 10-K main `.htm` documents, saved to files as
served (keep the inline XBRL tags); (2) 61 month-end closes for the company, each peer and the S&P 500, the latest
10-year Treasury yield, and each peer's total debt, shares outstanding and tax rate. Write batch 2 to
`runs/TICKER/market_inputs.json` in the shape shown at the top of `scripts/ingest_10k.py`, every figure with the
page it came from, then add `--market runs/TICKER/market_inputs.json` to the ingest command. The script computes
the betas and peer debt-to-equity exactly as a live pull does. Never type a figure you did not read on a page.

**The pull also saves the 10-K's risk sections (v2.1).** `runs/TICKER/data/risk_10-K_FY<year>.md` holds Item 1A
(every risk factor, numbered, listed by caption on top and in full below), Item 7A (market risk) and Item 3 (legal
proceedings) of the latest 10-K; when an item only points elsewhere ("see Note M"), the part it points to is added.
Path C writes the same file from the uploaded 10-K. You read it in step 5, not now.

**Then read** `runs/TICKER/data/pull_report.md` (what came back, what is missing). Next, read for guidance, writing
each figure down with its source as you go:
1. the latest earnings release in `releases/`;
2. the latest earnings call transcript and investor presentation, if you can search the web;
3. the segment, revenue, debt and inventory tables in `notes_*.md`.

**Do the outside research in one batch, from a fixed list.** Right after the pull, run these lookups in a single
turn, in parallel, and write each result with its source to `runs/TICKER/research.md`:

1. the latest earnings call and guidance (revenue, margins, capex, segment outlook);
2. consensus EPS for next year and the 5-year EPS growth rate;
3. the S&P 500 forward P/E (FactSet Earnings Insight; if FactSet is not reachable, Yardeni or S&P Dow Jones
   Indices, dated);
4a. Damodaran's implied equity risk premium for the S&P 500 (his home page, dated), and the cost of equity (or WACC)
   that at least two named analysts use for this company (rule 0.2b);
4. the S&P 500 consensus long-term EPS growth rate (LSEG I/B/E/S "LTEG", as charted by Yardeni Research; rule
   0.21), dated: the one source for this figure, so same-day runs use the same number;
5. the market outlook for the company's main markets, and any structural threat to its revenue (for example AI
   replacing a software product);
6. the brand colours and a logo (Wikimedia first; skip the logo when the pull printed `LOGO: ... blocked`);
7. the company's long-term credit ratings from S&P, Moody's and Fitch, with outlook and date (v2.1, for the Credit
   and Liquidity sheet). Look first in the 10-K's liquidity section and in the risk file (many companies state
   them there), then on the company's investor-relations page for debt or credit ratings, then in a dated agency
   press release. If none of the three shows a rating, write where you looked and move on.

If one lookup fails, take its fallback and move on; don't hunt. Allow yourself at most two extra searches, only when
something in the filings looks unusual (a large one-off gain, an acquisition, a guidance change). Later steps read
`research.md` instead of searching again. When the batch is written, log it:
`python SKILL/scripts/runlog.py runs/TICKER "research done"`.

If you cannot reach the web, work from the filings alone and say so in the summary.

## Step 2. Draft the model file

```
python SKILL/scripts/draft_model.py runs/TICKER/data runs/TICKER/model.yaml
```

This writes the income statement, balance sheet and reported cash flow with five years of history, `sources`
and the Ke inputs from the data, and it drafts the mechanical parts so you only make the calls:

- **Revenue Model:** the reportable segments (or product lines) of the latest 10-K, each with a growth param, and
  operating income on the Revenue sheet (segment margins when every segment reports profit, else one total
  margin). One income-statement cost line already balances to it (rule 0.17a). The top drivers already carry a
  switch with a draft bull/bear. **Build on these lines; do not rebuild the revenue structure (v1.13, rule 0.24):**
  - Segments that differ from consolidated revenue by intersegment sales and corporate items carry one more line,
    `Corporate and eliminations`, so the lines add up to the total.
  - When the company changed its segments (KO after 2023, UPS in 2025), the lines start in the first year the
    latest 10-K restates and earlier years stay blank; `Total revenue` keeps every reported year. Never fill the
    blank years by reallocating old segments by hand.
  - Segment profit comes from the same note (v2.4): when the income statement has no operating income line (Deere,
    Exxon), the draft still writes each segment's profit with its source; you add the corporate items and the
    balancing cost line the to-do names.
  - Names a reader knows (v2.4): the draft names the company as it is known (`company.name`: Stryker, McDonald's)
    and shows filing captions tidied (no "[Abstract]", share counts or note numbers); keep both. When you name a
    line, a switch or a driver, spell an abbreviation out the first time it appears: `Production & Precision
    Agriculture (PPA) revenue`, not `PPA revenue`.
  - Your work on revenue is the driver build (volume x price for the large lines) and the growth and margin calls.
- **Stakes and investments** found in the newest filing are listed in `model.draft.md` with the figure, the quote
  and the page. Use those figures when one goes into `dcf.non_operating_assets`; whether to add it stays your call
  from the three tests.
- **Lead beta tests** (`lead`, `lead_tests`) are answered from the filings: revenue growth within 10% a year, profit
  every year and 60 months of prices make a stable, mature business; debt more than 50% above or below its level
  three years ago (the forecast's first two years count), a 25% one-year revenue move or a short price history mean
  the business or its debt has changed. Keep the answers; to answer differently give
  `cost_of_equity.lead_tests_reason`. You write `lead_reason`.
- **Year 1 from the latest 10-Q:** income lines are year to date plus last year's remaining months; balance-sheet
  lines move to the quarter-end balance. These are facts from the filing, cited to it.
- **PP&E schedule:** net PP&E rolls forward with capex (% of revenue) and depreciation (% of opening net PP&E), for
  every company (v2.5.1: also gross property less accumulated depreciation, and capex split over several lines).
  Separately reported amortization runs intangibles off from the 10-K's expected amortization (GD pattern).
- **Every minor line** has a draft default (3-year average ratio, days of revenue, or held flat), marked
  "(draft default" in its reason. Keep a default where the line is small or steady.
- **Ke weights** are `auto`: the workbook applies rule 0.2b itself (the lead beta you name gets 60%, the other 30%,
  the forward cross-check 10%; an estimate more than 2 points from the median keeps half its weight; the forward
  estimate is left out when its EPS growth is above 15%).

**Your calls go in `runs/TICKER/decisions.yaml`, not in the model file.** The draft also writes
`model.draft.yaml` (the full draft; never edit it) and a short `decisions.yaml` (about 100 lines) that lists every
call the checker needs from you, each pre-filled with the draft value and reason: revenue growth per line and year,
the margins, capex, the terminal return on equity and growth, the Ke inputs, the sector, the brand and the
rationale. Edit the numbers and reasons in place. Every call keeps its reason (the number first, then why) and its
source ids, exactly as before; the checker blocks any revenue, margin, capex or terminal call still marked "(draft
default". The minor lines on draft defaults are listed as comments at the end; add an entry under `params` to change
one. Structure changes (a segment split, separate AWS and retail capex lines, a debt schedule note by note) go under
`lines:` as whole lines in the model format, with `after:`/`replace:`; new sources go under `sources:`. The format is
in the header of `scripts/compile_model.py`.

**Figures from the filings stay as read (v1.21).** The draft also writes `filing_extract.json`: every figure it
read from the filings (each line's history, the last share count and dividend per share, the 10-Q evidence). It is
read-only, like `model.draft.yaml`. The compiler and the checker compare the model with it figure by figure, so:
- Never retype a line's history under `lines:` or `params:`, and never set `equity.last_share_count` or
  `equity.last_dividend_per_share` under `set:`. A replaced line keeps the draft's history by itself.
- When a figure the draft read is wrong (a mis-scaled share count, a subtotal that leaves a line out), correct it
  under `corrections:` with what is wrong and the source id of the page that shows the right figure:
  `- {line: "BS:Total current assets", year: 2025, value: 25392, reason: "...", source: S1}`, a whole row with
  `history: [...]`, or `- {field: equity.last_share_count, value: 713.4, reason: "...", source: S1}`. The checks
  report lists every correction and the workbook marks the cell.
- A line you add carries its own `history` and a `history_source` that names a source id.
- A key written twice in `decisions.yaml` (two `set:` blocks, `reason:` twice in one entry) and a field that does
  not exist (a misspelt path) stop the compile with the line numbers and the closest real field. Fix and compile.

**Layout (v1.8):** read `references/format.md` (one page) and the Line map at the end of `model.draft.md`. Do not
open `model.draft.yaml`, `compile_model.py` or `assumptions.yaml` to learn the layout, and do not re-read the method
doc mid-run. Write the revenue calls and compile before writing anything else.

**Work in four passes (v1.12)**, as the header of `decisions.yaml` lists them: (1) revenue, then compile without
`--check` (one second); (2) margins, capex and the other lines, `--check`; (3) cost of equity, terminal value and
cover, `--check`; (4) switches, `--full`. After every compile read three things it prints: `note:` (what it did for
you), `STILL TO FILL` (every input the checker asks for that is still empty: fill them **all** before the next
`--check`, so the checker is not used to find them one at a time), and `LIKELY:` (a switch that looks upside down).
Put every reason in double quotes. The compiler lists every decision error at once; fix them all, then compile.

Then compile and check in one command:

```
python SKILL/scripts/compile_model.py runs/TICKER --check
```

It writes `model.yaml` (the full model: the audit trail the checker reads, with every reason and source) and runs the
checker without scenarios. Never edit `model.yaml` by hand; change `decisions.yaml` and compile again. Write the
revenue calls first, then the rest, and compile after each (log the revenue step with
`python SKILL/scripts/runlog.py runs/TICKER "revenue done"`). Lists under `base`, `bull` and `bear` have one value per
forecast year; a shorter list holds its last value, and one number fills every year.

## Step 3. Revenue build

The draft already has the segment lines when the 10-K note sums to total revenue (v1.8: the reportable segments, the split with segment profit, come before a product or geography split); otherwise replace its single
`Total revenue` line with the lines the company reports in its segment or revenue note. Add each one under `lines:` in decisions.yaml with `before: Total revenue`, then one more entry that `replace:`s `Total revenue` with a line that sums them (keep its `role` and `reported`). The new lines must sum to `Total revenue`; keep `role: total_revenue` and its `reported` values on the
total. Choose the depth the business needs (rule 0.11) and say why in `revenue.depth`.

**Keep the reported segments.** When the draft already has the 10-K's segment lines, build on them: add drivers
under a segment, but do not merge, rename or remove a segment line. If the business truly needs a different split
(for example a segment the company has since reorganised), set `revenue.segment_change_reason` under `set:` with the
reason and its source; `compile_model.py` stops with a DECISION ERROR when a reported segment line goes without one.

- **Driver build is the standard (v1.11, from the professor's AAPL model).** Revenue is built from what the company
  sells and the operating drivers behind it, for every company:
  1. **Lines:** the products or businesses the company reports (Apple: iPhone, Mac, iPad, Wearables, Services). A
     split that is only regions ranks below a product split; the draft already prefers it.
  2. **Largest lines as volume x price:** for each line that is about 15% of revenue or more (at least the largest),
     add a volume line (units, subscribers, stores, deliveries, shipments, seats, available seat miles), a price
     line (revenue per unit) and make the revenue line their product. Volume history comes from the company's own
     operating metrics; where the company no longer reports it (Apple stopped reporting units in 2018), use a cited
     estimate (IDC, Counterpoint, the trade body) and derive price = revenue / volume. Give volume and price each a
     growth param with its history shown, so the reader sees which of the two drives a year.
  3. **Smaller lines** grow per line. 4. **Scenarios** sit on the drivers (units and price of the largest line,
     growth of the next), as her switchboard does.
  If no volume figure can be found for any large line, say where you looked in `revenue.driver_reason` under `set:`;
  the checker blocks a revenue build with neither a volume x price line nor that reason.

```yaml
- name: iPhone units (millions)
  history: [238, 226, 235, 232, 240]
  history_source: S21            # cited estimate; the company does not report units
  forecast: '{prev} * (1 + {param})'
  param: {label: Unit growth, history: '{iPhone units (millions)} / {iPhone units (millions)@prev} - 1',
          base: [0.02, 0.02, 0.01, 0.01, 0.01], reason: '+2%: ...', source: S21}
- name: iPhone revenue per unit ($)
  history_formula: '{iPhone} / {iPhone units (millions)}'      # or typed history
  forecast: '{prev} * (1 + {param})'
  param: {label: Price growth, base: [0.03, 0.02, 0.02, 0.02, 0.02], reason: '+3%: mix toward Pro models ...', source: S1}
```

```yaml
params:
  "Rev:iPhone": {forecast: "{iPhone units (millions)} * {iPhone revenue per unit ($)}"}   # history stays the draft's
```

  New lines go under `lines:` (with `before:` the total). To turn a line the draft already has into a product of
  two drivers, do **not** retype it: under `params` give only its new forecast, for example
  `"Rev:iPhone": {forecast: "{iPhone units (millions)} * {iPhone revenue per unit ($)}"}`. The line keeps its
  reported history (so it still ties to the 10-K) and the draft's growth row is dropped (v1.12).
- **Margins with a product split:** when the company reports gross margin by products and services but no segment
  profit for them (Apple), build operating income on the Revenue sheet as products gross margin + services gross
  margin less R&D and SG&A, each a ratio with its history.
- Every forecast year gets its own value, judged from four things together: the past trend, the market scenario
  (the outlook for the company's markets, including structural threats such as AI replacing the product), the room
  the business has to grow (its revenue generation scope: capacity, share, new products, pricing), and guidance.
  The reason says which of these set the number (no separate threat step: it lives here; no mechanical fade, 0.7).
- Each `param` gets a `reason` that starts with the number and then says why, and a `source` with ids from `sources`.
- **Keep reasons short:** one sentence (under about 120 characters) for minor lines. Write fuller reasons only
  for the calls that move value: revenue, margins, capex, cost of equity and the terminal inputs.

A growth line, from the approved Coca-Cola model (it had six forecast years; drafts now have seven, rule 0.16):

```yaml
- name: EMEA
  history: [9091, 9457, 10152, 10278, 10833]
  history_source: S2, S3
  forecast: '{prev} * (1 + {param})'
  param:
    label: Growth
    history: '{EMEA} / {EMEA@prev} - 1'
    base: [0.0661, 0.04, 0.05, 0.05, 0.05, 0.05]
    reason: '2026 +6.6%: nine months 8,876 (S1) and Q4 at Q4 2025 x Q3''s +5.8%. 2027 +4%: ~5% organic less a
      slight currency headwind (S5); then +5%, near 2024-25 and the 9M 2026 pace'
    source: S1, S2, S5
```

Write formulas with `{Line}` (same sheet), `{IS:Line}` (another sheet: Rev, IS, BS, Sch, Eq, CF), `{Line@prev}`
(last year), `{prev}` (this line last year) and `{param}` (this line's assumption).

**Operating income is built here too, not on the income statement (rule 0.17a).** The checker blocks a model
without it. Under the revenue lines, add a header and one operating income (or profit) line per segment the 10-K
reports profit for, each a margin on its segment's revenue; add corporate and eliminations as amounts; then an
`Operating income` total with the reported values. If the company reports no segment profit, add one
`Operating income` line at a total margin on total revenue. Margins then move with the mix (a low-margin segment
shrinking lifts the total), which company-wide cost ratios cannot do. From the approved Coca-Cola model:

```yaml
- name: Operating income by segment
  header: true
- name: EMEA operating income
  history: [3843, 4026, 4323, 4255, 4298]
  history_source: S2, S3
  forecast: '{EMEA} * {param}'
  param:
    label: Operating margin
    history: '{EMEA operating income} / {EMEA}'
    base: [0.39, 0.393, 0.396, 0.399, 0.402, 0.405]
    reason: '2026 39.0%: nine months 42.1% (S1) less the usual Q4 dip. Then +0.3 point a year from pricing and
      productivity'
    source: S1, S2
# ... one line per segment, then Corporate operating income as an amount ({param}) ...
- name: Operating income
  forecast: '{EMEA operating income} + {Latin America operating income} + ... + {Corporate operating income}'
  reported: [10308, 10909, 11311, 9992, 13762]
```

**Capital-heavy companies (depreciation above ~5% of revenue, e.g. Amazon, airlines, utilities; rule 0.17b, v1.6):**
the draft already adds `Depreciation above the margin rate` to `Operating income`: `{Sch:Depreciation}` less last
year's depreciation/revenue times revenue. The reported margins already carry last year's depreciation, so keep the
margins on operating income as the 10-K reports them and do not rebuild segments on EBITDA. A build-out (capex above
its history) then lowers operating income as the new assets depreciate, and a higher depreciation rate costs value.
Your calls are the margins, capex (split by segment only when one segment carries most of it) and the depreciation
rate. Change the line's rate only with a cited reason (for example a useful-life change). If the draft has no PP&E
schedule, build it first, then add the line the same way. The checker warns when depreciation above 5% of revenue
never reaches operating income.

On the income statement, one cost line balances to it, so both sheets show the same operating income:
`forecast: '{Net Operating Revenues} - {Rev:Operating income} - {Selling, general and administrative expenses} -
{Other operating charges}'`.

## Step 4. Everything else

Fill every line listed in `model.draft.md`. Rule 0.17 sets the schedule standard; the GD example shows each piece.

- **Income statement:** the company's own cost lines, each as a ratio of its driver, e.g.
  `forecast: '-{Products} * {param}'`, with `param.history` showing the past ratio. One cost line is the balancing
  line to `{Rev:Operating income}` from step 3 (rule 0.17a); give it a reason that says so. Exclude one-off charges
  and name them (rule 0.8). Set the tax rate from the recent effective rate and guidance. Set dilution from the
  latest 10-Q.
- **Balance sheet:** a method per line: days, % of a driver, a schedule, or held flat. Each gets a reason. Cash is
  the plug. Retained earnings, treasury stock and APIC come from Changes in Equity. Mark debt lines `debt: true`
  (the draft marks every borrowing line: short-term and long-term borrowings, notes and loans payable, commercial
  paper, securitization borrowings; the checker blocks a borrowing line left unmarked unless it carries
  `debt_reason`).
  Give PP&E and intangibles a `cf_split` (depreciation and capex; amortization).
- **Schedules:** PP&E rollforward (capex and depreciation history from the cash flow statement, `ties_to` those
  lines); amortization from the 10-K's expected-amortization table; debt note by note with coupons and maturities,
  total debt `ties_to` the balance-sheet debt lines. Interest income only on operating cash (rule 0.17f). Check
  year-1 interest expense against the latest 10-Q's year-to-date figure annualized; the checker blocks a change of
  more than 50% from the last actual unless the line's reason gives the figure.
- **Changes in Equity:** the draft fills these from the last three years (held flat, marked draft default); change the ones the company guides or that move value: dividend per share and growth; cash buybacks (from the cash flow statement); stock
  compensation; option proceeds; shares issued; the current share count from the latest 10-Q cover.
- **Ke:** S&P 500 forward P/E (FactSet Earnings Insight, dated) and the S&P 500's 5-year EPS growth rate from a
  page you can cite, marked `horizon: 5y` under `sp500` (one year's growth overstates the market return). Company forward EPS and growth from
  a page you can cite. The forward formula treats growth as permanent, so use a long-run (5-year) consensus EPS
  growth for the company, not one year's jump; if only a one-year figure exists and it is far above the long-run
  rate, keep the forward Ke and give it weight 0 with the reason. The checker warns above 15%. Only if no consensus EPS can be found, set `forward_beta.available: false` with a reason that
  says where you looked (rule 0.3). Betas come from the Beta Data sheet (rule 0.18). Weights follow rule 0.2b and
  the draft sets `weights: auto`, which applies it in the workbook: the lead beta you name gets 60%, the other beta
  30% and the forward estimate 10% as a cross-check; an estimate more than 2 points from the median of the three
  keeps half its weight (none is dropped for distance alone); a forward estimate built on EPS growth above 15%
  leaves the median and gets weight 0 (it treats a short burst as permanent growth). Do not type weights (rule
  0.27). The one exception: to drop an estimate you do not trust (a rebound year in the consensus, a peer set
  that does not fit), keep it computed and give it weight 0 in `weights` with the reason in `weights_reason`: it
  still counts toward the median. Marking a consensus you found as unavailable moves the median and is blocked. A
  DAL run did this and came out at Ke 12.5% instead of 14.1%, about $11 a share too high.
- **DCF:** the terminal FCFE is built from a cited return on new equity (rule 0.15a): set `dcf.terminal_return_on_equity` (the draft puts an anchor there, see rule 0.25 below; keep it within 3 points unless the company gives a named reason, and write your own reason either way). Stock compensation is a cost (rule 0.15b), and the draft adds a credit line that draws only when a scenario would run out of cash, so don't add a bond to keep the bear case positive. Terminal growth 2–3% with a reason (rule 0.4); up to 4% only for a business whose growth has durably run above the economy, with the reason (v1.11). The checks report also shows the value with the plain terminal formula (final-year FCFE grown at g); mention it in your summary; `terminal_policy: constant_leverage` (rule 0.15). The terminal value starts from the final year's net income and reinvests g / return on new equity, so a build-out year is not carried forever (rule 0.15a). The terminal year is the last column of the Derived Cash Flow (v2.5): net income and every balance grow at g, and capital expenditure is set so equity reinvestment is g / return on new equity; the DCF's terminal value reads that column's FCFE, so there is nothing to type for it; the checks report still shows the final year's capex / depreciation and the terminal-year FCFE both ways (return on new equity and the cash-flow bridge) for every model, so say in your summary when they are far apart. Only with `terminal_method: cash_flow` is the final year itself grown forever: then bring it near steady state (capex close to depreciation plus growth), and the checker warns when final-year capex is above 1.3× depreciation with terminal growth of 3% or less unless `dcf.terminal_capex_reason` gives the reason. Under both methods the checker warns when final-year capex is below depreciation.
- **Same starting point for the terminal value and the market inputs (v1.15, rule 0.25).** Two runs of one company
  must not differ because they started from different places.
  (1) **Return on new equity:** the draft sets `dcf.terminal_return_on_equity.value` to an anchor: halfway between
  the cost of equity and the company's 5-year median return on equity (the median held between the cost of equity
  and 40%). Start there. Keep it within 3 points unless this company gives a specific, named reason to expect more
  or less on new investment forever (a moat the filings describe, a business being run off, equity made tiny by
  buybacks). Then change `value` and write that reason. You always write your own `reason`, also when you keep the
  anchor. The checker recomputes the anchor with the final cost of equity and shows any gap above 3 points.
  (2) **Terminal growth:** the draft sets 2.5%, or 3.0% when revenue grew at least 6% a year over the history
  with no down year. Keep it unless the company gives a named reason; move in steps of 0.5 point. Above 3%
  still needs the durable-growth reason (v1.11).
  (3) **Analyst cost of equity:** look up valueinvesting.io, alphaspread and GuruFocus, in that order, on every
  run, and list every cost of equity they publish for the company (`kind: ke`). A WACC is listed as `kind: wacc`
  and does not set the range. Add another source only when fewer than two of the three publish a figure, and say so
  in `analyst_range.sources_reason`.
  (4) **S&P 500 growth (one fixed source, v2.4):** every run reads one series, the LSEG I/B/E/S long-term EPS
  growth (LTEG) for the S&P 500 as Yardeni Research charts it, latest dated figure; name it in `growth_quote` (or
  `growth_publisher`). If Yardeni's page cannot be reached, quote the same LTEG series from a page that names it,
  with its date. FactSet's calendar-year growth or a bank's forecast is a different series: do not swap one in
  (same-day runs then get different costs of equity); if LTEG cannot be found at all, say where you looked in
  `growth_basis_reason`. The cost of equity formula and the 15% cap are unchanged.
  (5) **Year-1 net income:** when the compile prints `LIKELY: year-1 net income`, the 10-Q already shows a move of
  more than 25%. Give the net income line its reason before the first full run:
  `params: {"IS:<net income line>": {reason: "..."}}`.
  (6) **Treasury yield and logo:** the pull's last lines say whether FRED answered (then use that yield, no second
  lookup) and whether the logo host is blocked (then leave the logo empty and do not try).
- **One rule per call that runs made differently (v1.16, rule 0.26).** Twelve live runs on v1.15 differed on calls
  that had no rule. Each now has a starting point computed from the filings and a check that shows a departure with
  its reason. None of them sets a value for you; the judgment stays yours, and it is written down.
  (1) **Today's premium:** Damodaran's home page lists five implied premiums for the first of the month. Use the
  first, "(Trailing 12 month, with adjusted payout)", and copy that line into `erp_today.quote`. No other of the
  five and no other site. If the page cannot be read, say so in `erp_today.basis_reason`.
  (2) **Guidance, looked for once:** before PASS 1 read the latest earnings release and the 10-Q outlook and fill
  `company.guidance` for revenue, margin_or_eps, tax_rate, capex and buybacks: `found: true` with `text`, `quote`
  and `source`, or `found: false`. Year 1 follows guidance where there is any. `tax_rate` also takes `rate: 0.xx`.
  (3) **Tax:** year 1 is the guided rate, else the year-to-date rate in the 10-Q; later years the 3-year average
  (rule 0.21). A different rate takes `dcf.tax_rate_reason`.
  (4) **Stakes:** the draft lists every stake in the newest filing worth 2% of the market value or more under
  `dcf.non_operating_assets`, shown and not added. Stakes below 2% each are listed too when together they reach 2%
  (v1.21: found the way they are judged, see rule 0.27 (4)); one stake disclosed twice, or a total beside its
  parts, counts once. Listing never adds a stake: the three tests and your call do. For each one answer `earnings_in_forecast` (true when the income
  statement line for equity income or investment gains is not zero in your forecast; the checker reads the model
  and blocks an answer that contradicts it unless `earnings_reason` explains), set `include` as the three tests say
  (not in the forecast, valued from the filing, at least 2% of value) or give `override_reason`, and write the
  reason. Delete an entry only when it repeats another, and say so in `dcf.stakes_reason`.
  (5) **Buybacks:** cash the company has already paid this year stays in year 1 (the draft sets year 1 from the
  10-Q; the checker blocks a year 1 below it). What is left of an authorisation is spread over the term the company
  gives, else at the 3-year pace. An accelerated repurchase is year-1 cash only for the part already paid. A year 1
  above twice the later pace takes `dcf.buyback_year1_reason`.
  (6) **Year 1 and the margin path:** year-1 operating income starts from what the 10-Q implies; more than 10%
  away takes `dcf.year1_operating_income_reason` naming the one-off item and its amount (say whether it is taken
  out or kept). A final-year operating margin more than 1 point outside the last five years' range takes
  `dcf.margin_path_reason` with a named cause (mix, a cost programme with a stated target, guidance).
  (7) **Year-1 net income:** write `income_statement.year1_net_income_reason` (one line with the figure) before the
  first full run. The check is unchanged; it no longer costs a rerun.
  (8) **Revenue drivers by industry:** the draft names the volume figure companies in the industry report (seat
  miles for airlines, production for oil and gas, stores for retailers, subscribers, packages). Build the largest
  line from it before settling for growth per line.
  (9) **What the draft now does itself, so do not redo it by hand:** share count from the 10-Q cover page (all
  classes); a line the company stopped reporting is held at zero; only debt takes the quarter-end balance in year 1
  (working capital keeps the year-end basis, and large quarter moves are listed for you); segments nested under a
  group (Nike) are listed singly; a large `Corporate and eliminations` line is flagged to be renamed for the
  business it holds. `Interest on debt added after <year>` is correct as it stands: the interest on existing debt
  is inside another income statement line, so do not rebuild interest on total debt.
  (10) **Reading the rating:** the checks report has a `Rating test` line with the expected return and the cost of
  equity at each end of the range. Quote it in your summary when the price sits inside the value range and the
  rating is DO NOT BUY: the rating asks whether the stock earns its cost of equity, and the range does not.
- **What the second live round changed (v1.17, rule 0.27).**
  (1) **Sources do not depend on a web tool.** The pull reads today's premium from Damodaran's home page itself and
  the draft carries it with its quote (`PREMIUM:` line at the end of the pull); keep it. Every other source rule
  names a publisher and an order, not a tool: use whichever web tool you have (search, fetch, a browser or a
  connector), go to the named publisher first, and if its page cannot be read with any tool you have, say so in the
  matching reason field (`basis_reason`, `sources_reason`, `growth_basis_reason`) and take the next publisher in the
  order. Never swap in last month's figure or another site without saying so.
  (2) **Cost of equity weights follow from the inputs, so the inputs come from one place.** Two Delta runs with
  the same lead had weights of 71/18 and 43/43 because they used different EPS growth figures, which moved the
  forward estimate and with it the median. Use the growth source order in (3) and do not type weights.
  (3) **Peers and company growth:** peers are the largest U.S.-listed companies in the same line of business, U.S.
  filers first, four to six; say how you chose in `peers_basis`. Company 5-year EPS growth comes from Yahoo Finance
  (Analysis, next 5 years), then Zacks, then Finviz; name the publisher in the forward beta's reason.
  (4) **Stakes are judged together:** when all listed stakes add up to 2% of value, each one is material. Then the
  three tests give the same answer in every run; a different call still takes `override_reason`.
  (5) **Later buybacks** start from the share of net income the company paid out over the last three years; more
  than 20 points away takes `dcf.buyback_path_reason` (a stated capital-return policy).
  (6) **Guided tax rate:** the GAAP effective rate. Write `basis: gaap` or `non_gaap` beside `rate`; with only an
  adjusted rate guided, year 1 follows the 10-Q's year-to-date rate.
  (7) **A departure with its reason is shown as a warning** (margin range, year-1 operating income, buybacks). That
  is expected: the reason is what the reader reviews. Do not chase these warnings away.
  (8) **Renaming a draft line:** `lines: [{rename: "Corporate and eliminations", to: "Supply Chain Solutions"}]`
  keeps history and every reference and needs no reason. Do not remove and re-add a line to rename it.
  Restructuring revenue (dropping reported lines) needs `revenue.segment_change_reason` before the compile.
  (9) **Interest that moves more than 50% in year 1:** give that line `year1_reason` under params, starting with
  the year-1 figure. The reason of the rate assumption is read only when it names that figure.
  (10) **Draft changes:** a segment note that gives each business by region (Exxon) is drafted by business; a
  cover page stated in thousands or millions of shares is scaled; a ticker whose listed filer has no 10-K is
  searched by name on EDGAR.
- **Revenue shown as a sum on the income statement (v1.18).** When the company lists its revenue lines on the
  income statement with a total under them (McDonald's: company-operated sales, franchised revenues, other), the
  draft keeps the total as one line fed by the Revenue sheet, leaves the component rows off the income statement
  and names them, with their figures, in the to-do list. Build the Revenue sheet on the reportable segments as
  usual. Never edit a script in the skill folder to get past an error: report the error in your summary instead.
- **What the outside review changed (v1.21).** None of these sets a value for you, and the method is unchanged:
  FCFE from net income and the changes in the balance sheet, discounted at the cost of equity.
  (1) **Forecast dates:** each forecast year ends on the company's own fiscal year end, one year after the last
  reported one (`company.forecast_period_ends`, computed by the draft from the filings' period ends; a 52/53-week
  year follows the company's own pattern). The DCF counts only the part of a year still ahead of the valuation
  date, never more than one year for one period, in both the value today and the 12-month target. Do not set the
  dates; a January year end or a 53-week year is handled by the draft. The checker rebuilds the discounted sum from
  the dates and the FCFE row. The 12-month target still divides by the first forecast year's share count; when
  that year has already ended on the valuation date the checker says so (check the count against the newest
  filing).
  (2) **Debt is reconciled once, for every use.** The draft marks every borrowing line on the balance sheet as
  debt and builds the leverage ratio from those lines (`cost_of_equity.company_capital_structure` carries
  `debt_musd`, `debt_as_of`, `debt_lines` and a `debt_note` that ties them to the filing), so current maturities
  count once and a securitization or long-term borrowing line cannot fall out of the ratio, the interest base or
  the borrowing forecast. For a company with a finance arm (financing receivables at 10% of assets or more:
  Deere, Caterpillar) the draft uses all borrowings and asks you to state the basis in
  `company_capital_structure.debt_basis_reason` with a source id: either keep all of it, or exclude the arm's
  lines with the reason and the figures. The checker warns until the basis is stated and blocks a ratio that does
  not tie to the balance sheet with no reason. Interest is charged on every debt line: when your interest forecast
  uses only some of them, the checker shows which. A finance arm borrows to lend: forecast its borrowings and the
  lending they fund on one basis (both held, or borrowings as a share of the lending). The draft starts both held
  flat (v1.22, rule 0.28): every debt line, and the lending to customers and equipment leased to them. That is a
  starting point, not a call: when the arm's book should grow, grow the lending and its borrowings the same way
  and give the reason on both. The checker shows the two changes side by side and, when they part by more than a
  tenth of the larger of the two, asks for `dcf.finance_arm_funding_reason` (new borrowing with no lending behind
  it lands in owners' cash flow; Deere's published model gained 9.5% that way). When pretax income comes from segment profit, the arm's profit is already
  after its own interest: do not take it off twice.
  (3) **Reported cash flow, like for like.** The `FCFE as reported` line now takes out dividends and buybacks
  wherever the company tags them (J&J's dividends were missed), the draft report says `confirmed` when the facts
  show the company paid none, and two bridge lines (less stock compensation, less cash from stock plans) lead to
  `FCFE on the forecast's definition`, which is what the forecast's FCFE is compared with. Keep those lines.
  (4) **Dividend per share is one figure.** A per-share line on the income statement is never a share of sales:
  the draft links dividends per share to Changes in Equity, and holds any other per-share line at its last amount
  for you to set. The checker blocks a per-share line driven by revenue.
  (5) **Reasons and sources say something.** `TBD`, `n/a`, an empty value or a YAML null is not a reason, and a
  source names a source id (S1, S2...). The compiler lists these as open and the checker blocks them.
  (6) **Cost of equity beside the analyst range:** the checks line now says where the figure sits against the
  range itself ("30 basis points below the range, within the 50 basis point allowance"). The alert is unchanged.
- **Steady inputs (v1.5):** two runs of one ticker must land close, so two inputs have one definition each.
  (1) Company EPS growth in the forward Ke is the consensus long-term (5-year, per year) EPS growth rate, marked
  `horizon: 5y` under `forward_beta`, never next year's or a 3-year figure; if only another horizon exists, set
  `horizon` to it and say where you looked in `horizon_reason` (the checker blocks a growth rate with neither).
  (2) The terminal return on new equity starts at the draft's anchor (rule 0.25 (1) above: halfway between the
  cost of equity and the 5-year median return on equity). The 5-year average ROE (`default_value`) is shown for
  reference and is the starting point only when the draft could compute no median (`roe_median` missing). Either
  way a value more than 3 points from the starting point is shown for review with its reason.
- **Non-operating assets (v1.5, replaces rule 0.19):** decide on each run whether a stake or other non-operating
  asset belongs in the value (for example Amazon's stake in Anthropic). List each under `set:` as
  `dcf.non_operating_assets: [{name, value_musd, include: true/false, reason, source}]` with a cited value (the
  latest filing's carrying or fair value: see Steady inputs v1.7). Included items are added at today's value on their own DCF
  line; the checks report shows the value with and without them. Leaving one out is also a call: list it with
  `include: false` and the reason.
- **Funding (v1.5):** the base case must never draw the credit line (it carries no interest, so the draw is free
  money); the checker blocks it. When cash would run out, model the funding: new debt with its rate, lower
  buybacks, or a different capex path, each with a reason.
- **Steady inputs (v1.7, rule 0.21):** five more inputs have one definition each; the checker shows a departure
  unless you give a cited reason in the key named. (1) **Tax rate:** the 3-year average effective rate, within 2
  points, unless the company guides a rate (`dcf.tax_rate_reason`). (2) **Capex path:** year 1 from guidance; then
  glide to the 5-year median of capex/revenue by the final year, within 10% of it (the draft does this;
  `dcf.capex_path_reason`). (3) **Funding:** debt grows no faster than operating income (debt / operating income at
  most 1.25x today's ratio). Fund a build-out from operating cash and cash on hand first; add borrowing only for
  issuance the company has announced, cited (`dcf.debt_increase_reason`). (4) **Non-operating assets:** value each at
  the carrying or fair value in the company's latest 10-Q or 10-K and mark it `basis: filing`. A higher figure needs
  `basis: disclosed_stake` with `ownership_pct` and `ownership_source` (a share the company or the investee has
  disclosed, times a priced round); anything else needs `basis_reason`. Whether to add the asset at all stays your
  call. (5) **S&P 500 growth:** the analysts' consensus long-term EPS growth for the S&P 500 (LSEG I/B/E/S "LTEG",
  charted by Yardeni Research), dated, marked `growth_basis: lteg` and `horizon: 5y` under `sp500`. It is the one
  source for every run (v2.4); if it cannot be reached anywhere, say where you looked in `growth_basis_reason`.
- **Funding order (v1.8, rule 0.22):** a build-out is funded in one order: operating cash, then cash down to its
  minimum (the lowest cash/revenue of the last 5 years), then debt at a cited rate. The checker shows cash below
  80% of that minimum, and new debt taken while cash is above 1.5x it; a different plan needs `dcf.funding_reason`.
  `dcf.debt_increase_reason` counts only when it cites a source id.
- **Three tests for a non-operating asset (v1.8):** the add / not-add call is yours on each run, made the same way
  every time. For each asset set `earnings_in_forecast: true/false` (are its earnings, dividends or fair-value gains
  already in the forecast FCFE? If you add the asset, take its gains out of forecast other income). The checker then
  applies three tests: outside the forecast, a filing value (`basis`), and material (2% of value or more). Three yes
  means add; any no means show it, not added. To go against the tests, give `override_reason`; it shows as a warning.
- **Cost of equity (v1.9-v1.10, rules 0.2b and 0.2c; replaces the 2-point drop in rule 0.2):** show the cost of equity
  beside where most analysts put it for this company. (1) **Premium, shown both ways (v1.10, rule 0.2c):** the main value keeps the
  historical 6.5% premium (`erp`), as the professor's AAPL model and GD V4 do. Also cite today's implied premium:
  `erp_today: {value, asof, source}` (Damodaran's implied ERP for the S&P 500, stated on his home page for the
  first of each month). The Ke sheet then shows the cost of equity and the value per share at today's premium
  beside the main ones; report both in your summary. (2) **Lead beta:** say which beta fits the company. `lead:
  historical` (its own past beta) for a stable, mature business such as Apple or Coca-Cola; `lead: comparable` (the
  sector beta) when the business or its debt has changed or the history is short. Set `lead_tests: {stable_mature,
  business_or_debt_changed}` and `lead_reason`. With `weights: auto` the lead gets 60%, the other 30%, and the
  forward estimate 10% as a cross-check (it is backed out of today's price). No estimate is dropped for distance
  alone: more than 2 points from the median it keeps half its weight. (3) **Peer betas:** a relevered peer beta more
  than 0.3 from the peer median gets half weight automatically; to keep or drop a peer, give it `weight` and
  `weight_reason`. (4) **Analysts:** cite `analyst_range: {low, high, who, asof, source}`, the cost of equity at
  least two named, dated sources use for this company (if only a WACC is given, say so; Ke sits above it). The
  checker shows it when neither the main Ke nor the one at today's premium is in the range, unless
  `analyst_range.outside_reason` says why. (5) S&P 500 growth above 15%
  is capped at 15% in the implied market return; with `growth_basis: lteg` also set `growth_quote` (the line that
  states the figure) and `growth_asof`.
- **Cover:** a payer's dividend is the newest declaration (v2.5.1), from the company's news page, its newswire
  release or an 8-K, never a 10-Q figure or a data page: `cover.dividend_declaration: {per_payment,
  payments_per_year, declared: YYYY-MM-DD, source}` (the Cover shows per_payment × payments_per_year). The checker
  blocks a payer without it, a secondary source, one older than a payment interval plus six weeks, or (v2.5.3) a
  payment below what the latest 10-Q quarter declared, unless `note` says why (a cut, dividend equivalents). Then a
  rationale without numbers that go stale. The Cover's first rationale line, where the price sits against
  the value range, is written for you from the cells above it; your rationale follows it.
- **Brand (the look):** fill `brand` with the company's primary and secondary colours as hex codes (its brand or
  press page, or a cited page that lists them) and `source`. For the logo, save a PNG or JPG as
  `runs/TICKER/brand/logo.png` and set `logo: brand/logo.png`: use a logo the user uploaded, or download one if this
  machine can reach the company's site or `upload.wikimedia.org`. Try the download once; if it fails or
  is blocked, leave `logo` empty and move on (no second source, no retry: v1.12 runs lost minutes here). The Cover
  shows the name in the brand colour, and say so in the summary. Never draw or invent a logo. The builder darkens a
  colour that white text cannot be read on, trims the logo's margins and sizes it.

Then run the checker:

```
python SKILL/scripts/compile_model.py runs/TICKER --check
```

Read the last line:
- `PASSED` → go to step 5.
- `BLOCKED` → fix **every** FAIL **in decisions.yaml**, then run it again (one rerun for all of them, not one each). Never edit the scripts or the workbook to get a pass.
- `UNVERIFIED` → LibreOffice is not installed, so the workbook could not be recalculated. The checker ran its
  Python tie-out checks instead (history against the 10-K, balance sheet, revenue build), and the Cover now says
  UNVERIFIED. Fix any FAIL; then go to step 5. Scenario checks need LibreOffice and are skipped.

For each WARN, either change the assumption or explain it in that line's reason.

## Step 5. Scenarios and the final check

Choose the switched drivers (rule 0.10):
- A company reported in a few segments: one revenue switch and one margin switch per segment
  (`switch_basis: core_segment`).
- Otherwise: the drivers of the largest revenue lines (`largest_line`), plus any driver whose bull–bear spread moves
  value per share by 5% or more (`value_spread`).

Bull is the case that **raises** value: for a cost ratio, capex, tax rate or working-capital days the bull value is the lower number (the compiler prints `LIKELY:` when a switch looks upside down). `switch: null` removes a draft switch.

Give each switched driver `switch`, `bull` and `bear` lists in its `params` entry (the draft already has them on the top drivers; replace the draft spread), and a reason for the spread. Then:

```
python SKILL/scripts/compile_model.py runs/TICKER --full
```

It recalculates the workbook once per scenario and saves each result as it goes. On `NOT DONE`, run the same
command again. The run is finished when the last line says `PASSED` (or `UNVERIFIED` without LibreOffice).
**Write the risk profile and the scenario probabilities (the next two sections) before this command**, so one full
check covers all three.

### The risk profile (v2.1, rule 0.30)

Five risk parts follow the analysis sheets: Risk Summary, Risk Register, Credit and Liquidity, Market Risk and
Stress Tests (since v2.3 on four sheets: Market Risk sits below Credit and Liquidity on the Credit and Market sheet).
**They report; they decide nothing.** No cell of the model reads them, so the value per share, the cost of
equity and the rating are unchanged by anything you write here (beta already prices market risk inside the cost of
equity; a second charge would count it twice). Never move an assumption, a switch or a bull-bear spread to improve a
risk rating.

Code measures; you read. Code computes leverage, interest cover and liquidity from the model, volatility,
drawdown and value at risk from the Beta Data prices, the stress tests from the Cover switches and the DCF grids,
and every rating from thresholds fixed in `scripts/risk.py`, so two runs that record the same facts rate alike. What
only reading can supply goes in a `risk:` block in `decisions.yaml`, written once the switches are chosen (the
register names them):

```yaml
risk:
  register:                        # 8 to 20 risks, over at least 4 of the 5 areas
    - area: operational            # strategic | operational | financial | market | legal
      risk: "Submarine supply chain delays"                  # a short name, in your words
      detail: "Late supplier parts push out deliveries and compress Marine margins."
      source: S1                   # the 10-K, or another page you read
      where: "Item 1A, risk 7"     # the risk's number in the risk file, or the item or note
      likelihood: 4                # 1 remote, 2 unlikely, 3 possible, 4 likely, 5 almost certain or already happening
      likelihood_reason: "4: the company already reports schedule delays on the program (S1)"
      driver: "Marine margin"      # what this risk would move in the model (see below)
      mitigant: "Navy funding for the supplier base; cost-type contracts on the lead ships"
      warning_sign: "A further schedule slip or a forward-loss charge in a quarterly report"
    - {area: legal, risk: "...", detail: "...", source: S1, where: "Item 3", likelihood: 2, likelihood_reason: "2: ...",
       driver: none, impact: 3, impact_reason: "3: ...", mitigant: "...", warning_sign: "..."}
  credit_ratings:
    - {agency: "S&P", rating: "A", outlook: Stable, as_of: "2026-10", source: S19}
  debt_maturities: {source: S1, as_of: "2025-12-31", basis: principal, total: 8000,
                    years: {2026: 1000, 2027: 1250, 2028: 1000, 2029: 0, 2030: 750, thereafter: 4000}}
  undrawn_credit: {amount: 4000, source: S1, note: "$4.0 billion of committed bank facilities, none drawn"}
  market_exposures:
    - {exposure: "Interest rates", what: "A one-point rise in rates would ... (the filing's own sensitivity)",
       source: S1, where: "Item 7A"}
```

A finished block closes `SKILL/references/examples/GD.model.yaml` (15 risks from the FY2025 10-K, the maturity
ladder, the undrawn facility, and S&P's rating read on S&P's own page). Copy its pattern, never its content: another
company's risks, likelihoods and reasons are its own.

- **Read the risk file first:** `runs/TICKER/data/risk_10-K_FY<year>.md`. Its top lists every Item 1A risk by
  caption, then Item 7A and Item 3. Open a risk in the full text below only when its caption is not enough. Add the
  10-K to `sources` if it is not there yet and cite it. A risk whose `where` names a 10-K item cites the 10-K or
  10-Q it was read in among its sources; an earnings release, a rating page or a regulator's schedule alone draws
  a warning (v2.4).
- **Which risks:** the ones that matter most to this company's value, as a risk assessor would pick them, not the
  filing's boilerplate. Prefer a risk that hits a switched driver, a large balance-sheet item (debt, a pension, a
  finance arm's receivables), a concentration (one customer, supplier, product or country) or an open legal or
  regulatory matter. Merge captions that describe one risk; keep one risk per entry. A risk the 10-K does not
  mention needs its own cited page.
- **`driver` is how the impact is measured, in dollars a share, by the model:**
  - a switch label, exactly as on the Cover switchboard: the value lost when that driver alone goes to its bear case;
  - a list of two or more switch labels: those losses added, capped at the all-bear loss;
  - `all_bear`: every switched driver at bear together (a broad downturn);
  - `cost_of_equity`: the cost of equity one point higher; `terminal_growth`: long-run growth half a point lower;
  - `none`: no driver of the model fits (a lawsuit, a cyber attack, a tax ruling). Only then type `impact` (share of
    value lost: 1 under 2%, 2 up to 5%, 3 up to 10%, 4 up to 20%, 5 more) with an `impact_reason` that starts
    with the number and gives the arithmetic or the precedent.
  Tie a risk to a driver wherever one fits; the checker warns when more than half the risks name none. The compiler
  lists this model's switch labels when a `driver` matches none of them.
- **`likelihood` is your call**, the one judgment in the profile: `likelihood_reason` starts with the number and
  names the evidence (it is already happening, guidance, the company's own history, the industry's).
- **`credit_ratings`:** the agencies' long-term ratings from lookup 7 of the research batch, each with the page it
  was read on. Never type a rating from memory. If none could be found, write
  `credit_ratings_note: "where you looked"` instead. The sheet also shows a rating implied by the model's interest
  cover (Damodaran's table) beside them, as a cross-check.
- **`debt_maturities`:** the scheduled maturities table of the 10-K's debt note (in `notes_*.md`), in the model's
  units, every year and bucket the note lists ("2031-2035" is a bucket), with `thereafter` for the rest. Give
  `total`, the note's own total of the table, and `basis: principal` (most notes) or `basis: carrying`. The checker
  warns when a year is skipped, when the buckets do not add up to `total`, when `basis` is missing, and (v2.5)
  against figures you did not type: the 10-K's tagged maturities from the pull (each of the next five years and
  the total, within 1%), or, where the 10-K tags none, the balance sheet's debt (within a tenth). Start at the year
  of `as_of` (0 where nothing is due; v2.5.3). A company with no debt writes `debt_maturities_note` instead.
- **`undrawn_credit`:** committed, unused credit lines from the liquidity section: the facility's size less what is
  drawn on that facility itself. Never subtract another borrowing (commercial paper the facility backs, a term
  loan) from it: that borrowing is already in the debt. Leave it out when none is stated.
- **`market_exposures`:** one entry per exposure Item 7A quantifies (interest rates, currencies, commodities,
  equity prices), with the sensitivity as the filing states it; or `market_exposures_note` when it states none.
- **A finance arm (Deere, Caterpillar):** the Credit sheet counts all borrowings, the finance arm's included, and
  says so on the sheet; the agency ratings are the cross-check. Do not net anything out yourself.
- **EBITDA on the Credit sheet (v2.4):** in the reported years it adds the depreciation and amortization the 10-K
  cash flow statement shows, as the company reports it; in the forecast it adds the model's own depreciation and
  amortization. Nothing to write.

Compile as usual. `STILL TO FILL` lists what the block still lacks, and format slips (an unknown area or driver, a
likelihood outside 1 to 5, a source id that is not in `sources`) stop the compile with the entry to fix. Log
`python SKILL/scripts/runlog.py runs/TICKER "risk profile done"`, then run `--full`. The full check fails on
`Risk register` while the block is missing or incomplete, whenever the pull saved the risk file. Without a risk file
(a demo pack, or a 10-K whose Item 1A could not be read) the sheets are still built from the model and the register
says that no risks were recorded; say so in the summary.

After the scenario runs the checker writes the stress tests (every switched driver at bear alone, revenue drivers
together, the other drivers together, all at bear, and the severe case with the cost of equity one point higher
and growth half a point lower) and the register's dollars a share as typed numbers dated "as of build", the same
way as the two scenario charts. Its report adds `Risk sheets read the checked model`, and two lines of facts:
`Risk profile (report only)` with the rating of each area, and `Stress tests`.

### The four analysis parts (v2.2, rule 0.31)

Four parts follow the Charts sheet: Scenarios, Price Implied, Returns and Earnings Quality (since v2.3 on two sheets:
Price Implied below the Scenarios, Earnings Quality below Returns on the Returns and Quality sheet). **They report;
they decide nothing.** No cell of the model reads them, and the Cover still rates on the base case.

Code writes three of them from the model's own cells, and there is nothing for you to write: **Price Implied** (the
terminal growth, the cost of equity and the cash flow the price would need, each solved in cells, with multiples at
the price and at the model's value), **Returns** (margins, return on equity and on capital, growth, reinvestment,
payout, the terminal return against the record) and **Earnings Quality** (cash against earnings, accruals, working
capital, and a scan of ten tests rated Clear, Watch or Flag by thresholds fixed in `scripts/analysis.py`).
Return on equity and the leverage in its split read n/a when equity is negative at either year end or assets are
more than ten times equity: a ratio over thin equity says nothing about the business (v2.3). Capital spending is
set against property depreciation when the draft could take it from the filings' tags (depreciation and amortization
less the amortization of acquired intangibles and the depreciation of equipment leased to customers); otherwise
against the depreciation line, and the scan line says which (v2.3).

**Scenarios needs one judgment from you: how likely the three cases are.** The sheet weights the bear, base and
bull values of the scenario runs with it. Write it in `decisions.yaml`, beside the `risk:` block:

```yaml
scenarios:
  probabilities: {bull: 0.20, base: 0.55, bear: 0.25}     # three shares that add to 1
  reason: "20 / 55 / 25. ..."      # starts with the weights, then says what moved them from 25 / 50 / 25
```

- **Start from 25 / 50 / 25** and move weight only for a reason you can name for this company today: a risk you
  scored 4 or 5 in the register that sits on one side of a switched driver, guidance already at one end of its range,
  a cycle near its peak or trough, a backlog that covers the forecast. The bull and bear cases put every switched
  driver at its end at once, so each is rarer than any one driver getting there. A run that keeps 25 / 50 / 25 says
  why the two ends are equally likely.
- **The base case stays the most likely of the three.** If the bear case looks like the likeliest outcome, the base
  assumptions are wrong: change them, not the weights (the checker warns).
- **Never set the weights to bring the weighted value toward the price**, or away from it. They describe the
  company, as every other input does.
- The worked block closes `SKILL/references/examples/GD.model.yaml`. Copy its pattern, never its content.
- Without the block the sheet shows 25 / 50 / 25, marked as a starting point and not a judgment, `STILL TO FILL`
  lists it at every compile and the checker warns `Scenario probabilities`.

**Read the Earnings Quality scan before you deliver.** A Watch or a Flag points to a place in the filings (the
receivables note, the cash flow statement's working capital lines, the share-based pay note). Read it there and
say in the summary what you found. Never change an input to clear a flag; the last two tests of the scan compare
the forecast's cash conversion with the record, and a flag on those is a reason to look again at the working
capital and capital spending assumptions, each of which already carries its own reason.

The checker's report adds `Scenario probabilities`, `Price Implied agrees with the checker's own solve` (the sheet's
two answers against the checker's), `Scenarios sheet reads the checked runs`, and two lines of facts:
`Probability-weighted value` and `Earnings quality scan (report only)`.

**The Cover shows a range; the rating reads the cost of equity used (rule 0.6, v2.5).** With `erp_today` filled,
the Cover shows the value and 12-month target at the 6.5% premium, the same two at today's premium, and `Value
range`. The rating has two outcomes, computed in the workbook: `BUY` when the 12-month appreciation plus the
dividend yield (Total Valuation Appreciation) reaches the cost of equity the model uses, otherwise `DO NOT BUY`. The
figures at today's premium are information; the rating does not read them. You do not choose the rating and you do
not move an input to change it. `cover.rating_rationale` says in one or two sentences which end of the range you
find more believable for this company and why. Write it from the Cover's final figures, after the last compile
(v2.5): the checker blocks a sentence that puts the value or the target on the wrong side of the price, or a cost
of equity the model does not have (the one it uses, the one at today's premium, an estimate on the Ke sheet or a
figure inside the analysts' range). v2.5 blocks an asset line below zero in any forecast year or scenario (hold it
at zero or let it run off more slowly) and warns on an assumption nothing on the way to the value reads (use it,
remove it, or mark its line `reference: true`). v2.5.1 blocks a model missing capex, depreciation or the
amortization run-off on Schedules. v2.5.2 blocks a cost line that flips the sign it has in every reported year or
outgrows revenue, a gross margin above 100%, member lines (passenger, cargo...) that stop adding up to their total
(the draft makes each a share of it), amortization carrying the depreciation figure, and a buyback made this year
(5%+ of market value) re-priced at today's price: `equity.repurchased_to_date: {value, shares, period_end, reason,
source}` gives it as the 10-Q reports it (the draft fills it); year 1 retires those shares as reported.

**The charts are drawn for you (v1.23).** The builder adds a `Charts` sheet after Beta Data (the four analysis
sheets, the five risk sheets and Sources follow it), a value-range chart on the Cover and shading on both sensitivity grids of the DCF sheet (blue where the value is above the current price,
red where it is below, the base case outlined). There is nothing to decide and nothing to write for them: every
chart reads the model's own cells, so it follows the workbook when a number changes. Two charts also need the
scenario results, which only the checker can compute: the value range and "What moves the value". After the
scenario runs of `--full`, the checker writes those values into the workbook as typed numbers dated "as of build",
recalculates once more, and reports two lines: `The delivered workbook is the one that was checked` (every number
outside the sheets that carry those typed values, which are Charts, Scenarios, Risk Summary, Risk Register and
Stress Tests, is identical to the checked file) and `Charts are in the workbook`. A line under the
table says so when the base value has moved since those values were written. On a `--check` compile, or with no switched
driver, those two charts say the scenario values are not written yet; that is expected before step 5. Never open
the workbook with openpyxl or another tool to add, move or restyle a chart. If the report warns that charts are
missing, say so in your reply; no number is affected.

## Step 6. Deliver

Deliver `runs/TICKER/TICKER model.xlsx` and `runs/TICKER/TICKER model.checks.md`. On claude.ai, copy both to
`/mnt/user-data/outputs/` so the user can download them. Then run
`python SKILL/scripts/runlog.py runs/TICKER --evidence` (a second) and copy `TICKER model.evidence.zip` beside
them: it holds the data as pulled, the draft, your decisions, the compiled model, the checker's report and the
build version, so the workbook can be rebuilt and audited later. Say in one line what it is. Then write a short
summary:
- value per share against the price (and the price date);
- the 12-month value range (v1.14): the target at the 6.5% premium and the target at today's premium, both from
  the Cover, and where the price sits against that range; then the rating and the bull and bear values. Never
  quote one end of the range alone;
- the 3–5 calls that move value most, each with its source;
- the warnings left for review;
- any reading you took where something was unclear.
- one line that the workbook has a Charts sheet, and that its value range and "What moves the value" charts show
  the scenario values as of this build (v1.23).
- the number of sheets as the checker's `Sheets` line gives it (v2.4): count tabs. Price Implied, Earnings
  Quality and Market Risk are parts written below another sheet, not sheets of their own.
- the risk profile (v2.1), from the checker's `Risk profile (report only)` and `Stress tests` lines: the overall
  rating, each area rated Elevated or High, the three highest-scoring risks of the register with their dollars a
  share, and the value in the all-bear and the severe stress test. Say in the same breath that the risk sheets
  describe the company and change no number of the valuation.
- the analysis sheets (v2.2), in three short lines: the probability-weighted value with the weights you gave and
  how it sits against the price (the checker's `Probability-weighted value`); what the price implies, the terminal
  growth and the cost of equity (`Reverse DCF`); and the earnings quality scan's overall result, naming each test at
  Watch or Flag and what you found where it points (`Earnings quality scan`).

If the status was UNVERIFIED, say first that the workbook was not recalculated by the checker, and that Excel
computes it on opening.

## Rules that are easy to break

- Every number in the model has a source id that resolves in `sources`. Every assumption has a reason that
  starts with the number and then says why. A proxy says `proxy:` at the start of its reason.
- No number typed inside a forecast formula: put it on an assumption row (`param`).
- Cite the filing or page actually read. A figure from memory is not a source: leave the input out and say so.
- To add a source, append `{id: S<next>, title, date, pages, url}` to `sources`. Never renumber existing ids.
- The valuation date is fixed by the draft: the day the data was pulled, or a demo pack's price date. Don't
  change it. If a run resumes more than 7 days later, the checker warns: pull the data again.
- Never edit the workbook by hand or with openpyxl, and never edit `model.yaml`, `model.draft.yaml` or
  `filing_extract.json`: change `decisions.yaml` and compile. A filing figure changes only under `corrections:`.
- Never let cash above the operating level earn interest, and never grow a year of debt repayment into the terminal
  value (rules 0.15, 0.17f).
- A smoke draft (`draft_model.py --smoke`) is a pipeline test. The checker refuses it as a model.
- The risk sheets report and never decide (rule 0.30): no input is moved to change a risk rating, every register
  risk cites the page it was read on, an agency credit rating is typed only from a page you read, and `impact` is
  typed only when `driver` is `none`.
- The analysis sheets report and never decide (rule 0.31): the scenario probabilities are a judgment with a reason,
  never set to move the weighted value toward or away from the price, and no input is changed to clear a flag of
  the earnings quality scan.

## Review mode (only when the request says "review mode")

Draft with `--review`:
`python SKILL/scripts/draft_model.py runs/TICKER/data runs/TICKER/model.yaml --review`. The model file then
carries `stop_1_approved` and `stop_2_approved`, and the checker warns until both are true.

- **Stop 1, after step 3.** Build the revenue sheet alone:
  `python SKILL/scripts/build_workbook.py runs/TICKER/model.yaml "runs/TICKER/TICKER revenue (stop 1).xlsx" --stop1`.
  Send it with a table: each revenue line, its 5-year history CAGR, the forecast path and the reason. Wait. On
  approval set `stop_1_approved: true` (under `set:` in decisions.yaml).
- **Stop 2, after step 4.** Send the workbook and `TICKER model.checks.md`, with the value, the 12-month value range,
  Ke at both premiums, the rating, and the 3–5 calls that move value most. Wait. On approval set `stop_2_approved: true` (under `set:` in decisions.yaml).
