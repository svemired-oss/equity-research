# equity-research: an AI equity analyst you can audit

A Claude skill that turns a ticker into an editable Excel valuation model: segment revenue build, three linked
statements, a CAPM cost of equity from three betas, an FCFE DCF, a value range and a rating
(BUY / DO NOT BUY / BUY ONLY AT TODAY'S PREMIUM). It works on U.S.-listed, non-financial companies and pulls its
history from live SEC filings.

Built by Sravan Vemireddy. Current version: 1.18 (December 2026).

> Not investment advice. This is a research and teaching project. The values are the output of a method with
> stated assumptions, not predictions of price.

![A tour of a finished Home Depot workbook: Cover, Revenue Model, Income Statement, Balance Sheet, Derived Cash Flow, Sources](docs/img/workbook-tour.gif)

**See a finished model before installing anything.** These are unedited outputs of live runs, each with its
checker report:

| Company | Value per share | Price | Rating | Workbook | Checker report |
|---|---|---|---|---|---|
| Home Depot | $199.61 | $352.20 | DO NOT BUY | [HD model.xlsx](examples/HD%20model.xlsx) | [report](examples/HD%20model.checks.md) |
| Delta Air Lines | $92.86 | $80.61 | BUY | [DAL model.xlsx](examples/DAL%20model.xlsx) | [report](examples/DAL%20model.checks.md) |
| Johnson & Johnson | $257.97 | $267.91 | BUY ONLY AT TODAY'S PREMIUM | [JNJ model.xlsx](examples/JNJ%20model.xlsx) | [report](examples/JNJ%20model.checks.md) |
| Deere | $288.91 | $652.69 | DO NOT BUY | [DE model.xlsx](examples/DE%20model.xlsx) | [report](examples/DE%20model.checks.md) |

## Why this one is different

Getting an AI to produce a DCF is easy. Getting one you can trust is the work. This project treats the model
like software under test.

| | |
|---|---|
| **Claude decides, code calculates, the checker blocks** | Claude never types into the workbook. It writes one model file holding every forecast call. Scripts copy history from the filings, build the workbook and check it. A model whose statements do not tie is blocked, not delivered. |
| **Every input has a reason and a source** | Each forecast assumption carries a written reason and a cited source on the Sources sheet. History is copied from SEC XBRL, never retyped. A finished workbook has about 2,000 live formulas and no numbers hidden inside them. |
| **Tested for repeatability** | 78 logged live runs on 19 companies. Each build is run twice per ticker and the two values compared. In the two latest rounds, 13 of 16 pairs landed within 10% of each other. See [TESTING.md](TESTING.md). |
| **Benchmarked against hand-built models** | The method follows a professor's Apple model and two hand-built models (General Dynamics, FedEx). On Apple, the skill and the professor's model reach the same rating with a cost of equity within one point. The General Dynamics example rebuilds to the same value on every release. |
| **Honest about what a DCF can and cannot say** | Most large caps value below their market price here. Instead of tuning inputs to match prices, the project traced why. See [docs/why-values-sit-below-price.md](docs/why-values-sit-below-price.md). |

## What you get

One `.xlsx` workbook in the company's own colours, with these sheets: Cover, DCF, Ke, Revenue Model, Income
Statement, Balance Sheet, Changes in Equity, Derived Cash Flow, Reported Cash Flow, Schedules, Beta Data, Sources.
The Cover carries bull / base / bear switches that drive the whole model, the value at two market premiums, and
the rating. A checker report (`model.checks.md`) comes with it and lists every check passed, warned or failed.

## Try it (4 steps, about 2 minutes)

1. **Download** [equity-research.zip](https://github.com/svemired-oss/equity-research/raw/main/equity-research.zip). Do not unzip it.
2. **Add the skill.** Open [claude.ai/customize/skills](https://claude.ai/customize/skills/yours), select **Add** > **Upload skill**, drop in the zip and turn it on.
3. **Let Claude go online.** Open [Settings > Capabilities](https://claude.ai/settings/capabilities), turn on **Use the internet while making files**, then select **Manage** beside **Allowed websites** and choose **Any website**. This is how it reads SEC filings and share prices.
4. **Ask.** Start a new chat, pick an **Opus** model, and send:

```
Build a valuation model for Home Depot.
```

Use any U.S.-listed company that is not a bank, insurer or REIT. In 15 to 35 minutes you get an Excel workbook
and a checker report to download. Claude posts a one-line update at each step while it works.

The setting in step 3:

![Settings > Capabilities: Create and edit files, Use the internet while making files, Allowed websites](docs/img/settings.png)

Missed step 3? Nothing breaks. The skill notices, tells you which switch to turn on, and picks up from there.
Troubleshooting and Claude Code setup are in [INSTALL.md](INSTALL.md); you should not need it.

## How it works

1. **Get the data.** Filings, XBRL facts, prices, the Treasury yield and peer betas (`pull_data.py`).
2. **Draft.** Five years of history are copied into a model file, with starting points computed from the filings
   so every run begins in the same place (`draft_model.py`, `rules.py`).
3. **Revenue build.** Claude projects each reportable segment from its drivers (volume x price where the company
   reports them), with reasons and sources.
4. **Everything else.** Margins, capex, working capital, debt, buybacks, cost of equity, terminal value.
5. **Scenarios and the final check.** The workbook is built, recalculated and checked (`verify_model.py`).
6. **Deliver.** Workbook plus checker report.

The method's decisions are written down as numbered rules in
[the method file](plugin/skills/equity-research/references/gd-v4-method.md).

## Known limitations

- U.S. non-financial companies only. Banks, insurers and REITs need a different model.
- Two runs of the same ticker can differ where growth is a judgment call. NVDA and MCD repeat runs were about 15% apart.
- The main value uses a 6.5% historical market premium, which is conservative. The Cover also shows the value at
  today's implied premium.
- Unusual filings still trip the draft on some companies (for example share counts in the wrong unit, or
  subtotals built from the wrong lines on MCD, PG and DE). The checker flags these and Claude repairs them in the
  run, which costs time. The list is in [TESTING.md](TESTING.md).
- No track record against later prices. Nothing here claims the targets are predictive.

## Repository layout

```
equity-research.zip  the skill, ready to upload to claude.ai
INSTALL.md           step-by-step install and run instructions
plugin/              the skill packaged as a Claude plugin (skill in plugin/skills/equity-research/)
TESTING.md           the live test record
CHANGELOG.md         what each version changed and why
docs/                write-ups: the valuation gap, the Apple benchmark
examples/            four finished workbooks from live runs, with their checker reports
```

## License

MIT. See [LICENSE](LICENSE).
