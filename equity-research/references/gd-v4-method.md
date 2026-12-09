# The GD V4 method

This is how Sravan builds an equity model. Claude follows it for every ticker. Code builds the workbook; Claude
makes the analyst calls listed here, each with a written reason and a source.

**Sources, in order of authority (newest first):**

1. Decisions recorded in this file (Section 0), which override everything below them.
2. `FedEx final.xlsx` (April 2026, Mayer Fund): the most recent hand-built model. It is the reference for the sheet
   layout, the cost of equity and DCF sheets, and how growth reasons are written. Its driver detail is more than most
   companies need (rule 0.11); GD V4 is the simpler pattern.
3. The v2.1 written spec (March 2026), consolidated from the Newmont, Dell and GM models. It is kept in the
   builder's own notes, not shipped with this skill: everything a run needs from it is restated in this file.
4. The builder's method notes (November 2026, not shipped): the method shared by three reviewed Mayer Fund models.

**Stops.** The two review stops below (rule 0.1, Section 2) apply only in review mode (see SKILL.md). A normal run
goes straight through to the final model; the checker is the gate.

---

## 0. Decisions that override the v2.1 spec

| # | Topic | Rule | Why |
|---|---|---|---|
| 0.1 | Who sets assumptions | Claude proposes every forecast input with a one-line reason and a source. In review mode, the user approves at two stops (Section 2); otherwise the run goes straight through and the checker is the gate. This replaces v2.1 decision 7 ("ask the user every time"). | One run per ticker should not need 60 questions. |
| 0.2 | Cost of equity | CAPM on three betas (forward, comparable, historical), each turned into its own Ke. ERP = historical 6.5% (Damodaran), dated and cited; the implied S&P 500 ERP is shown for reference only. **Weights:** no fixed set. Start with equal weights so the result sits in the middle of the three. An estimate that is out of proportion gets weight 0 and the others share equally. Default test for "out of proportion": its Ke is more than 2 percentage points from the median of the three. Claude may also drop one for a stated reason (stale consensus, a peer set that doesn't fit) by giving it weight 0; a dropped estimate stays computed and still counts toward the median of the three. Exception (Sravan, December 5, after the AMZN runs): a forward estimate built on EPS growth above 15% treats a short burst as permanent growth, so it leaves the median and gets weight 0; the median is then of the other two. `forward_beta.available: false` is only for a company with no consensus EPS to find. | Sravan, December 4. The 2-point test is Claude's default; change it if you draw the line elsewhere. |
| 0.2b | Cost of equity where analysts are (v1.9) | Changes rule 0.2 (Sravan, December 8). The beta that fits the company leads: its own past beta for a stable, mature business; the sector beta when the business or its debt has changed or the history is short; the forward estimate is a cross-check (60 / 30 / 10). No estimate is dropped for distance from the median (it keeps half its weight beyond 2 points); a peer beta more than 0.3 from the peer median gets half weight. S&P 500 growth above 15% is capped. Each run cites the cost of equity analysts use for the company, and the checker shows a Ke outside that range. | AAPL v1.8 runs: Ke 12.55% / 12.35% and value at 0.3x price; the forward 7.2% was dropped while two estimates near 12-13% kept 50/50. "The cost of equity should be equal to what most analysts use; use beta depending on the company: is it the future, the sector or the past that matters." |
| 0.2c | Both premiums shown (v1.10) | The main value keeps the historical 6.5% premium. The workbook also shows the cost of equity and value per share at today's implied premium (Damodaran, dated), beside the cost of equity analysts use for the company. | Sravan, December 8, after the professor's AAPL model (Spring 2025): it uses 6.5% and a 13.28% cost of equity, while analysts sit about 3 points lower. "Show both in the workbook." |
| 0.3 | Forward beta | Forward Ke: Re = 1 / forward P/E + g (the forward P/E already holds next year's earnings, so growth is not added twice; fixed December 6), and the same for the S&P 500. Needs the forward EPS and consensus growth. Claude may take them from a public consensus page, cited and dated. If no source can be cited, label forward beta "unavailable" and weight comparable and historical 50/50. | The builder had no consensus data; Claude can look it up but must cite it. |
| 0.4 | Terminal growth | Gordon growth on the terminal year's FCFE (rule 0.15). g is an analyst assumption with a written reason; default 2.5%, range 2.0–3.0%. FedEx final used 2.8%. Flag (do not change) a final year where capex is below D&A. | Method notes rule 1; FedEx final. |
| 0.5 | Comps | Peers live on the Ke sheet for comparable betas. A peer-multiples table is shown as a cross-check only; the target comes from the DCF. | November 20 decision. |
| 0.6 | Rating | Two labels, no HOLD: **BUY** if (12-month price appreciation + dividend yield) ≥ Ke, otherwise **DO NOT BUY**. | Sravan, December 4 (no HOLD). Claude chose DO NOT BUY over SELL: the rule tests a hurdle, and a stock expected to return +5% against a 9% Ke is a pass, not a sell call. FedEx final's formula is the same test with SELL as the label. |
| 0.6a | Rating on the value range (v1.14) | When today's implied premium is given (`erp_today`), the Cover shows the value and 12-month target at both premiums and the range between them. **BUY** if (12-month appreciation + dividend yield) ≥ Ke at both ends, **DO NOT BUY** if at neither, **BUY ONLY AT TODAY'S PREMIUM** if only the lower cost of equity clears. Without `erp_today` (GD V4) rule 0.6 applies unchanged. No input is tuned to move the rating. | Sravan, December 8 ("Show a range and rate on it"), after the finding that the 6.5% premium alone explains 15-38% of the gap to price. This adds a third outcome to Sravan's two-label rule; it is not a HOLD (it states the condition under which the stock is a buy). Sravan has not yet reviewed it. |
| 0.7 | Growth path | No mechanical fade. Every revenue line has its own growth % for every forecast year, each with a reason (guidance, history, market outlook). The builder's fade to 4% nominal is only a fallback when nothing better can be cited, and must be labeled as such. | FedEx final, Revenue rows 97–154. |
| 0.8 | One-off charges | Historical margins used for projection exclude disclosed unusual items (impairments, restructuring, litigation, "other operating charges", asset-sale gains/losses). An item recurring in 3+ of the last 5 years is projected at its average (v2.1 decision 19). | KO lesson (November 21): counting its one-off charges as recurring cut the base margin from 30.1% to 24.7%. |
| 0.9 | Debt | Tranche-level schedule from the 10-K debt footnote (v2.1 decision 27). Fallback when the footnote is too thin: debt held at last year's debt/EBITDA, labeled. Interest runs on prior-year (or average) balances, never the current year's. | v2.1 plus method notes rule 8. |
| 0.10 | Scenarios | Switches only for the drivers that make a big difference or are a core part of the business; which ones depends on the business, and Claude says why for each. Guide: the drivers behind the largest revenue lines, or a driver whose bull–bear spread moves value per share by 5% or more. Each switched driver gets bull/base/bear rows, selected by a CHOOSE() switch on the Cover (1 = bull, 2 = base, 3 = bear). Other drivers keep a base row only. Spread is set per driver with a reason; ±0.5% growth or margin is the default when there is no better basis. For a company reported in a few segments, the GD V4 pattern applies: one revenue switch and one margin switch per segment, a switch moving every line it names (`switch_basis: core_segment`). | Sravan, December 4; FedEx final Cover H7:I20 (six switches); GD V4 Cover (revenue and margin per defense segment); v2.1 decision 9. |
| 0.11 | Model depth | Depth follows the business. A company with simple reporting gets a simple model, like GD V4 (four segments). FedEx-level driver detail is used only where the company reports drivers that move value. Claude states the depth it chose and why at stop 1. | Sravan, December 4: GD V4 is much simpler than FedEx final. |
| 0.12 | Data and dates | History comes from the company's own filings: SEC XBRL for the 5 most recent 10-Ks, plus the 10-K tables (segments, debt, inventory, equity) and the investor relations site (guidance, earnings releases, decks). The 10-K cash flow statement goes in as a history sheet for reference, as in the Adobe and Seagate models. The valuation date is the day the model is built. | Sravan, December 4. |
| 0.13 | Order of work | Revenue (history, then each line projected from past trend, future expectations and guidance) → income statement → net income into the cash flow → balance sheet (10-K tables projected as schedules and linked in; other lines projected on their own) → balance-sheet changes into the cash flow → closing cash into the balance sheet, which then balances → Ke → terminal growth → DCF → Cover → scenarios last. | Sravan, December 4; the same flow in all eight Mayer Fund models checked (McCormick, Veeva, EOG, Align, P&G, Seagate, Constellation, Adobe) and FedEx final. |
| 0.14 | Excel first | The Excel model is finished and reviewed before any PDF work starts. | Sravan, December 4. |
| 0.15 | Terminal year | The terminal value grows a normalized year, not the final forecast year as it stands: final-year FCFE less its net borrowing, grown at g, plus terminal borrowing of final-year debt × g (debt grows with the business, so leverage stays constant). The DCF sheet shows the bridge, and the sensitivity grid recomputes it at each g. `terminal_policy: as_is` is kept only for replays of hand models. | Sravan, December 4 (constant leverage), after the AI review: GD's 2031 FCFE carried $503M of repayments that the old formula repeated forever. |
| 0.15a | Terminal FCFE from return on new equity | Terminal-year FCFE = final-year net income × (1 + g) × (1 − g / ROE), where ROE is the return the company earns on new equity in the terminal period, cited (`dcf.terminal_return_on_equity`). Equity reinvestment then matches the growth it pays for, so a build-out year (capex far above depreciation) is not carried forever. The cash-flow bridge of rule 0.15 stays on the DCF sheet for reference. `terminal_method: cash_flow` with a reason keeps the old bridge. | Sravan, December 6, after two AMZN runs carried 1.5–1.6× capex/depreciation into the terminal value. |
| 0.15b | Stock compensation | Stock compensation is a cost to today's owners: FCFE is net of it (no add-back), and the value is divided by today's share count. `dcf.stock_comp_policy: add_back` restores the old treatment for replays. | Sravan, December 6 (outside review: the add-back never charged future dilution; about −$21 a share for AMZN). |
| 0.16 | Horizon | Forecast years run until the last fiscal year ends at least 4.5 years after the valuation date: five years normally, six when the valuation date falls late in a fiscal year. | AI review: a December valuation date left GD 4.08 years of explicit forecast. GD V4 runs 2026–2031; FedEx final runs five years from an October date. |
| 0.17 | Schedules | Following GD V4, corrected where the review found errors: (a) income-statement cost lines reconcile to segment operating earnings by construction: one line is the balancing line and its implied ratio is shown beside its history; (b) PP&E as a gross rollforward (capex, depreciation as % of average gross PP&E, retirements), with capex and depreciation history taken from the cash flow statement; (c) debt note by note from the debt footnote, with coupons, maturities, a stated refinancing policy, issuance costs, and total debt tied to the balance sheet; (d) amortization from the 10-K's expected-amortization table; (e) equity in cash and non-cash pieces: cash repurchases from the cash flow statement, stock compensation (non-cash), option-exercise proceeds (cash, left out of FCFE) and treasury shares reissued; (f) interest income only on operating cash, because the FCFE valuation already counts cash above that level when it is earned; (g) for backlog businesses, backlog by segment with coverage of next-year revenue. | Sravan's GD V4 workbook and the AI review, December 4. |
| 0.17b | Depreciation reaches operating income (v1.6) | For capital-heavy companies (depreciation above ~5% of revenue), operating income carries depreciation above last year's depreciation/revenue rate (`Depreciation above the margin rate`), because the reported margins already include last year's rate. Margins stay on operating income as reported; a build-out lowers operating income as its assets depreciate. Drafted automatically. | AMZN runs, December 7: the hand-built EBITDA structure took 13 of 22 minutes; without a depreciation charge a higher depreciation rate raised FCFE at no cost. |
| 0.18 | Betas | Historical and peer betas are recalculated in the workbook (Beta Data sheet: 61 month-end closes, returns, SLOPE against the S&P 500), so anyone can reproduce them. | AI review: beta inputs were not reproducible. |
| 0.19a | Non-operating assets (v1.5) | Replaces 0.19 (Sravan, December 7): whether a stake or other non-operating asset is added is Claude's call on each run, with a cited value and a reason, on its own DCF line; the checks report shows the value with and without it. | "Adding Anthropic's value to Amazon is a decision Claude makes while making the DCF; we don't make assumptions." |
| 0.20 | Steady inputs (v1.5) | Company EPS growth in the forward Ke is the 5-year consensus (`horizon: 5y`); the terminal return on new equity starts at the 5-year average ROE, and a departure of more than 3 points is flagged with its reason. | Sravan, December 7, after AMZN moved from $112 to $143 between two runs on the same method (25% vs 10% growth). |
| 0.21 | Steady inputs (v1.7) | One definition each, departures need a cited reason: tax rate = 3-year average effective rate (within 2 points); final-year capex = 5-year median of capex/revenue (year 1 from guidance, straight glide); debt grows no faster than operating income (at most 1.25x today's ratio) unless issuance is announced; a non-operating asset is valued as the company's latest filing values it, or at a disclosed ownership share of a priced round; S&P 500 growth is the consensus long-term EPS growth (LTEG). | AMZN v1.6 runs a and b, December 7: $137.13 vs $116.74 with Ke, g and terminal ROE equal; the gap came from these five inputs. Sravan approved all five. |
| 0.22 | Same structure, same calls (v1.8) | The model is built on the reportable segments (the split with segment profit) when the 10-K gives one. A build-out is funded from operating cash, then cash down to its 5-year minimum share of revenue, then cited debt. A non-operating asset is added when three tests hold (its earnings are outside the forecast, the filing gives a value, it is 2% of value or more); Claude may decide otherwise with a stated reason. | AMZN v1.7 runs a and b, December 7: $112.84 vs $83.14 from 3 segments vs 7 product lines, stake added vs not, debt $318B vs $173B. Sravan approved all three; the stake call stays Claude's. |
| 0.23 | Driver-based revenue for every company (v1.11) | Revenue lines are the products or businesses the company sells (a purely regional split ranks below a product split). Each large line is volume x price from the company's operating metrics or a cited estimate; smaller lines grow per line; scenarios sit on the drivers. Terminal growth may reach 4% with a reason, and the plain terminal formula's value is shown beside the model's. | Sravan, December 8, after the line-by-line comparison with the professor's AAPL model: "the assumptions are the same except the revenue modelling; I want the skill to adopt this approach, and similar for any other model." |
| 0.24 | Same starting point for every run (v1.13) | The draft, not Claude, fixes what the filings fix: revenue lines are the latest 10-K's reportable segments (with a `Corporate and eliminations` line when segments and consolidated revenue differ; on restated years only when the segments changed, never reallocated by hand); the lead-beta tests are computed from history (growth within 10% a year, profit every year, 60 months of prices; debt changed by more than 50% in three years or a 25% revenue move); the analyst range is the lowest and highest of at least two listed, published figures; today's premium is at most 45 days old; the 5-year average return on equity is the draft's figure; stakes are listed from the newest filing with figure and quote. Claude may depart from a computed answer with a stated reason; whether a stake is added stays Claude's call. Year-1 net income and interest pass when the 10-Q's year-to-date figures or the rate on average debt explain the change. Live SEC data is the default; a demo pack is used only on request or when SEC is unreachable. | Sravan, December 8, after the v1.12 test round (COST, UPS, CRM, CAT twice each): "fix all of them, make sure the quality doesn't go down." The thresholds are Claude's proposal, shown to Sravan with the build. |
| 0.25 | Same starting point for the terminal value (v1.15) | The draft computes two anchors from the filings and every run starts from them. **Return on new equity:** halfway between the cost of equity and the 5-year median return on equity, the median held between the cost of equity and 40%; a choice more than 3 points away is shown in the checks with its reason. **Terminal growth:** 2.5%, or 3.0% when revenue grew at least 6% a year over the history with no down year; a different figure is shown with its reason. Neither is fixed: Claude departs for a specific, named reason about the company. Analyst cost of equity figures are read from valueinvesting.io, alphaspread and GuruFocus on every run (a WACC never sets the range); S&P 500 long-term growth from Yardeni's LTEG, then FactSet, then LSEG. A balance-sheet breakdown the latest 10-K no longer shows (receivables gross and allowance) leaves the balance sheet; revenue lines shown on the income statement are used when no note gives a split that adds up; a split by timing of recognition is never a revenue structure. | Sravan, December 8, after the v1.14 test round ("fix at the source, loosen no check"; the return is not to be pinned). The midpoint, the 40% ceiling, the 3-point band and the 6% growth test are Claude's proposal, shown to Sravan with the build. |
| 0.26 | One rule per call that runs made differently (v1.16) | Each call below starts from a figure in the filings, and a departure is shown in the checks with its reason; none is a fixed value. **Today's premium:** the first of Damodaran's five monthly figures (trailing 12 month, adjusted payout), with the line quoted. **Guidance:** looked for once, five items, each found or not found. **Tax:** year 1 guided rate, else the 10-Q year-to-date rate; later years the 3-year average. **Stakes:** every stake at 2% of value or more gets a call; whether its earnings are in the forecast is read from the model. **Buybacks:** year 1 is never below cash already paid; a programme is spread over its term. **Year 1:** operating income within 10% of what the 10-Q implies, or the one-off is named. **Margin path:** a final-year margin more than 1 point outside the 5-year range has a named cause. **Terminal growth:** a yearly revenue move above 25% in the history (a rebound) keeps the starting point at 2.5%. | Sravan, December 8, 2026: test more tickers, then write the new rules at once; judgment stays with each run, so the rules are starting points. From twelve live runs (UPS, CRM, DAL, ADBE, NKE, XOM). The thresholds (2%, 10%, 1 point, twice the pace, 25%) are Claude's proposal and not yet confirmed. |
| 0.27 | Second live round (v1.17) | **Ke inputs:** company EPS growth from one source order (Yahoo Finance, Zacks, Finviz) and peers chosen one way, because a different growth figure moved the forward estimate, the median and so the weights. **Stakes:** materiality (2% of value) is judged on all listed stakes together. **Later buybacks:** start from the 3-year share of net income paid out. **Guided tax:** the GAAP rate. **Sources:** named publisher and order, whatever the web tool; today's premium is read by the pull. A departure with its reason shows as a warning, not as passed. | From eighteen live runs on v1.16 (December 8-9, 2026): DAL weights 71/18 vs 43/43, NVDA stakes added in one run only, NKE and CRM guided tax read two ways, LIN used last month's premium. The half-weight rule itself (0.2b) is unchanged. Thresholds (20 points) are Claude's proposal. |
| 0.19 | What the value counts (superseded by 0.19a) | Value per share is the present value of FCFE (the cash each forecast year generates) plus the terminal value, nothing else. Cash already on the balance sheet at the valuation date and non-operating investments (e.g. FedEx's InPost stake) are not added, even above the operating cash level. | Sravan, December 4: "we only use free cash flow / net generated", as in his own models. Raised on FedEx, where the two items were ~$21 a share. |
---

## 1. Workbook layout

**Sheet order:** Cover, DCF, Ke, Revenue Model, Cost & Expenses (only when the 10-K breaks costs out), Income
Statement, Balance Sheet, Changes in Equity, Derived Cash Flow, Schedules, Comps (cross-check).
FedEx final splits Schedules into Debt schedule and CapEx sheets; either is allowed.

**Columns:** column A = line labels copied exactly from the 10-K. Years run left to right and sit in the same
columns on every sheet. 5 historical years, then 5 forecast years labeled with an E (2026E). The latest 10-Q
may appear as a display column only; it never feeds a calculation.

**Colors and formats** (v2.1 Section 6):

- Blue text: hardcoded historical values and inputs. Blue text on yellow: assumptions Sravan may change.
- Black text: formulas on the same sheet. Green text: links to another sheet.
- `$#,##0` in $ millions with units in the header; negatives in parentheses; percentages `0.0%`;
  years stored as text.
- Every hardcoded number carries a cell comment with its source ("10-K FY2025, p. 47").
- Every forecast cell is a formula. No numbers typed inside formulas.

**Each statement sheet has three blocks:** the statement, an Assumptions block below it (each line as a ratio of
its driver, historical ratios as formulas, forecast ratios as inputs with bull/base/bear rows), then a common-size
and year-over-year growth block. `scripts/build_workbook.py` is the cell-level reference.

---

## 2. The build, step by step

In review mode only: **Stop 1** comes after step 3, **Stop 2** after step 9. Order of work: rule 0.13. At each stop Claude shows a table of what it
decided, with the reason and source for each row, and waits for approval or changes.

| # | Step | Claude decides (reason + source each) | Code does | Check |
|---|---|---|---|---|
| 1 | Sources | The peer set (a reason per peer); which earnings releases, call transcripts, IR decks and guidance to read. List anything it could not find. | `pull_data.py`: SEC statement pages for 5 years, every 10-K and 10-Q detail table, XBRL facts, earnings releases, prices, the 10-year Treasury yield, 60-month betas, peer D/E and tax rates. Missing items are reported, never filled. | Every number has a source. |
| 2 | Line items | Tidies the draft: short names, which member breakdowns to keep, totals as sums. Flags segment-reporting changes (v2.1 decision 30). | `draft_model.py`: statements in the 10-K's own labels and order, history copied from the statement pages (the newest filing's presentation wins; restatements noted), totals found by arithmetic, XBRL `reported` anchors, roles. | History ties to each 10-K's figures within $2M. |
| 3 | Revenue model | The revenue template (Section 3) and the drivers. Growth % for every line and year (base case; scenarios come last). | Writes the driver rows, growth rows, reason column and the switchboard links. | Segments add up to reported revenue. |
| 4 | Costs | Cost table if disclosed; each cost line as % of its driver (v2.1 Section 5.2 driver table); which charges are one-offs (0.8). | Projects costs to net income. | Year-1 net income within 25% of the last actual, or the reason is written in the PDF. |
| 5 | Balance sheet | The driver for each line: days (DSO, DSI, payables days), % of revenue or COGS, flat, or schedule (v2.1 Section 5.3 driver table). Cash is never a ratio. | Builds the lines and the Assumptions block. | Balance check = 0 in every year. |
| 6 | Schedules | Capex % of revenue and depreciation rate; debt tranches and any new issuance; other schedules the business needs (inventory, intangibles, leases). | Builds PP&E, debt and interest. | Interest uses prior-year or average debt. |
| 7 | Equity | Buyback spend per year, DPS and its growth, SBC % of revenue. | Retained earnings, treasury stock, APIC and share count roll forward; share price grows at Ke. | Diluted shares ≥ basic. |
| 8 | Cost of equity | Peer set for comparable betas (with a reason for each peer), the forward EPS and growth source, the weights. | Computes the three Ke values and the weighted Ke. | Every input dated and cited. |
| 9 | DCF | Terminal growth and its reason. | Derived cash flow and FCFE; PV with a partial first year; Gordon terminal value; value per share; 12-month target; Ke × g sensitivity tables. | Terminal value share of total PV flagged above 75%; negative FCFE years flagged; implied P/E flagged above 40× or below 5×. |
| 10 | Cover | The rating rationale, in one line. | Price, value, 12-month target, appreciation, dividend yield, rating formula. | Flags shown. |
| 11 | Scenarios | Which drivers get a switch (rule 0.10), and bull and bear values for each, with reasons. | Bull/base/bear rows and the Cover switchboard. | Bear ≤ base ≤ bull on value per share. |
| 12 | Report | Deferred: the PDF report is built only after the Excel model is final (Sravan, December 4). | — | — |

**DCF mechanics (FedEx final, DCF sheet):**

- Time period per forecast year = MAX((fiscal year-end − valuation date) / 365, 0).
- First year: PV = FCFE × time period / (1 + Ke)^time period (only the remaining part of the year counts).
- Terminal value (rule 0.15) = terminal-year FCFE / (Ke − g), where terminal-year FCFE = (final-year FCFE − final-year
  net borrowing) × (1 + g) + final-year debt × g. PV at the final year's time period. FedEx final used the plain
  final-year FCFE × (1 + g); rule 0.15 replaces it.
- Value per share = total PV / current shares. 12-month target: the same table re-dated one year forward,
  divided by the projected share count one year out.
- Sensitivity: Ke rows ± 0.5% steps × g columns ± 0.25% steps (method notes rule 4).

**Derived cash flow (v2.1 Section 5.4):** net income + (prior − current) for each asset except cash + (current −
prior) for each liability + changes in AOCI, NCI, common stock and APIC − buybacks − dividends = net cash flow.
Closing cash = opening + net cash flow, and it feeds the balance sheet. FCFE = net cash flow + buybacks + dividends.

---

## 3. Revenue templates

Claude picks one per company and says why. Only the Revenue Model and Cost & Expenses sheets differ by template;
everything downstream is the same.

| Template | Revenue = | Reference model | Use when |
|---|---|---|---|
| Segment growth | Σ segment (or sub-segment) × (1 + growth) | Dell; GD's Marine, Combat and Technologies segments | Segments are reported, but no clean volume or price driver is disclosed. |
| Volume × price | Σ volume × price × days (or units) | FedEx: average daily packages × revenue per package × business days | The 10-K or the stat book discloses volumes and yields. |
| Deliveries × price + services | Units delivered × average price, plus services growth | GD Aerospace: Gulfstream deliveries × average price + Jet Aviation services | A manufacturer reports unit deliveries. |
| Commodity | Σ volume sold × realized price, costs = cost per unit × volume | Newmont | Miners and producers. |
| Units × share × price | Market units × share × revenue per unit, by region | GM | Autos and similar. |

**How a growth reason is written** (FedEx final, Revenue column P). One line: the number, then why.

- "base +3%/yr (bull 3–4%, bear 1–2%) — SMB and marketplace volume …"
- "~+1.5%/yr — annual price increases and fuel surcharge pass-through …"
- "−1% in 2026, then +1–2%/yr — airfreight lanes recover slowly …"

Each reason also names its source in the next column: a guidance passage, a 10-K page, or the history it extends.

---

## 4. Worked example: GD

From `GD_pitch_report_clean.docx` (March 2026), FY2025 results:

| Segment | 2025 revenue | 2025 operating margin | 2026 guidance | Template |
|---|---|---|---|---|
| Aerospace | $13.1B | 13.3% | ~$13.6B, ~14% margin | Deliveries × price + services (158 Gulfstream deliveries in 2025, 136 in 2024) |
| Marine Systems | $16.7B | 7.0% | $17.3–17.7B, ~7.3% margin | Segment growth, anchored to $64.2B estimated contract value |
| Combat Systems | $9.2B | 14.4% | ~$9.6–9.7B | Segment growth, anchored to $27.2B backlog (+60.3%) |
| Technologies | $13.5B | 9.5% | Not in the pitch report; take from the Q4 2025 release | Segment growth |

A 2026 Marine Systems row would read: growth +4.8% (base, the midpoint of $17.3–17.7B over $16.7B), bull +6.0%,
bear +3.6%, reason "management guidance range, Q4 2025 earnings release", source the release's page.

---

## 5. Checks that block delivery

From v2.1 Section 3.3 and Section 5.8, the FedEx final model and the plan's Section 2. `scripts/verify_model.py`
builds the workbook, recalculates it in LibreOffice and runs every check below; the builder's test suite (not
shipped) breaks the GD model nine ways and confirms each break is caught. A failed check stops delivery with its reason; no check is
loosened to make a ticker pass.

**Fail (blocks the model):**
- Every input has a reason and a source (rule 0.1); every cited source id is in the sources list; no number is typed
  inside a forecast formula (only unit constants such as 365 or 100).
- Every forecast cell is a formula; the switchboard is saved at base.
- No formula errors anywhere.
- Balance sheet balances in every year, history and forecast (tolerance $0.5M).
- History ties to the 10-K: each total carrying `reported` values (from SEC XBRL company facts, a second source to the
  statement pages) matches within $2M, and each `ties_to` link (cash flow net income, ending cash) matches.
- The revenue build equals income statement revenue in every year.
- Opening cash + net cash flow = closing cash = balance sheet cash = next year's opening cash; cash never negative.
- Retained earnings, treasury stock and APIC on the balance sheet equal Changes in Equity.
- Diluted shares ≥ basic shares; share count and buyback price positive.
- Ke weights follow rule 0.2 (an estimate more than 2 points from the median carries no weight).
- Terminal growth below Ke; value per share and 12-month target positive.
- Year-1 net income within 25% of the last actual, unless the net income line carries a reason (then a warning).
- Reconciliations (`ties_to`, history and forecast): debt schedule total = balance-sheet debt; PP&E rollforward =
  balance-sheet PP&E; schedule capex and depreciation = the cash flow statement; cash-flow net income and ending cash
  = the income statement and balance sheet.
- Scenarios: all-bear ≤ base ≤ all-bull on value per share and on the 12-month target; each switch alone moves value
  the right way (bull up, bear down); every scenario run balances with no errors and no negative cash.

**Warn (for review, not blocking):** terminal value above 75% of total PV; negative FCFE in any year;
implied P/E (price ÷ year-1 EPS, target ÷ year-2 EPS) outside 5–40×; value ÷ price outside 0.5–2×; terminal growth
outside 2–3%; forecast revenue growth more than 10 points from the 5-year CAGR; operating margin stepping more than
3 points in year 1; tax rate outside 10–30%; dividends above net income; year-1 FCFE outside 0.67–1.5× the last three
reported years; a cash line on the Reported Cash Flow sheet stepping more than 50% in year 1; a switch whose bull–bear
spread is under 5% of value unless it drives a largest revenue line or is a core-segment switch (rule 0.10); a
terminal year that keeps net borrowing under `as_is`, or final-year capex below depreciation (rule 0.15); stop 1 or
stop 2 not yet approved (review mode only).

---

## 6. Questions answered on December 4

| # | Question | Answer | Where it lives |
|---|---|---|---|
| Q1 | Ke weights | No fixed weights: equal weights, an out-of-proportion estimate goes to zero | Rule 0.2 |
| Q2 | Rating | No HOLD: BUY or DO NOT BUY | Rule 0.6 |
| Q3 | Replay test for Phase 2 | FedEx final, the model on hand. GD V4 becomes a second replay if the file turns up. | Plan, Phase 2 |
| Q4 | Scenario switches | Only for the drivers that matter most for this business | Rules 0.10 and 0.11 |
