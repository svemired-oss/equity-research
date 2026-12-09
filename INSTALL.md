# Install and run

## Quick start (3 steps, about 2 minutes)

1. **Download** `equity-research.zip` from the top of this repository (open it on GitHub, select **Download raw
   file**). Do not unzip it.
2. **Upload it** at [claude.ai/customize/skills](https://claude.ai/customize/skills/yours): select **Add**, then
   **Upload skill**, drop in the zip, and turn **equity-research** on.
3. **Ask.** Start a new chat, pick an **Opus** model in the model menu, and send:

```
Build a valuation model for KO.
```

That is all. KO, ADBE, COST, DAL and CAT work straight away because their data ships inside the skill. KO takes
about 10 to 15 minutes.

If Claude says it cannot use the skill, open [Settings > Capabilities](https://claude.ai/settings/capabilities)
and turn on **Create and edit files** (older layouts call it **Code execution and file creation**). Skills need
it on.

## Any other ticker (one setting, once)

For other companies the skill downloads filings and prices, so Claude needs internet access while it works.

1. Open [Settings > Capabilities](https://claude.ai/settings/capabilities).
2. Turn on **Use the internet while making files**.
3. Under it, set **Allowed websites** to **Any website**.

That is the whole setup. Older layouts call the switch **Allow network egress** and the choice **All domains**.
With **Any website**, code Claude runs can reach any site, so use the narrow list below if you would rather limit it.

**Prefer to keep it narrow?** Instead of **Any website**, choose the option that lets you list websites and add
these, one entry each:

```
www.sec.gov
data.sec.gov
fred.stlouisfed.org
api.nasdaq.com
query1.finance.yahoo.com
pages.stern.nyu.edu
upload.wikimedia.org
```

The first two are SEC filings (add both; `sec.gov` alone did not work in testing). The next three are the
Treasury yield and share prices. The last two are the market premium and the company logo, and are optional.

**Or skip the setting.** Just ask for any ticker. If Claude cannot reach SEC, the skill tells you in one
sentence which setting to change, and offers to carry on if you upload the company's 10-K files instead.

On Team and Enterprise plans an Owner sets this under Organization settings > Capabilities.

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
| "SEC blocked", HTTP 403, or Claude asks for 10-K files | **Use the internet while making files** is off, or **Allowed websites** is missing a data site (see "Any other ticker"). Fix it and start a new chat, or upload the 10-K `.htm` files |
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
