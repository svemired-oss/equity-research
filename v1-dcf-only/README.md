# v1: the DCF only (version 1.24)

`equity-research-v1.24.zip` is version 1.24 of the skill exactly as it was released on 14 December 2026. It is
the DCF model on its own, before the charts and analysis grew into a full research file. For everything, use v2:
[`equity-research.zip`](../equity-research.zip) at the top of this repository (version 2.5.3).

## What v1 builds

One Excel workbook with 13 sheets: Cover, DCF, Ke, Revenue Model, Income Statement, Balance Sheet, Changes in
Equity, Derived Cash Flow, Reported Cash Flow, Schedules, Beta Data, Charts, Sources. Plus the checker report
(`model.checks.md`) and the evidence bundle (`model.evidence.zip`).

- **Method:** the same FCFE DCF from the balance sheet, segment revenue build and CAPM cost of equity from three
  betas as v2.
- **Forecast:** five years (six when the valuation date falls late in the fiscal year); the terminal value
  starts from the final year's net income and a cited return on new equity.
- **Rating:** three labels. BUY or DO NOT BUY when both market premiums agree, and BUY ONLY AT TODAY'S PREMIUM
  when only the lower cost of equity clears.
- **Tests:** 51 tests on frozen inputs passed at release. Its live record is version 1.23's (Deere, McDonald's,
  Nvidia, Exxon), since 1.24 only moved the Charts sheet to the end.

## What v2 adds

Six more sheets (Scenarios with Price Implied, Returns and Earnings Quality, and a four-sheet risk profile), a
Start here guide on the Cover, seven forecast years with the terminal year as a column in the Derived Cash Flow,
a two-label rating (BUY when the 12-month appreciation plus the dividend yield reaches the cost of equity used),
and every fix and check from versions 2.1 to 2.5.3. Faults found in live runs after 1.24 are fixed in v2 only;
they are listed in [CHANGELOG.md](../CHANGELOG.md).

## Install

The same four steps as v2 ([README](../README.md#get-started-in-2-minutes)), with this zip in step 1. Both
versions are named `equity-research`, so turn the other one off or remove it first. To use it with ChatGPT, see
[CHATGPT.md](../CHATGPT.md).
