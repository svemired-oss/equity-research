# Install and run: the detail

The four steps in the [README](README.md#try-it-4-steps-about-2-minutes) are all most people need. This page has
the same steps with more detail, plus troubleshooting and Claude Code setup.

## The four steps

1. **Download** `equity-research.zip` from the top of this repository. Do not unzip it.
2. **Add the skill.** Open [claude.ai/customize/skills](https://claude.ai/customize/skills/yours). In the desktop
   app: **Customize** in the sidebar, then **Skills** (or **Plugins**). Select **Add**, then **Upload skill**
   (or **Upload plugin**), drop in the zip, and turn **equity-research** on.
3. **Let Claude go online.** Open [Settings > Capabilities](https://claude.ai/settings/capabilities). Check that
   **Create and edit files** is on (skills need it). Turn on **Use the internet while making files** and set
   **Allowed websites** to **Any website** (select **Manage** beside it).
4. **Ask.** Start a new chat, pick an **Opus** model in the model menu (all testing was done on Opus), and send
   `Build a valuation model for Home Depot.` with any company you like.

Older settings layouts name these switches **Code execution and file creation**, **Allow network egress** and
**All domains**. On Team and Enterprise plans an Owner sets them under Organization settings > Capabilities.

## Keeping internet access narrow (optional)

With **Any website**, code Claude runs can reach any site. If you would rather limit it, choose the option that
lets you list websites and add these, one entry each:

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
| "SEC blocked", HTTP 403, or Claude asks for 10-K files | **Use the internet while making files** is off, or **Allowed websites** is missing a data site (step 3). Fix it and start a new chat, or upload the 10-K `.htm` files |
| The chat stops part-way (limit reached, timeout) | When you can send again, write: `Continue the model from where it stopped.` The scripts resume from saved files |
| The report says UNVERIFIED | The sandbox had no LibreOffice, so Excel formulas were not recalculated there. Open the workbook in Excel to recalculate |
| A bank, insurer or REIT | Not supported. The skill says so and stops |

## Claude Code

1. Unzip `equity-research.zip` into `~/.claude/skills/`, so that this file exists:
   `~/.claude/skills/equity-research/SKILL.md`.
2. Install the two Python packages: `pip install pyyaml openpyxl`. Install LibreOffice if you want the workbook
   recalculated and fully checked.
3. Start `claude` in any folder and ask: `Build a valuation model for Home Depot.`

## Privacy

The scripts contact only the sites in the table above. Requests to SEC carry the project's contact address in
the User-Agent, as SEC requires; set your own with the `SEC_USER_AGENT` environment variable if you prefer.
Nothing about you or your files is sent anywhere.
