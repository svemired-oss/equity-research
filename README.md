# AI Equity Research & Valuation

From SEC filings to an editable, 19-sheet Excel research model: an FCFE valuation, scenario analysis, earnings
quality, a risk profile and automated checks that block a model whose statements do not tie. You type a company
name; Claude does the rest in about half an hour.

Built by Sravan Vemireddy.

![A tour of the workbook, on the bundled General Dynamics example: Cover, Charts, Scenarios, Risk Summary, Earnings Quality, DCF, Sources](docs/img/workbook-tour.gif)

**[Download the example workbook (Excel)](https://github.com/svemired-oss/equity-research/raw/main/examples/GD%20model.xlsx)** · [its checker report](examples/GD%20model.checks.md) · [more examples](#see-a-finished-model)

## Get started in 2 minutes

1. **Download** [equity-research.zip](https://github.com/svemired-oss/equity-research/raw/main/equity-research.zip). Do not unzip it.
2. **Add the skill.** Open [claude.ai/customize/skills](https://claude.ai/customize/skills/yours), select **Add** > **Upload skill**, drop in the zip and turn it on.
3. **Let Claude go online.** Open [Settings > Capabilities](https://claude.ai/settings/capabilities), turn on **Use the internet while making files**, then select **Manage** beside **Allowed websites** and choose **Any website**. This is how it reads SEC filings and share prices.
4. **Ask.** Start a new chat, pick an **Opus** model, and send:

```
Build a valuation model for Home Depot.
```

Use any U.S.-listed company that is not a bank, insurer or REIT. In 15 to 35 minutes you get an Excel workbook
and a checker report to download. Claude posts a one-line update at each step while it works.

Missed step 3? Nothing breaks. The skill tells you which switch to turn on and picks up from there.

<details>
<summary>Show me the setting in step 3</summary>

![Settings > Capabilities: Create and edit files, Use the internet while making files, Allowed websites](docs/img/settings.png)

Troubleshooting and Claude Code setup are in [INSTALL.md](INSTALL.md); you should not need it.

</details>

## Pick a version

| | v1: DCF only | v2: everything (recommended) |
|---|---|---|
| Version | 1.24 (14 Dec 2026) | 2.5.3 (16 Dec 2026) |
| Workbook | 13 sheets: the DCF model, its charts and sources | 19 sheets: the same DCF model plus scenarios, returns, earnings quality and a risk profile |
| Forecast | 5 years (6 when the valuation date is late in the fiscal year) | 7 years, the terminal year a column of the Derived Cash Flow |
| Rating | BUY / DO NOT BUY / BUY ONLY AT TODAY'S PREMIUM | BUY / DO NOT BUY |
| Fixes and checks | as of 14 Dec 2026 | every fix since, from live runs and outside reviews |
| Download | [equity-research-v1.24.zip](https://github.com/svemired-oss/equity-research/raw/main/v1-dcf-only/equity-research-v1.24.zip) | [equity-research.zip](https://github.com/svemired-oss/equity-research/raw/main/equity-research.zip) |

Both install the same way (see [Get started](#get-started-in-2-minutes)) and are also on the
[Releases page](https://github.com/svemired-oss/equity-research/releases). Both are named `equity-research`,
so have only one turned on at a time. More on v1: [v1-dcf-only/README.md](v1-dcf-only/README.md).

**Using ChatGPT?** Experimental: the skill runs there too, but it has not been through the live testing the Claude route has. The steps and limits are in [CHATGPT.md](CHATGPT.md).

## See a finished model

Open one before installing anything. Each workbook comes with its checker report.

| Company | Built by | Value per share | Price | Rating | Workbook | Checker report |
|---|---|---|---|---|---|---|
| General Dynamics | v2.5.3 (current), the skill's bundled example | $382.57 | $374.17 | BUY | [GD model.xlsx](examples/GD%20model.xlsx) | [report](examples/GD%20model.checks.md) |

The General Dynamics file shows all 19 sheets. It is rebuilt from frozen inputs on every release and must return
the same value each time; it is not a live run. As the frozen benchmark it keeps six forecast years, so every
release is compared on the same footing; live runs on v2 forecast seven.

The latest live runs on claude.ai (version 2.5.2, 16 December 2026), all passed by the checker:

| Company | Value per share | Price | Rating |
|---|---|---|---|
| Delta Air Lines | $85.12 | $80.37 | BUY |
| Salesforce | $133.69 | $161.10 | DO NOT BUY |
| Home Depot | $178.73 | $330.34 | DO NOT BUY |

<details>
<summary>Four older workbooks from live runs (versions 1.16 and 1.17)</summary>

| Company | Value per share | Price | Rating | Workbook | Checker report |
|---|---|---|---|---|---|
| Home Depot | $199.61 | $352.20 | DO NOT BUY | [HD model.xlsx](examples/HD%20model.xlsx) | [report](examples/HD%20model.checks.md) |
| Delta Air Lines | $92.86 | $80.61 | BUY | [DAL model.xlsx](examples/DAL%20model.xlsx) | [report](examples/DAL%20model.checks.md) |
| Johnson & Johnson | $257.97 | $267.91 | BUY ONLY AT TODAY'S PREMIUM | [JNJ model.xlsx](examples/JNJ%20model.xlsx) | [report](examples/JNJ%20model.checks.md) |
| Deere | $288.91 | $652.69 | DO NOT BUY | [DE model.xlsx](examples/DE%20model.xlsx) | [report](examples/DE%20model.checks.md) |

These four were built by versions 1.16 and 1.17 and have 12 sheets, with no charts, analysis or risk sheets. An
outside review of version 1.18 then found faults that version 1.21 corrects, the largest being how forecast years
were dated for a company whose year does not end on December 31. What that changes in each file is set out in
[examples/README.md](examples/README.md); the ratings are unaffected. Since version 2.5 the rating has two labels
only, so the J&J example's third label is no longer given.

</details>

> Not investment advice. This is a research and teaching project. The values are the output of a method with
> stated assumptions, not predictions of price.

## Why this one is different

Getting an AI to produce a DCF is easy. Getting one you can trust is the work. This project treats the model
like software under test.

| | |
|---|---|
| **Claude decides, code calculates, the checker blocks** | Claude never types into the workbook. It writes one model file holding every forecast call. Scripts copy history from the filings, build the workbook and check it. A model whose statements do not tie is blocked, not delivered. |
| **Every input has a reason and a source** | Each forecast assumption carries a written reason and a cited source on the Sources sheet. History is copied from SEC XBRL, never retyped. A finished workbook has about 5,000 live formulas (5,108 and 20 charts in the General Dynamics example; about 2,000 in the DCF-only v1) and no numbers hidden inside them. |
| **Tested for repeatability** | 101 logged live runs on 22 companies. In the two full rounds (versions 1.16 and 1.17), each company was run twice: 13 of 16 pairs landed within 10% of each other and 12 of 16 reached the same rating. The 23 runs since (versions 1.22 to 2.5.2) were single runs; three same-day Stryker runs on 2.5 came within 3.5%. Offline, 75 tests on frozen inputs run from one command, and 24 more recalculate the workbook with a second. See [TESTING.md](TESTING.md). |
| **Benchmarked against hand-built models** | The method follows a professor's Apple model and two hand-built models (General Dynamics, FedEx). On Apple, the skill and the professor's model reach the same rating with a cost of equity within one point. The General Dynamics example rebuilds to the same value on every release. |
| **Reviewed from outside** | An independent review of version 1.18 found faults in how forecast years were dated, how debt was reconciled and what the checker let through. Each was reproduced and fixed at the cause in 1.21, with a test the earlier version fails. The method itself was left as it was. |
| **Honest about what a DCF can and cannot say** | Most large caps value below their market price here. Instead of tuning inputs to match prices, the project traced why. See [docs/why-values-sit-below-price.md](docs/why-values-sit-below-price.md). |

## What's in the workbook

One `.xlsx` workbook, its Cover in the company's own colours, with these 19 sheets: Cover, DCF, Ke, Revenue Model, Income
Statement, Balance Sheet, Schedules, Changes in Equity, Derived Cash Flow, Reported Cash Flow, Beta Data, Charts,
Scenarios (Price Implied below it), Returns and Quality, Risk Summary, Risk Register, Credit and Market, Stress
Tests, Sources. The tabs come in three fixed colours: navy for the model, blue for the charts and analysis, purple for the risk profile. The Cover
carries bull / base / bear switches that drive the whole model, the value at two market premiums, and the rating.
It ends with a **Start here** guide (version 2.3): one line per sheet on the question it answers, in three reading
levels (the answer on the Cover, the case in five sheets, the backup), and every name is a link to its sheet.
Since version 2.4 every sheet but the Cover keeps its titles in view as you scroll, no text is cut off, figures
follow one rule (millions without decimals, per-share figures, ratios and percentages with them, negatives in
brackets), and each analysis part opens with a line on how to read it. A checker report (`model.checks.md`) comes with it and lists every check passed, warned
or failed, and an evidence bundle (`model.evidence.zip`) holds the inputs and decisions so the workbook can be
rebuilt.

![The Start here guide at the foot of the Cover in the bundled General Dynamics example: every sheet in three reading levels, each name a link to its sheet](docs/img/start-here.png)

<details>
<summary>The charts</summary>

In v2, the Charts sheet comes just before Scenarios. In v1.24, it comes just before Sources.
The Cover shows the range of value against the price, both
sensitivity grids on the DCF sheet are shaded against the price, and the Charts sheet shows where the value comes
from, what moves it most, FCFE history against the forecast, the bridge from net income to FCFE, revenue by line,
debt and cash, how the cost of equity is built, and each scenario driver's history with its bull, base and bear
paths. They are ordinary Excel charts that read the model's own cells, so they redraw when an assumption changes.

![The first page of the Charts sheet in the bundled General Dynamics example: where the value comes from, what moves the value most, FCFE history against the forecast, and the bridge from net income to FCFE](docs/img/charts.png)

</details>

<details>
<summary>The four analysis parts: Scenarios, Price Implied, Returns, Earnings Quality</summary>

From version 2.2 four analysis parts follow the charts, each answering one question about the valuation (since
version 2.3 they sit on two sheets: Price Implied below the Scenarios, Earnings Quality below Returns on Returns
and Quality):

- **Scenarios.** How much rests on the base case? Bear, base and bull values with a probability for each, the
  probability-weighted value against the price, the gain for each dollar of loss, and the bear probability at which
  the weighted value would only just equal the price. The probabilities are three input cells: type your own and
  every weighted figure follows.
- **Price Implied.** What would I have to believe to pay today's price? The valuation turned round: the terminal
  growth and the cost of equity the price would need, solved in the sheet's own cells, with earnings multiples at
  the price and at the model's value and the exit multiple the terminal value stands for.
- **Returns.** What does the company earn on its capital? Margins, return on equity and on invested capital against
  the cost of equity, what drives the return, where the earnings go, and the return the terminal value assumes
  against the company's own record.
- **Earnings Quality.** Do the earnings turn into cash? Ten tests (cash conversion, accruals, receivables and
  inventories against sales, share-based pay, dilution, reinvestment, and the forecast against the record), each
  rated Clear, Watch or Flag from thresholds printed on the sheet, with the yearly figures behind them.

These sheets report and decide nothing: no cell of the model reads them, so the value and the rating are the same
with and without them. How likely the three cases are is the run's stated judgment, with its reason beside it;
everything else is a formula over the model's own cells.

![The Scenarios sheet in the bundled General Dynamics example: bear, base and bull values, a probability for each, the probability-weighted value against the price, and what each case looks like](docs/img/scenarios.png)

</details>

<details>
<summary>The risk profile</summary>

From version 2.1 the workbook ends with a risk profile in five parts, the kind of file a risk assessor would keep
on the company (since version 2.3 on four sheets: Market Risk sits below Credit and Liquidity on Credit and
Market):

- **Risk Summary.** An overall rating and eight areas rated Low, Moderate, Elevated or High, a map of the risks by
  likelihood and impact, the top five with the warning sign to watch for each, and the stress tests in one view.
- **Risk Register.** Each risk read in the 10-K's risk factors, with its source, how likely it is and why, the
  model driver it would hit, and what it would cost in dollars a share when that driver goes to its bear case.
- **Credit and Liquidity.** Leverage, interest cover and liquidity for every history and forecast year, the
  agencies' credit ratings, the debt maturity ladder, and cash and undrawn credit lines against the debt due next.
- **Market Risk.** Five years of price behaviour for the company, the S&P 500 and each peer (volatility, the worst
  month, the largest fall from a peak), what a higher cost of equity does to the value, and the exposures the
  company itself reports.
- **Stress Tests.** The value per share with every driver at its bear case, each driver alone, the cost of equity
  a point higher, growth half a point lower, and all of it together.

The risk profile reports and decides nothing. No cell of the model reads it, so the value, the cost of equity and
the rating are the same with and without it; beta already prices market risk inside the cost of equity. Every
rating comes from thresholds fixed in the code and printed on the sheet, so two runs that record the same facts
rate alike. How likely a risk is remains the run's stated judgment, with its reason beside it.

![The Risk Summary sheet in the bundled General Dynamics example: an overall rating, eight areas rated from Low to High, and the map of register risks by likelihood and impact](docs/img/risk-summary.png)

</details>

## How it works

1. **Get the data.** Filings, XBRL facts, prices, the Treasury yield and peer betas (`pull_data.py`).
2. **Draft.** Five years of history are copied into a model file, with starting points computed from the filings
   so every run begins in the same place (`draft_model.py`, `rules.py`).
3. **Revenue build.** Claude projects each reportable segment from its drivers (volume x price where the company
   reports them), with reasons and sources.
4. **Everything else.** Margins, capex, working capital, debt, buybacks, cost of equity, terminal value.
5. **Scenarios, the risk profile and the final check.** Claude reads the 10-K's risk factors, writes the register
   and says how likely the bear, base and bull cases are; the workbook is built, recalculated, stress-tested and
   checked (`verify_model.py`, `analysis.py`, `risk.py`).
6. **Deliver.** Workbook, checker report and evidence bundle.

The method's decisions are written down as numbered rules in
[the method file](plugin/skills/equity-research/references/gd-v4-method.md).

## Known limitations

- U.S. non-financial companies only. Banks, insurers and REITs need a different model.
- Two runs of the same ticker can differ where growth is a judgment call. NVDA and MCD repeat runs were about 15% apart.
- The main value uses a 6.5% historical market premium, which is conservative. The Cover also shows the value at
  today's implied premium.
- No track record against later prices. Nothing here claims the targets are predictive.

<details>
<summary>More limitations: draft faults, what each version was tested on, the report sheets</summary>

- Unusual filings can still trip the draft. The checker flags these and Claude repairs them in the run, which
  costs time. Versions 1.19, 1.20 and 1.23 fixed the ones found on McDonald's, Procter & Gamble, Deere and Exxon,
  each with a test on the company's own SEC data ([tests/](tests/)); what is still open is in
  [TESTING.md](TESTING.md).
- Versions 1.22 and 1.23 have had single live runs, not a full round: McDonald's and Deere on 1.22; Deere,
  McDonald's, Nvidia and Exxon on 1.23; McDonald's, Adobe and Deere on 2.2; Union Pacific, Stryker and Philip Morris on 2.3
  ([TESTING.md](TESTING.md)). Stryker and Philip Morris on 2.4; Stryker three times on 2.5; Delta, Salesforce and
  Home Depot on 2.5.1 and again on 2.5.2. Versions 1.24, 2.1, 2.4.1 and 2.5.3 have been tested on frozen inputs
  and saved SEC filings, not yet in a live run. The four older example workbooks predate versions 1.21 to 2.5.3 and have no Charts
  sheet, no analysis sheets and no risk sheets.
- On the Scenarios sheet the probabilities are a judgment, and the bear and bull values are written when the model
  is checked: change an assumption in Excel and the sheet says they are out of date. The Earnings Quality
  thresholds are the same for every industry, so a flag is a place to look in the filings, not a finding.
- In the risk profile, how likely each risk is rests on the run's judgment, and a risk the model has no driver for
  (a lawsuit, a cyber attack) carries an impact the run estimates. For a company with a finance arm the credit
  ratios count every borrowing, the finance arm's included, and the sheet says so.

</details>

## Repository layout

```
equity-research.zip  v2, the skill (2.5.3), ready to upload to claude.ai
v1-dcf-only/         v1, the DCF-only skill (1.24) as released, with its own README
CHATGPT.md           how to use the skill with ChatGPT, step by step (experimental)
INSTALL.md           step-by-step install and run instructions
plugin/              the skill packaged as a Claude plugin (skill in plugin/skills/equity-research/)
TESTING.md           the live test record
CHANGELOG.md         what each version changed and why
docs/                write-ups: the valuation gap, the Apple benchmark
examples/            finished workbooks with their checker reports: the current General Dynamics example and four older live runs
tests/               99 tests on frozen inputs and saved SEC pages: 75 with python3 tests/run_tests.py, 24 more with --recalc
```

## License

MIT. See [LICENSE](LICENSE).
