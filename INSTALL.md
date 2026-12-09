# Install and run, step by step

These steps are for claude.ai in a browser or the Claude desktop app. The whole setup takes about five minutes.
Claude Code steps are at the end.

## What you need

- A Claude account. A full model takes about 100 steps, so a paid plan (Pro or above) is the practical choice.
- The file `equity-research.zip` from the top of this repository. Open it on GitHub and select **Download raw
  file**. Do not unzip it.

## 1. Turn on code execution

1. Open [Settings > Capabilities](https://claude.ai/settings/capabilities).
2. Turn on **Code execution and file creation**. In the newer settings layout it is named **Create and edit files**.

On Team and Enterprise plans an Owner controls this under Organization settings > Capabilities.

## 2. Allow the data sites (needed for any ticker other than KO, ADBE, COST, DAL, CAT)

The five tickers above run from data packs inside the skill and need no network. For every other ticker the
skill downloads filings and prices, so the code sandbox must be allowed to reach these sites.

1. Stay on [Settings > Capabilities](https://claude.ai/settings/capabilities).
2. Turn on **Allow network egress**.
3. Choose the option that lets you add specific domains (package managers plus additional domains).
4. Add each of these as its own entry, exactly as written:

| Domain | Used for |
|---|---|
| `www.sec.gov` | SEC filings and statement pages |
| `data.sec.gov` | SEC XBRL company facts |
| `fred.stlouisfed.org` | 10-year Treasury yield and the S&P 500 index |
| `api.nasdaq.com` | daily share prices |
| `query1.finance.yahoo.com` | daily share prices, fallback |
| `pages.stern.nyu.edu` | today's implied market premium (Damodaran) |
| `upload.wikimedia.org` | company logo for the Cover (optional) |

Add `www.sec.gov` and `data.sec.gov` separately. A single entry of `sec.gov` did not work in testing.

If you cannot change network settings, the skill still works: when the download fails, Claude asks you to upload
the company's 10-K `.htm` files instead.

## 3. Upload the skill

1. Open [your skills](https://claude.ai/customize/skills/yours). In the desktop app: **Customize** in the
   sidebar, then **Skills** (or **Plugins** if the sidebar shows that instead).
2. Select **Add**, then **Upload skill** (or **Upload plugin** if that is what the menu shows).
3. Drop in `equity-research.zip`. If an **Upload** button appears, select it.
4. Find **equity-research** in the list and turn it on.

## 4. Run it

1. Start a new chat.
2. In the model menu pick an **Opus** model. New chats often default to a smaller model; all testing was done on
   Opus (Claude Opus 4.8).
3. Send this message, with your own ticker:

```
Build a valuation model for KO.
```

For a first try use KO. It runs offline and finishes in about 10 to 15 minutes.

## What to expect

- Claude posts one short line at the start of each of its six steps and after each checker run, for example
  "Step 3 of 6: building revenue by segment" or "Checker: BLOCKED, 2 fixes needed in the balance sheet". A
  BLOCKED line is normal: Claude fixes the model and runs the checker again.
- A live ticker takes about 15 to 35 minutes. Leave the chat open and do not send messages while it works.
- At the end you get two files to download:
  - `TICKER model.xlsx`, the workbook. Open it in Excel. The Cover has the value range, the rating and the
    bull / base / bear switches; change a switch and the whole model recalculates.
  - `TICKER model.checks.md`, the checker report: every check passed, warned or failed, with the headline numbers.
- The run is good when the report's first lines say **PASSED** (warnings are fine and are listed for you to read).

## If something goes wrong

| What you see | What to do |
|---|---|
| Claude answers in text and never runs the skill | Check the skill is turned on, then start a new chat and type `/` and pick **equity-research** |
| "SEC blocked", HTTP 403, or Claude asks for 10-K files | A domain in step 2 is missing or misspelled. Fix it and start a new chat, or upload the 10-K `.htm` files |
| The chat stops part-way (limit reached, timeout) | When you can send again, write: `Continue the model from where it stopped.` The scripts resume from saved files |
| The report says UNVERIFIED | The sandbox had no LibreOffice, so Excel formulas were not recalculated there. Open the workbook in Excel to recalculate |
| A bank, insurer or REIT | Not supported. The skill says so and stops |

## Claude Code

1. Unzip `equity-research.zip` into `~/.claude/skills/`, so that this file exists:
   `~/.claude/skills/equity-research/SKILL.md`.
2. Install the two Python packages: `pip install pyyaml openpyxl`. Install LibreOffice if you want the workbook
   recalculated and fully checked.
3. Start `claude` in any folder and ask: `Build a valuation model for KO.`

## Privacy

The scripts contact only the sites in the table above. Requests to SEC carry the project's contact address in
the User-Agent, as SEC requires; set your own with the `SEC_USER_AGENT` environment variable if you prefer.
Nothing about you or your files is sent anywhere.
