# Examples

`GD model.xlsx` is the skill's bundled General Dynamics example built by the current version (2.5.3): all 19
sheets, $382.57 against a price of $374.17, BUY, passed with 7 warnings. It is rebuilt from frozen inputs on every
release, with the checker's own report beside it; it is not a live run. As the frozen benchmark it keeps six
forecast years, so every release is compared on the same footing; live runs on version 2 forecast seven.

The other four are finished workbooks from older live runs on claude.ai, unedited, each with its checker report.

| File | Company | Skill version | Result as published |
|---|---|---|---|
| `HD model.xlsx` | Home Depot | 1.16 | $199.61 against a price of $352.20, DO NOT BUY, passed with 2 warnings |
| `DAL model.xlsx` | Delta Air Lines | 1.17 | $92.86 against $80.61, BUY, passed with 7 warnings |
| `JNJ model.xlsx` | Johnson & Johnson | 1.16 | $257.97 against $267.91, BUY ONLY AT TODAY'S PREMIUM, passed with 4 warnings |
| `DE model.xlsx` | Deere | 1.17 | $288.91 against $652.69, DO NOT BUY, passed with 6 warnings |

Open a workbook in Excel and change a scenario switch on the Cover (1 bull, 2 base, 3 bear) to see the whole
model recalculate. Prices and values are as of the run date (December 2026) and are not investment advice.

## What these files are, and are not

- The workbooks are the files the runs produced. The checker reports are **transcribed summaries** of what each
  run reported, not the checker's original output.
- The data, decisions and model file behind each workbook stayed in the chat that made it, so these four
  **cannot be rebuilt** from frozen inputs. From version 1.21 every run writes an evidence bundle
  (`TICKER model.evidence.zip`: the data as pulled, the decisions, the model file, the checker's own report and
  the build version) so that later examples can be.
- They were built before an outside review of version 1.18 found faults that version 1.21 corrects. The faults
  are in these files:

| Workbook | Fault | Size, measured on the published file |
|---|---|---|
| Home Depot | Forecast years dated one year early (a January year end) | Value $199.61 would be $181.84, target $205.41 would be $187.25 |
| Johnson & Johnson | Forecast years dated one year early (a 52/53-week year ending near January 1) | Value $257.97 would be $242.77, target $265.37 would be $249.75 |
| Johnson & Johnson | "FCFE as reported" left dividends in | The forecast's first year is 1.25x the three-year history, not the 3.61x its report shows. The value is not affected |
| Deere | A year that had partly passed was counted in full | Value $288.91 would be $286.70, target $294.75 would be $292.13 |
| Deere | Two borrowing lines grew with sales while the lending they fund was held flat | Value would be $261.57 on that change alone; the interest line shown is also wrong, with no effect on the value |
| Delta | None found | Unchanged |

The ratings do not change on the date corrections. These figures change one thing at a time in the published
file (`tests/published_timing.py`, `tests/deere_debt_diagnostic.py`); they are not new valuations. The four will
be replaced by runs on the current version.

To produce a workbook yourself, follow the four steps in the main README.
