---
name: equity-research
description: Builds an editable Excel equity valuation model (FCFE DCF, three statements, cited assumptions) for a U.S. non-financial stock. Use when asked for a model, DCF, valuation or price target.
---

# Equity research model (GD V4 method), skill version 1.18

A ticker goes in; an Excel model comes out, in the house style of Sravan's GD V4 and FedEx models (company
logo and colours on the Cover), with these sheets: Cover, DCF, Ke, Revenue Model, Income Statement,
Balance Sheet, Changes in Equity, Derived Cash Flow, Reported Cash Flow, Schedules, Beta Data, Sources.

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
  `first check passed`, `scenarios done`, `delivered`. Each takes a second. At delivery, run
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

The script first checks, in a few seconds, which sites this machine can reach. If it prints `NETWORK ERROR`
(exit code 5), SEC EDGAR is blocked. Do not stop the run. Copy its `FIX` line to the user in one sentence (the
domains to allow in claude.ai's code execution settings, so the next run pulls in 30 seconds), then go to path C.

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
   0.21), dated;
5. the market outlook for the company's main markets, and any structural threat to its revenue (for example AI
   replacing a software product);
6. the brand colours and a logo (Wikimedia first; skip the logo when the pull printed `LOGO: ... blocked`).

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
  - Your work on revenue is the driver build on top (volume x price for the large lines) and the growth and margin
    calls, not the line list.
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
- **PP&E schedule:** net PP&E rolls forward with capex (% of revenue) and depreciation (% of opening net PP&E).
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
  3. **Smaller lines** grow per line.
  4. **Scenarios** sit on the drivers (units and price of the largest line, growth of the next), as her switchboard
     does.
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
  The reason says which of these set the number. There is no separate threat step: it lives in this projection.
  No mechanical fade (rule 0.7).
- Each `param` gets a `reason` that starts with the number and then says why, and a `source` with ids from `sources`.
- **Keep reasons short:** one sentence (under about 120 characters) for minor lines. Write fuller reasons only
  for the calls that move value: revenue, margins, capex, cost of equity and the terminal inputs.

A growth line, from the approved Coca-Cola model (six forecast years):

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
  the plug. Retained earnings, treasury stock and APIC come from Changes in Equity. Mark debt lines `debt: true`.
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
  says where you looked (rule 0.3). Betas come from the Beta Data sheet (rule 0.18); weights follow rule 0.2 and
  the draft sets `weights: auto`, which applies it in the workbook; set numbers only to drop an estimate you
  distrust. The rule: compute all three estimates and take their median, except that a forward estimate built on EPS growth above 15% leaves the median (it treats a short burst as permanent growth) and gets weight 0; then give 0 weight to any estimate more than 2 points from the median.
  To drop an estimate you do not trust (a rebound year in the consensus, a peer set that does not fit), keep it
  computed and give it weight 0 in `weights` with the reason in `weights_reason`: it still counts toward the
  median. Marking a consensus you found as unavailable moves the median and is blocked. A DAL run did this and
  came out at Ke 12.5% instead of 14.1%, about $11 a share too high.
- **DCF:** the terminal FCFE is built from a cited return on new equity (rule 0.15a): set `dcf.terminal_return_on_equity` (the draft puts an anchor there, see rule 0.25 below; keep it within 3 points unless the company gives a named reason, and write your own reason either way). Stock compensation is a cost (rule 0.15b), and the draft adds a credit line that draws only when a scenario would run out of cash, so don't add a bond to keep the bear case positive. Terminal growth 2–3% with a reason (rule 0.4); up to 4% only for a business whose growth has durably run above the economy, with the reason (v1.11). The checks report also shows the value with the plain terminal formula (final-year FCFE grown at g); mention it in your summary; `terminal_policy: constant_leverage` (rule 0.15). The final forecast year is grown forever, so bring it near steady state: capex close to depreciation plus growth, not a build-out year. The checker warns when final-year capex is above 1.3× depreciation with terminal growth of 3% or less; either bring capex down or give the reason in `dcf.terminal_capex_reason`.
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
  (4) **S&P 500 growth:** Yardeni Research's S&P 500 LTEG first, then FactSet, then LSEG; name the publisher in
  `growth_quote` (or `growth_publisher`). Do not use a figure from any other series without `growth_basis_reason`.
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
  `dcf.non_operating_assets`, shown and not added. For each one answer `earnings_in_forecast` (true when the income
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
- **Steady inputs (v1.5):** two runs of one ticker must land close, so two inputs have one definition each.
  (1) Company EPS growth in the forward Ke is the consensus long-term (5-year, per year) EPS growth rate, marked
  `horizon: 5y` under `forward_beta`, never next year's or a 3-year figure; if only another horizon exists, set
  `horizon` to it and say where you looked in `horizon_reason` (the checker blocks a growth rate with neither).
  (2) The terminal return on new equity starts at the draft's 5-year average ROE (`default_value`); a value more
  than 3 points away is shown for review, so its reason must say why (peers, trend, the business).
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
  charted by Yardeni Research), dated, marked `growth_basis: lteg` and `horizon: 5y` under `sp500`; if it cannot be
  reached, the best 5-year figure with `growth_basis_reason`.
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
- **Cover:** the indicated annual dividend (latest declared × 4, cited) and a rationale without numbers that go stale.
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

**The Cover shows a range and the rating reads it (v1.14, rule 0.6a).** With `erp_today` filled, the Cover shows
the value and 12-month target at the 6.5% premium, the same two at today's premium, and `Value range`. The rating
has three outcomes, all computed in the workbook: `BUY` when the stock clears its cost of equity at both ends,
`DO NOT BUY` when it clears at neither, `BUY ONLY AT TODAY'S PREMIUM` when only the lower cost of equity clears.
You do not choose the rating and you do not move an input to change it. `cover.rating_rationale` says in one or
two sentences which end of the range you find more believable for this company and why.

## Step 6. Deliver

Deliver `runs/TICKER/TICKER model.xlsx` and `runs/TICKER/TICKER model.checks.md`. On claude.ai, copy both to
`/mnt/user-data/outputs/` so the user can download them. Then write a short summary:
- value per share against the price (and the price date);
- the 12-month value range (v1.14): the target at the 6.5% premium and the target at today's premium, both from
  the Cover, and where the price sits against that range; then the rating and the bull and bear values. Never
  quote one end of the range alone;
- the 3–5 calls that move value most, each with its source;
- the warnings left for review;
- any reading you took where something was unclear.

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
- Never edit the workbook by hand or with openpyxl, and never edit `model.yaml`: change `decisions.yaml` and compile.
- Never let cash above the operating level earn interest, and never grow a year of debt repayment into the terminal
  value (rules 0.15, 0.17f).
- A smoke draft (`draft_model.py --smoke`) is a pipeline test. The checker refuses it as a model.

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
