# equity-research (Claude skill)

Builds an equity research valuation model for a U.S.-listed, non-financial company as an editable Excel workbook.
The workbook has a segment revenue build, three statements that balance, a derived cash flow, a CAPM cost of equity
from three betas, and an FCFE DCF with a 12-month price target. It ends in a BUY / DO NOT BUY rating, with
bull/base/bear switches, a sheet of charts, four analysis sheets (scenarios weighted by probability, what the price
implies, returns, earnings quality) and a risk profile on five sheets (risk summary, risk register, credit and
liquidity, market risk, stress tests). The analysis and risk sheets report on the company and change no number of
the valuation.
Claude makes the forecast calls, each with a written reason and a source. The scripts copy
history from SEC filings, build the workbook and check it; a model that does not tie is blocked.

`SKILL.md` is what Claude follows. `references/gd-v4-method.md` is the method.

## What it runs

| Script | Does | Network |
|---|---|---|
| `scripts/pull_data.py` | Step 1. Copies a demo pack (KO, ADBE, COST, DAL, CAT), or pulls filings, XBRL facts, prices, the 10-year Treasury yield and betas. Resumable: rerun on `NOT DONE`. | Only for live pulls |
| `scripts/ingest_10k.py` | Step 1, fallback. Reads 10-K `.htm` files (inline XBRL) the user uploads | None |
| `scripts/draft_model.py` | Step 2. Writes the model file with five years of history copied from the filings | None |
| `scripts/build_workbook.py` | Builds the Excel workbook from the model file | None |
| `scripts/verify_model.py` | Builds, recalculates (LibreOffice) and checks the model; without LibreOffice, Python tie-outs and an UNVERIFIED label. Resumable. | None |
| `scripts/charts.py`, `scripts/analysis.py`, `scripts/risk.py` | Called by the builder: the Charts sheet, the four analysis sheets and the five risk sheets, all from the model's own cells | None |
| `scripts/risk_text.py` | Called by the pull: saves the latest 10-K's risk factors (Item 1A), market risk (Item 7A) and legal proceedings (Item 3) as text for Claude to read | None of its own |
| `scripts/next_step.py` | Reads a run folder and prints the next command | None |
| `scripts/runlog.py` | Shared helper: each script appends its run time to `runs/TICKER/run_log.jsonl` | None |

The scripts need Python (tested on 3.12 and 3.14) with `pyyaml` and `openpyxl`. Recalculation uses LibreOffice (`soffice`) when it
is installed.

## What it contacts

Only `pull_data.py` uses the network, and only on a live pull (a ticker without a demo pack). It contacts:

- **SEC EDGAR** (`www.sec.gov`, `data.sec.gov`): filings, statement pages, the latest 10-K's main document
  (for its risk sections), XBRL company facts. Sent with the
  project's contact as the User-Agent (automatedcfproject@gmail.com, as SEC requires a name and email), or
  one you set with `--user-agent` or `SEC_USER_AGENT`.
- **Price sites:** Nasdaq (`api.nasdaq.com`), with Yahoo Finance (`query1.finance.yahoo.com`) as the fallback
  when Nasdaq refuses. Daily closes for the company and its peers.
- **FRED** (`fred.stlouisfed.org`): the 10-year Treasury yield and the S&P 500 index, for the risk-free rate and
  the betas.

The scripts send no other data anywhere. Nothing about you or your files is sent, except the User-Agent
for SEC. If web search is enabled, Claude may also read public pages on its own (earnings call transcripts,
consensus estimates), and it cites each one it uses. Demo-pack runs and 10-K uploads need no network at all.

## Install

**claude.ai** (Free, Pro, Max, Team or Enterprise):

1. Settings > Capabilities: turn on code execution ("Code execution and file creation", or "Create and edit
   files" in the newer layout).
2. Customize > Skills: upload `equity-research.zip` and switch it on.
3. Ask for "a valuation model for KO". KO, ADBE, COST, DAL and CAT run offline from the bundled demo packs.

Any other ticker needs the sandbox to reach `www.sec.gov`, `data.sec.gov`, `fred.stlouisfed.org`, `api.nasdaq.com`
and `query1.finance.yahoo.com`. Add them to the allowed domains in your code-execution network settings, or upload
the 10-K `.htm` files when Claude asks for them.

**Claude Code:** unzip into `~/.claude/skills/`, so the file sits at `~/.claude/skills/equity-research/SKILL.md`.
Skills you switched on in claude.ai also load in Claude Code when you sign in with the same account.

**Cost:** a run uses your own Claude plan. A full model took about 100 steps in test runs, so it runs best on Pro
or Max.
