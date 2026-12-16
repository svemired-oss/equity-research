# Equity Research DCF

Give Claude the name of a U.S.-listed company and get back an editable Excel valuation model you can audit: a
segment revenue build, three linked financial statements, a cost of equity from three betas, an FCFE discounted
cash flow, a value range and a rating (BUY or DO NOT BUY), its own charts, four
analysis sheets (scenarios weighted by probability, what the price implies, returns, earnings quality) and a risk
profile in five sheets. The analysis and risk sheets report on the company and change no number of the valuation.
Every forecast input
carries a written reason and a cited source, and a checker blocks any model whose statements do not tie.

It does not cover banks, insurers or REITs. It is a research and teaching tool, not investment advice.

## How to use it

1. Add the plugin and make sure **Create and edit files** is on in Settings > Capabilities.
2. In the same place, turn on **Use the internet while making files** and set **Allowed websites** to
   **Any website**, so Claude can read SEC filings and share prices.
3. Start a chat, pick an Opus model, and ask:

```
Build a valuation model for Home Depot.
```

A run takes 15 to 35 minutes. You get an Excel workbook and a checker report to download.

## What it runs

The skill runs Python scripts in Claude's code sandbox. They download public data, write a model file, build the
workbook with openpyxl, recalculate it with LibreOffice when available, and check it. All source is plain,
readable Python in `skills/equity-research/scripts/`.

## What data it sends

The scripts make read-only requests to public data sites, and only for the company you ask about and its peers:

- SEC EDGAR (`www.sec.gov`, `data.sec.gov`): filings and reported financial data. SEC requires a contact in the
  User-Agent header; the scripts send the project's own contact address, not yours.
- FRED (`fred.stlouisfed.org`): the 10-year Treasury yield and the S&P 500 index.
- U.S. Treasury (`home.treasury.gov`): the 10-year yield, only when FRED does not answer.
- Nasdaq (`api.nasdaq.com`) and Yahoo Finance (`query1.finance.yahoo.com`): daily share prices.
- NYU Stern (`pages.stern.nyu.edu`): the current implied equity risk premium.
- Wikimedia (`upload.wikimedia.org`): the company logo for the Cover sheet.

Nothing about you, your account or your files is sent anywhere. The plugin stores no data outside the chat's own
sandbox, uses no API keys and has no connectors or hooks. If web search is on, Claude may also read public pages
such as earnings releases, and it cites each one it uses.

## More

Test record, method and examples: https://github.com/svemired-oss/equity-research
