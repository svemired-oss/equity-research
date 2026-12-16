# File formats in one page (v2.1)

Read this once instead of opening `model.draft.yaml`, `compile_model.py` or `assumptions.yaml` to learn the layout.
The line names and their keys for this ticker are in the **Line map** at the end of `model.draft.md`.

## What you write: `decisions.yaml` (the draft pre-fills it with its own values)

```yaml
sources:                      # new sources only; ids must not repeat the draft's
  - {id: S20, title: "...", date: "2026-10-30", url: "https://..."}
params:                       # one entry per assumption row; key is "Sheet:Line name" from the Line map
  "Rev:AWS":                  # ALWAYS quote the key (names hold colons, commas, $)
    base: [0.36, 0.30, 0.25]  # one value per forecast year; a short list holds its last value; one number fills all
    bull: [...]               # only with bear + switch (a scenario switch)
    bear: [...]
    switch: AWS growth
    switch_basis: core_segment
    reason: "36% in 2026: ... "   # starts with the number, then why
    source: S1, S20
    forecast: "{prev} * (1 + {param})"   # optional: change how the line forecasts
lines:                        # structure changes; `line:` uses the line fields below
  - {section: revenue, after: "AWS", line: {name: ..., ...}}       # or before: / replace:
remove: ["Sch:Some line"]
set:                          # everything that is not a line, by dotted path
  dcf.terminal_growth: 0.025
  dcf.terminal_growth_reason: "..."
corrections:                  # v1.21: only for a figure the draft read from the filings that is wrong
  - {line: "BS:Total current assets", year: 2025, value: 25392, reason: "what is wrong", source: S1}
  - {field: equity.last_share_count, value: 713.4, reason: "what is wrong", source: S1}
risk:                         # v2.1: the risk profile (report only; SKILL.md step 5 has the full example)
  register:                   # 8 to 20 risks over at least 4 areas: strategic, operational, financial, market, legal
    - {area: operational, risk: "short name", detail: "what could happen", source: S1, where: "Item 1A, risk 7",
       likelihood: 3, likelihood_reason: "3: ...", driver: "AWS growth", mitigant: "...", warning_sign: "..."}
  credit_ratings: [{agency: "S&P", rating: "AA", outlook: Stable, as_of: "2026-10", source: S21}]
  debt_maturities: {source: S1, as_of: "2025-12-31", basis: principal, total: 10750,
                    years: {2026: 500, 2027: 1250, thereafter: 9000}}
  undrawn_credit: {amount: 5000, source: S1, note: "..."}
  market_exposures: [{exposure: "Interest rates", what: "...", source: S1, where: "Item 7A"}]
scenarios:                    # v2.2: how likely the three cases are (report only; the Scenarios sheet weights with them)
  probabilities: {bull: 0.20, base: 0.55, bear: 0.25}      # three shares that add to 1; the base stays the largest
  reason: "20 / 55 / 25. ..."                               # what moved them from the 25 / 50 / 25 starting point
```

`driver` is a switch label, a list of switch labels, `all_bear`, `cost_of_equity`, `terminal_growth`, or `none` (only
then `impact: 1-5` and `impact_reason`). In place of a list that does not exist for this company write
`credit_ratings_note`, `debt_maturities_note` or `market_exposures_note` with where you looked.

Each key is written once (one `set:` block, one `reason:` per entry) and every field must exist: a key written
twice, or a misspelt field, stops the compile with the line numbers and the closest real field (v1.21).

Sheets: `Rev` revenue, `IS` income_statement, `BS` balance_sheet, `Sch` schedules. Never edit `model.yaml`.
Compile early and often: `python SKILL/scripts/compile_model.py runs/TICKER --check` (write revenue first, compile,
then the rest; do not write the whole file before the first compile).

## Line fields (for `lines:`)

`name`; `history: [..]` + `history_source`; `forecast: '<formula>'` with optional
`param: {label, history: '<formula>', base, reason, source}`; or `sum: [names]`; `reported: [..]` (10-K totals the
history must tie to); `role`; `header: true`; `bold`; `blank_before`; `reference: true` (v2.5: a line kept only to show something,
which nothing on the way to the value reads; the checker lists it instead of warning); balance sheet: `debt: true`, `cf_section`,
`cf_split`. A line without `param` carries `reason`/`source` itself.

Formulas: `{Line}` same sheet, `{IS:Line}` another sheet (Rev, IS, BS, Sch, Eq, CF), `{Line@prev}` last year,
`{prev}` this line last year, `{param}` this line's assumption.

Operating income chain (rule 0.17a): segment margins on Rev -> `Rev:Operating income` (a `sum`) -> the income
statement's balancing cost line (`revenue - {Rev:Operating income} - other costs`) -> `IS` operating income =
`{Rev:Operating income}`. Do not rebuild this chain; change margins through `params`.

## Inputs under `set:`

- `cost_of_equity.sp500: {forward_pe, eps_growth, horizon: 5y, growth_basis: lteg, source}`
- `cost_of_equity.forward_beta: {available, forward_eps, eps_growth, horizon: 5y, source, reason}`
- `cost_of_equity`: `erp` (historical 6.5%, main value), `erp_today: {value, asof, source, quote}` (second line; `quote` is Damodaran's line with the first of his five figures, "Trailing 12 month, with adjusted payout"; `basis_reason` only if the page cannot be read); `lead: historical|comparable`,
  `lead_tests: {stable_mature: true/false, business_or_debt_changed: true/false}`, `lead_reason`;
  `lead_tests_reason` (only to answer the tests differently from the figures);
  `analyst_range: {estimates: [{who, value, kind: ke|wacc, asof, source}, ...], outside_reason}` (at least two
  published figures; the compiler fills low and high from the list; no inferred ranges); `erp_today.asof` within 45
  days of the valuation date; peers may carry `weight` + `weight_reason`;
  `sp500` also takes `growth_quote`, `growth_asof`
- `cost_of_equity.comparable_peers: [{ticker, levered_beta, debt_to_equity, tax_rate, reason, source}]`
- `cost_of_equity.company_capital_structure: {debt_to_equity, tax_rate, source}` (v1.21: the draft also fills
  `debt_musd`, `debt_as_of`, `debt_lines`, `debt_note` from the balance sheet's borrowing lines; give
  `debt_basis_reason` with a source id when the ratio should leave lines out, for example a finance arm's
  borrowings); a balance sheet borrowing line that is not debt takes `debt_reason` under params;
  `cost_of_equity.weights_reason`
- `dcf.terminal_growth`, `dcf.terminal_growth_reason` (the draft fills both from the revenue history; change both
  together), `dcf.terminal_return_on_equity: {value, reason, source}` (`value` starts at the draft's anchor;
  `default_value`, `roe_median`, `terminal_growth_default` and `terminal_growth_basis` are the draft's and are
  restored if retyped), `dcf.terminal_policy`
- A line named without its sheet (`Accounts receivable, net`) is found when only one sheet has that name;
  a reason for a line with no assumption row goes under params: `"IS:Net income": {reason: "..."}`
- `cost_of_equity.analyst_range.sources_reason` (when fewer than two of valueinvesting.io, alphaspread, GuruFocus
  publish a cost of equity), `cost_of_equity.sp500.growth_publisher`
- `dcf.non_operating_assets: [{name, value_musd, include, basis: filing, earnings_in_forecast: true/false, reason,
  source, override_reason}]`
  (the draft lists material stakes here, shown and not added; `earnings_reason` when your answer differs from what
  the forecast shows; `dcf.stakes_reason` when you delete a listed stake)
- `company.guidance: {revenue, margin_or_eps, tax_rate, capex, buybacks}`, each `{found: true/false, text, quote,
  source}`; `tax_rate` also `rate`
- `income_statement.year1_net_income_reason` (one line with the figure, before the first full run)
- v1.17: `lines: [{rename: "old", to: "new"}]`; `"<Sheet>:<interest line>": {year1_reason: "..."}` under params;
  `dcf.buyback_path_reason`; `company.guidance.tax_rate: {rate, basis: gaap|non_gaap}`;
  `cost_of_equity.peers_basis`; `erp_today` arrives filled when the pull could read Damodaran's page
- v1.16 reason keys: `dcf.margin_path_reason`, `dcf.year1_operating_income_reason`, `dcf.buyback_year1_reason`
- A block such as `equity:` written at the top level is read as `set:` entries and the compile says so; any other
  unknown block is an error. A `lines:` entry may carry the line's fields directly (`name:` beside `section:`).
  A duplicate source id is answered with the next free id.
- v1.21 reason key: `dcf.finance_arm_funding_reason` (a finance arm's borrowings and lending part by more than a
  tenth of the larger of the two over the forecast). v1.22: the draft starts a finance arm's lending lines as
  `forecast: '{prev}'` (held flat, like the debt lines); to grow one, replace its forecast and do the same for the
  arm's borrowings
- Reason keys the checker reads: `dcf.tax_rate_reason`, `dcf.capex_path_reason`, `dcf.debt_increase_reason` (must
  cite a source id), `dcf.funding_reason`, `dcf.terminal_capex_reason`, `revenue.segment_change_reason`
- `equity.<item>: {base, reason, source}` for dividend_growth, repurchase_value, stock_compensation,
  option_proceeds, shares_issued, apic_change; `equity.current_share_count: {value, reason, source}`;
  `equity.repurchased_to_date: {value, shares, period_end, reason, source}` (v2.5.2: cash paid and shares retired
  for buybacks this fiscal year to the latest 10-Q; year 1 retires those shares as reported and prices only the rest
  of `repurchase_value`; the draft fills it, and the checker requires it when it is 5% or more of market value)
- `cover.rating_rationale` (say which end of the value range fits the company), `cover.rating_words: [buy, sell]` (optional; default BUY, DO NOT BUY), `cover.dividend_declaration: {per_payment, payments_per_year, declared: YYYY-MM-DD, source, note}` (a payer's newest dividend announcement from the company's own release, a newswire or an SEC filing; v2.5.1; v2.5.3: checked against `company.year1_evidence.dividends_quarter`, what the latest 10-Q quarter declared, which the draft fills; `note` says why a payment below it is right), `cover.indicated_annual_dividend` (optional: per_payment × payments_per_year when not given; with `cover.dividend_source`), `brand: {primary, secondary, logo, source}`

## What the compiler does for you (v1.12), and what it will not do

Each compile prints, after `compiled ...`: `note:` lines (what it did on your behalf), `STILL TO FILL` (every input
the checker asks for that is still empty; fill them all before `--check`), and `LIKELY:` (a switch that looks upside
down). Read all three every time. It reports every decision error in one pass, so fix them all before compiling again.

- **Quote text.** Put every reason, title and quote in double quotes. `reason: 36% in 2026: strong demand` is not
  valid YAML. If one slips through, the compiler quotes it and says `YAML FIXED`; it never changes a figure.
- **`section:` may be left out** when the `before:`/`after:`/`replace:` line exists in only one section.
- **Volume x price on a line the draft already has:** do not retype it. Under `params` give only the new forecast:
  `"Rev:iPhone": {forecast: "{iPhone units (millions)} * {iPhone revenue per unit ($)}"}`. The line keeps its
  reported history and the draft's growth row is dropped. Add the two driver lines under `lines:`; give the price
  line `history_formula: '{iPhone} / {iPhone units (millions)}'` so its history is never typed.
- **`replace:` under the same name** keeps the draft's history, reported figures and role. Do not give new ones
  (v1.21): every figure the draft read from the filings is compared with `filing_extract.json`, and a changed one
  stops the compile. A wrong filing figure is corrected under `corrections:` (`line` + `year` + `value`, or a whole
  `history: [...]` row, or `field` for `equity.last_share_count`, `equity.last_dividend_per_share` and the 10-Q
  evidence), each with a reason and a source id; the model keeps the list, the checks report prints it and the
  workbook marks the cell. A line you add types its own history, in the statement's units (USD millions), with a
  `history_source` that names a source id.
- **Changing a line the model has** (v1.20): `- {section: balance_sheet, replace: "Total assets", line: {sum: [...]}}` keeps the name when the new line gives none; `line: "Total assets"` with the fields beside it, or an entry that names an existing line with no `before:`/`after:`/`replace:`, is read the same way. To rename use `- {rename: <old>, to: <new>}`; to drop a line list it under `remove:`.
- **A rebuilt line and its old entry:** if you leave the template's own `base` values on a line that no longer uses
  `{param}`, they are left out with a note. Values you changed are never dropped: the compiler stops and names them.
- **Switches:** bull is the case that RAISES value. For a cost ratio, capex, tax rate or working-capital days the
  bull value is the LOWER number. `switch`, `bull` and `bear` go together; `switch: null` removes a draft switch.
- **Empty slots** (`''` or `null`) under `set:` are ignored until filled.
- **Figures the draft computed stay the draft's:** `dcf.terminal_return_on_equity.default_value` (the 5-year average
  from the filings) and `lead_tests_basis`. Set `value` and `reason` for your own return on equity.
- **Line names:** a stray space or different capitals still finds the line.
- A line left on `forecast: TODO` stops the compile with `NOT BUILT` and names the lines.
- The compiler never loosens a check. The checker is unchanged and still decides PASSED or BLOCKED.
- **Charts need nothing from you (v1.23).** No field in `decisions.yaml` belongs to a chart. The builder draws them
  from the model's cells; the checker writes the scenario values two of them show, dated "as of build".
- **Risk sheets (v2.1):** you write only the `risk:` block. Every ratio, rating, stress test and dollars-a-share
  figure on the five sheets is computed; a format slip in the block stops the compile and names the entry, and
  what is still missing is listed under `STILL TO FILL`. Nothing in the block changes a number of the model.
- **Property depreciation (v2.3, written by the draft):** the depreciation line of `schedules` carries
  `property_depreciation`, the history of depreciation of property alone (`history`, `of`, `basis`, `source`), from the 10-K
  tags. Returns and Quality reads it for capital spending against depreciation. Leave it as the draft wrote it; it
  is absent when the filings give no split.
- **Analysis sheets (v2.2):** you write only the `scenarios:` block (three probabilities and their reason). Price
  Implied, Returns and Earnings Quality are computed from the model's cells; the Scenarios sheet weights the
  checker's bear, base and bull values with your probabilities. Probabilities that do not add to 1, or a key other
  than bull, base and bear, stop the compile. Nothing in the block changes a number of the model.

## Checker habits that cost reruns

- Year-1 net income more than 25% from last year passes on its own when the 10-Q's year-to-date figures imply it;
  year-1 interest passes when the rate on average debt is within 25% of last year's (interest moved with debt).
- With `weights: auto` the weights are the rule; do not type weights to clear a check.

- A reason on a flagged line must start with the figure ("5,074 in 2026: ...").
- Year-1 interest expense more than 25% from last year needs a reason with the number on that line.
- The base case may not draw the credit line: fund a gap with cash down to its minimum, then cited debt (rule 0.22).
- Every source id you cite must exist; every source you add should be cited.
