# Using the skill with ChatGPT (experimental)

The skill was built and tested on Claude. It is a folder holding instructions (`SKILL.md`) and Python scripts, and
OpenAI's tools read the same kind of folder, so it can also run with ChatGPT. This page explains which ChatGPT
route works, what each route can and cannot do, and the exact steps.

**Experimental.** It follows OpenAI's documentation as of 16 December 2026. The ChatGPT routes have not been through the live
test runs that the Claude ones have (see [TESTING.md](TESTING.md)), so read the checker report at the end of every
run.

## Pick a route

| | Route 1: Codex on your computer | Route 2: ChatGPT with Skills | Route 3: any ChatGPT chat |
|---|---|---|---|
| Recommended? | **Yes, the full skill** | When your plan has Skills | When you have neither |
| Pulls live SEC filings and prices | Yes, once network access is on | No, you upload the 10-Ks | No, you upload the 10-Ks |
| Runs the scripts | On your computer | In ChatGPT's sandbox | In ChatGPT's sandbox |
| What you need | The ChatGPT desktop app (or Codex CLI), Python 3 | A plan with Skills: Business, Enterprise, Healthcare or Edu | A plan where ChatGPT can run code on uploaded files |
| Setup | About 10 minutes, once | Upload the zip once | None |

**Why routes 2 and 3 need the 10-Ks.** The sandbox where ChatGPT runs Python in a chat cannot reach the internet.
OpenAI Support said so on 27 September 2026: "The Python environment used by ChatGPT for analysis can't make
external web requests or API calls" ([OpenAI community](https://community.openai.com/t/chatgpt-5-6-uses-the-offline-python-shell-sandbox-to-do-http-requests-which-always-fail/1386960)).
So the scripts cannot download SEC filings or prices there. You give it the 10-Ks, and ChatGPT looks up the market
figures with its web search instead.

**Which version.** Both versions run the same way. Use `equity-research.zip` for v2 (everything, recommended) or
`v1-dcf-only/equity-research-v1.24.zip` for v1 (the DCF only). Both are named `equity-research`, so install only
one at a time.

---

## Route 1: Codex on your computer (recommended)

Codex is OpenAI's agent that works in a folder on your computer. It is in the ChatGPT desktop app (Windows,
macOS, Linux) and in the Codex CLI. It runs the scripts on your machine, so it can pull live SEC data like Claude
does.

### One-time setup

1. **Install Python 3** from [python.org](https://www.python.org/downloads/) (on Windows, tick "Add Python to
   PATH"). Then open a terminal (Windows: PowerShell) and install the two packages the scripts use:

   ```
   pip install pyyaml openpyxl
   ```

   On Windows, if `pip` is not found, use `py -m pip install pyyaml openpyxl`.

2. **Optional: install [LibreOffice](https://www.libreoffice.org/download/).** The checker uses it to recalculate
   the workbook and run its value checks. Without it the run still finishes, and its report says UNVERIFIED.

3. **Put the skill where Codex looks for skills.** Download `equity-research.zip` from this repository and unzip
   it into a folder named `.agents\skills` in your home folder, so that this file exists:

   - Windows: `C:\Users\<your name>\.agents\skills\equity-research\SKILL.md`
   - macOS or Linux: `~/.agents/skills/equity-research/SKILL.md`

   Codex finds new skills on its own; if it does not, restart it.
   ([OpenAI: build skills](https://learn.chatgpt.com/docs/build-skills))

4. **Let Codex go online.** Codex starts with network access off. Open (or create) the file `config.toml` in the
   `.codex` folder in your home folder (`C:\Users\<your name>\.codex\config.toml` or `~/.codex/config.toml`)
   and add these two lines:

   ```toml
   [sandbox_workspace_write]
   network_access = true
   ```

   Then restart Codex. In the CLI you can do this for one session instead:
   `codex -c 'sandbox_workspace_write.network_access=true'`.
   ([OpenAI: approvals and security](https://learn.chatgpt.com/docs/agent-approvals-security))

### Each run

1. Make an empty folder for the run, for example `Documents\valuations`.
2. In the ChatGPT desktop app, open that folder and select **Codex** in the product selector. (In the CLI, `cd`
   into the folder and run `codex`.)
3. Send:

   ```
   Use the equity-research skill to build a valuation model for Home Depot. Read its SKILL.md first and follow it step by step.
   ```

   Use any U.S.-listed company that is not a bank, insurer or REIT.
4. Approve the commands Codex asks to run. They are the skill's own scripts (`pull_data.py`,
   `draft_model.py` and so on) and `pip`.
5. Wait 15 to 35 minutes. The three files land in the folder under `runs/HD/`:
   - `HD model.xlsx`, the workbook
   - `HD model.checks.md`, the checker report
   - `HD model.evidence.zip`, the inputs and decisions behind it (you can ignore it)

The run is good when the first lines of the checker report say **PASSED**. Warnings are fine; read them.

---

## Route 2: ChatGPT with Skills

### One-time setup

1. **Check that you have Skills.** In the ChatGPT sidebar, open **Plugins**. If there is a **Skills** tab, you
   have it. OpenAI lists it for Business, Enterprise, Healthcare and Edu workspaces, and a workspace owner may
   have to turn it on. ([OpenAI help: Skills in ChatGPT](https://help.openai.com/en/articles/20001066))
2. **Upload the skill.** Plugins > **Skills** tab > **Add** > **Upload from your computer**, then choose
   `equity-research.zip`. If it asks for a folder instead, unzip the file and upload the `equity-research`
   folder. ChatGPT scans every upload first: if it shows **Needs Review** or **Blocked**, your workspace admin has
   to allow it before you can use it.

### Each run

1. **Download three 10-Ks from SEC EDGAR as `.htm` files, not PDFs.** Go to
   [sec.gov/edgar/search](https://www.sec.gov/edgar/search/), search for the company, filter to **10-K**, and open
   the latest annual report, then the ones from two and four years earlier. In each filing, open the main
   document (the large `.htm` file, not an exhibit) and save it with your browser (Ctrl+S, or File > Save Page
   As) as **Webpage, HTML only**.
2. **Start a new chat, attach the three files, and send** (change the company, price and date):

   ```
   Use the equity-research skill to build a valuation model for Home Depot from the three attached 10-Ks. The share price is 330.34 on 2026-12-15. Code cannot reach the internet here, so follow path C in SKILL.md: run ingest_10k.py on the attached files, and look up the market figures it lists as missing (the 10-year Treasury yield, monthly prices for the company, its peers and the S&P 500) with web search, citing each page.
   ```

3. Wait, and approve what ChatGPT asks to run. Download the workbook and the checker report when it is done.

---

## Route 3: any ChatGPT chat, no Skills

Use this when your plan has no Skills tab and you do not want to set up Codex.

1. Download the three 10-Ks as in route 2, step 1.
2. Start a new chat and attach four files: `equity-research.zip` and the three 10-Ks.
3. Send (change the company, price and date):

   ```
   equity-research.zip is a skill. Unzip it, read equity-research/SKILL.md and follow it to build a valuation model for Home Depot from the three attached 10-Ks. The share price is 330.34 on 2026-12-15. Code cannot reach the internet here, so follow path C in SKILL.md: run ingest_10k.py on the attached files, and look up the market figures it lists as missing with web search, citing each page.
   ```

4. Download the workbook and the checker report when it is done.

---

## What to expect in routes 2 and 3

These routes run the same scripts and the same checker, with three differences from route 1:

- **Market data comes from web search.** The skill needs five years of monthly prices for the company, its peers
  and the S&P 500 to measure beta. If ChatGPT cannot find a figure on a page it can cite, the skill leaves it out
  and says why, and the cost of equity rests on fewer estimates. It never types a figure it did not read.
- **The report may say UNVERIFIED.** That means LibreOffice was not available in ChatGPT's sandbox, so the
  formulas were not recalculated there and the value checks did not run. Open the workbook in Excel, which
  recalculates it, and read the report's warnings.
- **ChatGPT's sandbox files expire** after a while without activity. If a long run stops and its files are gone,
  start again in a new chat.

## If something goes wrong

| What you see | What to do |
|---|---|
| Codex: `NETWORK ERROR` or "SEC blocked" | Network access is off. Do route 1, setup step 4, restart Codex and ask again |
| `ModuleNotFoundError: yaml` or `openpyxl` | Run `pip install pyyaml openpyxl` (route 1) or ask ChatGPT to run it (routes 2 and 3) |
| ChatGPT answers in text and never runs the scripts | Start a new chat and begin your message with "Use the equity-research skill" (route 2), or use route 3's message, which tells it to unzip and follow `SKILL.md` |
| The chat stops part-way | Send `Continue the model from where it stopped.` The scripts carry on from their saved files |
| The report says UNVERIFIED | See above: open the workbook in Excel. In route 1, install LibreOffice to get the full check |
| A bank, insurer or REIT | Not supported. The skill says so and stops |

## Privacy

The scripts contact only SEC, the Treasury yield, the price sources and two optional sites listed in
[INSTALL.md](INSTALL.md). SEC asks every caller for a contact address; the scripts send the project's own, and you
can set yours with the `SEC_USER_AGENT` environment variable. Nothing about you or your files is sent anywhere
else by the scripts. In routes 2 and 3 your files are uploaded to ChatGPT, as with anything you attach there.
