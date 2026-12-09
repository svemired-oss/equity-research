"""Checker: blocks a model that does not tie, balance or hold together. Run it before anyone sees a model.

    python scripts/verify_model.py MODEL.yaml OUT.xlsx [--no-scenarios] [--budget 100]

It builds OUT.xlsx from MODEL.yaml with the same builder, recalculates it in LibreOffice, then checks three things:
the model file (every input has a reason and a source), the workbook's formulas (no typed forecast numbers), and the
recalculated values (history ties to the 10-K, the balance sheet balances, cash rolls forward, scenarios are in
order). Scenario checks recalculate the workbook with all switches on bull, all on bear, and each switch alone.

FAIL blocks the model (exit 1). WARN does not block; it goes on the list for review. Exit 2 means the model file
could not be built, exit 3 NOT DONE (run again), exit 4 UNVERIFIED (below). Results print to the screen and go to
OUT.checks.md and OUT.checks.json.

Recalculation uses the xlsx skill's recalc.py when it is installed (set RECALC_SCRIPT to point elsewhere), otherwise
LibreOffice's command line. With neither, the checker runs the Python tie-out checks it can do without recalculating
(the model file, the formulas, and every history figure recomputed from the model file and tied to the 10-K), marks
the workbook UNVERIFIED on its Cover, and reports status UNVERIFIED. An UNVERIFIED model is not a PASSED model.

Scenario runs are saved to OUT.scenarios.json as each finishes (keyed to the model file's contents). A call stops
starting new runs after --budget seconds (0 = no limit) and exits 3 with NOT DONE: run the same command again.
"""
import argparse
import ast
import concurrent.futures
import copy
import datetime as dt
import hashlib
import json
import operator
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import openpyxl
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_workbook import (COVER_VALUE, HISTORY_ONLY, KE_VALUE, SW_COL, TITLES, Builder, ModelError, expr_sheet_keys,  # noqa: E402
                            key_section)

RECALC_DEFAULT = "/mnt/skills/public/xlsx/scripts/recalc.py"
ERRORS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
# Numbers allowed inside a forecast formula: unit conversions and averages. Anything else is a hidden assumption.
ALLOWED_LITERALS = {0, 1, 2, 4, 12, 52, 100, 360, 365, 1000}
# History tie tolerance by line format, in the line's own units, plus 0.01% of the reported figure.
TIE_TOL = {"num": 2.0, "num1": 0.1, "num2": 0.011, "num3": 0.01, "pct": 0.0005, "pct2": 0.0005}
BALANCE_TOL = 0.5
SOURCE_ID = re.compile(r"\bS(\d+)\b")
TOKEN = re.compile(r"\{[^{}]*\}")
NUMBER = re.compile(r"(?<![A-Za-z_\d.])(\d+(?:\.\d+)?)(?![\d.])")


class Report:
    def __init__(self, model_path, out):
        self.model_path, self.out = model_path, out
        self.items = []
        self.facts = {}
        self.unverified = False         # no recalculation was possible: Python tie-outs only

    def add(self, level, check, rule, detail):
        self.items.append({"level": level, "check": check, "rule": rule, "detail": detail})

    def passed(self, check, rule, detail=""):
        self.add("PASS", check, rule, detail)

    def fail(self, check, rule, detail):
        self.add("FAIL", check, rule, detail)

    def warn(self, check, rule, detail):
        self.add("WARN", check, rule, detail)

    def verdict(self, check, rule, problems, ok_detail, level="FAIL", limit=6):
        """One line per check: PASS with ok_detail, or the level with the first few problems."""
        if problems:
            more = f" (+{len(problems) - limit} more)" if len(problems) > limit else ""
            self.add(level, check, rule, "; ".join(problems[:limit]) + more)
        else:
            self.passed(check, rule, ok_detail)

    @property
    def failures(self):
        return [i for i in self.items if i["level"] == "FAIL"]

    @property
    def warnings(self):
        return [i for i in self.items if i["level"] == "WARN"]

    def status(self):
        if self.failures:
            return f"BLOCKED: {len(self.failures)} failure(s), {len(self.warnings)} warning(s)"
        if self.unverified:
            return (f"UNVERIFIED: Python tie-outs passed with {len(self.warnings)} warning(s); the workbook was not "
                    f"recalculated (no LibreOffice)")
        return f"PASSED with {len(self.warnings)} warning(s)"

    def markdown(self):
        lines = [f"# Checker report: {os.path.basename(self.out)}", "",
                 f"Model file: `{self.model_path}`  ", f"Checked: {dt.datetime.now():%Y-%m-%d %H:%M}, skill version {__import__('runlog').VERSION}  ",
                 f"**{self.status()}**", ""]
        if self.facts:
            lines += ["## Headline numbers", "", "| Item | Value |", "|---|---|"]
            lines += [f"| {k} | {v} |" for k, v in self.facts.items()]
            lines.append("")
        for level, title in (("FAIL", "Failures (block the model)"), ("WARN", "Warnings (for review)"),
                             ("PASS", "Passed")):
            rows = [i for i in self.items if i["level"] == level]
            if not rows:
                continue
            lines += [f"## {title}", "", "| Check | Rule | Detail |", "|---|---|---|"]
            lines += [f"| {i['check']} | {i['rule']} | {str(i['detail']).replace('|', '/')} |" for i in rows]
            lines.append("")
        return "\n".join(lines)

    def console(self):
        mark = {"FAIL": "FAIL", "WARN": "warn", "PASS": " ok "}
        out = []
        for level in ("FAIL", "WARN", "PASS"):
            for i in self.items:
                if i["level"] == level:
                    out.append(f"[{mark[level]}] {i['check']}: {i['detail']}")
        for k, v in self.facts.items():
            out.append(f"       {k}: {v}")
        out.append(self.status())
        return "\n".join(out)


# ---------------------------------------------------------------- static checks on the model file
def walk_strings(obj, skip_keys=("sources",)):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in skip_keys:
                continue
            yield from walk_strings(v, skip_keys)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_strings(v, skip_keys)
    elif isinstance(obj, str):
        yield obj


OI_NAME = re.compile(r"operat|profit|earnings|ebit", re.I)
REV_REF = re.compile(r"\{\s*Rev:([^}@]+?)\s*(?:@prev)?\s*\}")


def operating_income_link(m):
    """Revenue-sheet operating-income lines that the income statement's forecast formulas use (rule 0.17a).
    Returns (names, why) where names is empty when the link is missing and why says what is missing."""
    rev = {ln["name"] for ln in m.get("revenue", {}).get("lines", [])
           if not ln.get("header") and OI_NAME.search(ln["name"]) and (ln.get("forecast") or ln.get("sum"))}
    if not rev:
        return [], "the Revenue sheet has no operating income (or profit) line with a forecast"
    used = {t.strip() for ln in m.get("income_statement", {}).get("lines", [])
            for t in REV_REF.findall(str(ln.get("forecast", "")))}
    hit = sorted(rev & used)
    if not hit:
        return [], (f"the Revenue sheet has {', '.join(sorted(rev))} but no income statement forecast uses it "
                    "(`{Rev:...}`)")
    return hit, ""


def static_checks(m, rep):
    # 0.1: every input carries a reason and a source
    missing = []
    for key in expr_sheet_keys(m):
        for ln in m.get(key_section(key), {}).get("lines", []):
            p = ln.get("param")
            if p:
                for f in ("reason", "source"):
                    if not str(p.get(f, "")).strip():
                        missing.append(f"{TITLES[key]} / {ln['name']}: no {f}")
    for field, p in m.get("equity", {}).items():
        if isinstance(p, dict):
            # base "ke" is a method rule (buyback price grows at the cost of equity), so it needs a reason only
            for f in ("reason",) if p.get("base") == "ke" else ("reason", "source"):
                if not str(p.get(f, "")).strip():
                    missing.append(f"Changes in Equity / {field}: no {f}")
    k = m.get("cost_of_equity", {})
    need = [("S&P 500 inputs", k.get("sp500", {}).get("source")), ("risk-free rate", k.get("risk_free_source")),
            ("current price", k.get("price_source")), ("historical beta", k.get("historical_beta", {}).get("source")),
            ("equity risk premium", k.get("erp_source")),
            ("company capital structure", k.get("company_capital_structure", {}).get("source"))]
    fw = k.get("forward_beta", {})
    need.append(("forward beta", fw.get("source") if fw.get("available", True) else fw.get("reason")))
    need += [(f"peer {p.get('ticker')}", p.get("source")) for p in k.get("comparable_peers", [])]
    missing += [f"Ke / {what}: no source" for what, v in need if not str(v or "").strip()]
    if not str(m.get("dcf", {}).get("terminal_growth_reason", "")).strip():
        missing.append("DCF / terminal growth: no reason")
    rep.verdict("Every input has a reason and a source", "0.1", missing, "all inputs carry both")
    restated_segments_check(m, rep)
    smoke = [t for t in walk_strings(m) if t.strip().lower() == "smoke"]
    if smoke:
        rep.fail("No smoke-test placeholders", "design",
                 f"{len(smoke)} reason/source fields say 'smoke': a pipeline test, not a model")

    # source ids used anywhere must exist in the sources list
    ids = {str(s.get("id")) for s in m.get("sources", [])}
    used = set()
    for s in walk_strings(m):
        used.update(f"S{n}" for n in SOURCE_ID.findall(s))
    dangling = sorted(used - ids, key=lambda x: int(x[1:]))
    unused = sorted(ids - used, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0)
    rep.verdict("Source ids resolve", "0.12", [f"{d} is cited but not in the sources list" for d in dangling],
                f"{len(used)} cited ids, all in the sources list")
    if unused:
        rep.warn("Sources never cited", "0.12", ", ".join(unused))

    # no numbers typed inside forecast formulas
    hidden = []
    for key in expr_sheet_keys(m):
        for ln in m.get(key_section(key), {}).get("lines", []):
            for field in ("forecast", "formula"):
                text = ln.get(field)
                if not text:
                    continue
                for n in NUMBER.findall(TOKEN.sub(" ", str(text))):
                    if float(n) not in ALLOWED_LITERALS:
                        hidden.append(f"{TITLES[key]} / {ln['name']}: {n} inside the {field}")
    rep.verdict("No numbers hidden in formulas", "0.1", hidden,
                "forecast formulas use only assumption rows and unit constants")

    # typed history needs a source
    nosrc = [f"{TITLES[key]} / {ln['name']}" for key in expr_sheet_keys(m)
             for ln in m.get(key_section(key), {}).get("lines", []) if "history" in ln and not ln.get("history_source")]
    rep.verdict("Typed history has a source", "0.12", nosrc, "every typed history line names its filing", "WARN")

    # 0.17a: operating income is built on the Revenue sheet (by segment where the company reports segment profit)
    # and the income statement balances one cost line to it, so margin follows the segments.
    oi_names, why = operating_income_link(m)
    if oi_names:
        rep.passed("Operating income built on the Revenue sheet", "0.17a",
                   f"income statement balances to {', '.join('Rev:' + n for n in oi_names)}")
    else:
        rep.fail("Operating income built on the Revenue sheet", "0.17a",
                 f"{why}. Add operating income (or profit) lines to `revenue:`: one per segment as "
                 "`{Segment} * {param}` (a margin) when the 10-K reports segment profit, else one total margin "
                 "line, then a total that sums them. On the income statement one cost line balances to it, e.g. "
                 "Cost of goods sold: `{Revenue} - {Rev:Operating income} - {SG&A} - {Other operating charges}`. "
                 "See SKILL.md step 3")

    # 0.2: a forward estimate marked unavailable leaves the median of two, which can readmit an estimate the
    # three-way test drops (the DAL claude.ai run of 2026-12-05: Ke 12.52% instead of 14.14%, about $11 a share).
    # Unavailable is only for no consensus at all; a consensus that was found and distrusted keeps its Ke at weight 0.
    fw = (m.get("cost_of_equity") or {}).get("forward_beta") or {}
    if fw.get("available", True) is False:
        why = str(fw.get("reason", ""))
        found = [k for k in ("forward_eps", "eps_growth") if isinstance(fw.get(k), (int, float))]
        dropped = re.search(r"rule 0\.2|set aside|distort|drop|outlier|rebound|not meaningful|unreliable|\$\s?\d",
                            why, re.I)
        if found or dropped:
            rep.fail("Forward Ke computed when a consensus exists", "0.2",
                     ("forward_beta has " + ", ".join(found) if found else f"forward_beta.reason: {why[:160]}")
                     + ". A consensus was found, so keep `available: true`, compute the forward Ke and give it "
                     "weight 0 with the reason in `weights_reason`: it still counts toward the median of the three")
        else:
            rep.warn("Forward Ke computed when a consensus exists", "0.2",
                     f"forward estimate unavailable ({why[:120] or 'no reason given'}); the 2-point test then uses "
                     "the median of two")

    # the forward formula Re = (1+g)/(P/E) + g treats g as growth forever: a one-year rebound (AMZN run, Dec 2026:
    # 24%) inflates the forward Ke. Both growth rates should be long-run (5-year) consensus, on the same horizon.
    sp = (m.get("cost_of_equity") or {}).get("sp500") or {}
    g_co, g_sp = fw.get("eps_growth"), sp.get("eps_growth")
    auto_w = (m.get("cost_of_equity") or {}).get("weights") == "auto"
    if fw.get("available", True) and isinstance(g_co, (int, float)) and g_co > 0.15 and auto_w:
        rep.passed("Forward EPS growth is a long-run rate", "0.3",
                   f"company {g_co:.1%} is above 15%, so the automatic weights leave the forward Ke out")
    elif fw.get("available", True) and isinstance(g_co, (int, float)) and g_co > 0.15:
        rep.warn("Forward EPS growth is a long-run rate", "0.3",
                 f"company EPS growth {g_co:.1%} is used as perpetual growth in the forward Ke; use a 5-year "
                 "consensus growth rate (or give the forward Ke weight 0 with the reason in weights_reason)")
    elif isinstance(g_co, (int, float)):
        rep.passed("Forward EPS growth is a long-run rate", "0.3", f"company {g_co:.1%}")
    # v1.5 (Sravan, Dec 7 2026): one definition, so two runs of a ticker use the same figure. AMZN v1.2.1 used a
    # 3-year 25% and v1.4 a 10% figure: Ke moved 13.3% -> 10.9% and value $112 -> $143 with no method change.
    if fw.get("available", True) and isinstance(g_co, (int, float)):
        hz = str(fw.get("horizon", "")).lower()
        if hz == "5y":
            rep.passed("Company EPS growth is the 5-year consensus", "0.3", f"{g_co:.1%}, 5-year")
        elif str(fw.get("horizon_reason", "")).strip():
            rep.warn("Company EPS growth is the 5-year consensus", "0.3",
                     f"{g_co:.1%} marked {hz or 'no horizon'}: {str(fw['horizon_reason'])[:160]}")
        else:
            rep.fail("Company EPS growth is the 5-year consensus", "0.3",
                     f"forward_beta.eps_growth {g_co:.1%} has no `horizon: 5y`. Use the consensus long-term "
                     "(5-year, per year) EPS growth rate and mark it `horizon: 5y`; if only another horizon can be "
                     "found, set `horizon` to it and say where you looked in `horizon_reason`")
    # the S&P 500 side too (Sravan, Dec 5 2026): a 5-year EPS growth rate, as in GD V4 (12.2%), marked horizon: 5y
    if isinstance(g_sp, (int, float)):
        if str(sp.get("horizon", "")).lower() != "5y":
            rep.warn("S&P 500 EPS growth is a 5-year rate", "0.3",
                     f"S&P 500 EPS growth {g_sp:.1%} is not marked `horizon: 5y`; a one-year figure (e.g. FactSet's "
                     "next-year growth) treated as perpetual inflates the implied market return. Cite a 5-year "
                     "consensus growth rate and set `horizon: 5y`")
        else:
            rep.passed("S&P 500 EPS growth is a 5-year rate", "0.3", f"{g_sp:.1%}, 5-year")

    # lines still on a draft default (draft_model.py): listed so the reader knows which calls were not made
    dflt = [ln["name"] for sec in ("income_statement", "balance_sheet") for ln in m.get(sec, {}).get("lines", [])
            if "draft default" in str(ln.get("reason", "")) + str((ln.get("param") or {}).get("reason", ""))]
    # revenue, operating margins and capex carry the value: a draft default there is never the model's call
    calls = [f"{sec}: {ln['name']}" for sec in ("revenue", "schedules") for ln in m.get(sec, {}).get("lines", [])
             if "draft default" in str((ln.get("param") or {}).get("reason", ""))
             and (sec == "revenue" or ln.get("role") == "capex")]
    if "draft default" in str(((m.get("dcf") or {}).get("terminal_return_on_equity") or {}).get("reason", "")):
        calls.append("dcf: terminal_return_on_equity")
    rep.verdict("Revenue, margins and capex are Claude's calls", "0.7", calls,
                "no draft default left on the Revenue sheet or capex")
    rep.passed("Lines on draft defaults", "0.7", f"{len(dflt)}: " + ", ".join(dflt[:12])
               + (f" (+{len(dflt) - 12} more)" if len(dflt) > 12 else "") if dflt else "none")

    c = m["company"]
    vd = str(c.get("valuation_date", "today")).lower()
    why = str(c.get("valuation_date_reason", ""))
    if why.startswith("demo pack") and vd in why:       # a demo pack is valued at its price date
        rep.passed("Valuation date is today", "0.12", f"{vd}: {why}")
    elif why.startswith("draft date") and vd in why:    # pinned when the model was drafted, so a resume keeps it
        try:
            age = (dt.date.today() - dt.date.fromisoformat(vd)).days
        except ValueError:
            age = None
        if age is not None and 0 <= age <= 7:
            rep.passed("Valuation date is today", "0.12", f"{vd}: {why}")
        else:
            rep.warn("Valuation date is today", "0.12", f"model drafted on {vd}; prices may be stale, pull again")
    elif vd not in ("today", "none", "") and vd != dt.date.today().isoformat():
        rep.warn("Valuation date is today", "0.12", f"model is fixed at {vd}")
    else:
        rep.passed("Valuation date is today", "0.12", dt.date.today().isoformat())
    if not m.get("review_mode", "stop_1_approved" in m):        # older model files carry the stop flags only
        rep.passed("Stops approved", "0.1", "review mode off: no stops; the checker is the gate")
        return
    stops = [s for s in ("stop_1_approved", "stop_2_approved") if not m.get(s)]
    if stops:
        rep.warn("Stops approved", "0.1", ", ".join(stops) + " not yet set (review mode)")
    else:
        rep.passed("Stops approved", "0.1", "stop 1 and stop 2 approved (review mode)")


# ---------------------------------------------------------------- workbook formula checks (before recalculation)
def formula_checks(b, path, rep):
    wb = openpyxl.load_workbook(path)
    typed = []
    for key in b.expr_sheets:
        ws = wb[TITLES[key]]
        for ln in b.m.get(key_section(key), {}).get("lines", []):
            if ln.get("header") or ((key in HISTORY_ONLY or ln.get("history_only")) and not ln.get("forecast")):
                continue
            r = b.rows[key][ln["name"]]
            for c, y in zip(b.fcols, b.fcst):
                v = ws.cell(r, c).value
                if not (isinstance(v, str) and v.startswith("=")):
                    typed.append(f"{TITLES[key]} / {ln['name']} {y} = {v!r}")
    rep.verdict("Forecast cells are formulas", "design", typed, "no typed numbers in any forecast line")
    cover = wb["Cover"]
    off_base = [f"{short} = {cover.cell(r, SW_COL).value}" for short, r in b.switch_label_row.items()
                if cover.cell(r, SW_COL).value != 2]
    rep.verdict("Switchboard set to base", "0.10", off_base, f"{len(b.switch_label_row)} switch(es) at 2 (base)")


# ---------------------------------------------------------------- recalculation
def can_recalc():
    return os.path.exists(os.environ.get("RECALC_SCRIPT", RECALC_DEFAULT)) or bool(
        shutil.which("soffice") or shutil.which("libreoffice"))


def recalc(path, timeout=180):
    script = os.environ.get("RECALC_SCRIPT", RECALC_DEFAULT)
    if os.path.exists(script):
        res = subprocess.run([sys.executable, script, path, str(timeout)], capture_output=True, text=True,
                             timeout=timeout + 60)
        text = res.stdout
        try:
            info = json.loads(text[text.index("{"):])
        except ValueError:
            raise RuntimeError(f"recalculation failed: {text[-500:]} {res.stderr[-500:]}")
        if "error" in info or res.returncode != 0:
            raise RuntimeError(f"recalculation failed (exit {res.returncode}): {info.get('error', text[-300:])}")
        return info
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("LibreOffice (soffice) is required to recalculate the workbook")
    with tempfile.TemporaryDirectory() as tmp:
        prof = f"-env:UserInstallation=file://{tmp}/profile"
        res = subprocess.run([soffice, prof, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", tmp, path],
                             capture_output=True, timeout=timeout)
        out = os.path.join(tmp, os.path.basename(path))
        if res.returncode != 0 or not os.path.exists(out):
            raise RuntimeError(f"LibreOffice did not write a recalculated copy (exit {res.returncode}): "
                               f"{res.stderr[-300:].decode(errors='ignore') if res.stderr else ''}")
        shutil.copyfile(out, path)
    return {"status": "converted"}


def long_run_checks(rep, b, V, m):
    """v1.5, from the DAL review (backlog): two calls that moved DAL about $7 a share and that no check saw.
    Capex: the final forecast year's capex / revenue against the last five years' range. Debt: a model that pays debt
    far below today's level must say why (default: hold debt flat after any stated target)."""
    try:
        rev = next((ln["name"] for ln in m["revenue"]["lines"] if ln.get("role") == "total_revenue"), None)
        cap = next((ln["name"] for ln in m.get("schedules", {}).get("lines", []) if ln.get("role") == "capex"), None)
        if rev and cap and "Sch" in b.rows and "Rev" in b.rows:
            r_all = V.line("Rev", rev, b.hcols + b.fcols)
            c_all = V.line("Sch", cap, b.hcols + b.fcols)
            hist = [abs(c) / r for c, r in zip(c_all[:b.nh], r_all[:b.nh]) if num(c) and num(r) and r][-5:]
            last = abs(c_all[-1]) / r_all[-1] if num(c_all[-1]) and num(r_all[-1]) and r_all[-1] else None
            if hist and last is not None:
                lo, hi = min(hist), max(hist)
                txt = f"{b.fcst[-1]} capex {last:.1%} of revenue vs {lo:.1%}-{hi:.1%} in the last {len(hist)} years"
                (rep.warn if last < lo * 0.8 or last > hi * 1.2 else rep.passed)(
                    "Long-run capex within its history", "0.17b", txt + (" (outside: the capex reason should say "
                                                                          "why)" if last < lo * 0.8 or last > hi * 1.2
                                                                          else ""))
        debt = [ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("debt") and ln.get("role") != "credit_line"]
        if debt:
            tot = [sum(x for x in col if num(x)) for col in zip(*[V.line("BS", d, [b.hcols[-1]] + b.fcols)
                                                                  for d in debt])]
            if tot[0] > 0:
                ratio = tot[-1] / tot[0]
                txt = f"debt {fmt(tot[0])} in {b.hist[-1]} -> {fmt(tot[-1])} in {b.fcst[-1]} ({ratio:.0%})"
                (rep.warn if ratio < 0.7 else rep.passed)(
                    "Debt held unless the company guides lower", "0.15",
                    txt + (": the method default holds debt flat after any stated target; the debt reason should "
                           "cite the guidance" if ratio < 0.7 else ""))
    except Exception:                  # noqa: BLE001 - a review line never blocks the check
        return


def steady_checks(rep, b, V, m):
    """v1.7 (Sravan, Dec 7 2026): two AMZN runs on v1.6 agreed on Ke, g and terminal ROE but were 16% apart
    ($137.13 vs $116.74) on five inputs each run chose its own way: tax rate 16% vs 21-22%, 2031 capex 12% vs 14% of
    revenue, debt $173B vs $358B, the stake $190B vs $144B, S&P 500 growth 8% vs 12%. One definition each; a
    departure needs a cited reason and then shows as a warning or a pass with the reason."""
    dcf = m.get("dcf") or {}

    def why(key):
        return str(dcf.get(key, "")).strip()

    def gate(check, rule, off, detail, key, fix):
        if not off:
            rep.passed(check, rule, detail)
        elif why(key):
            rep.passed(check, rule, f"{detail}; kept, because: {why(key)[:200]}")
        else:
            rep.warn(check, rule, f"{detail}. {fix}, or give the cited reason in `dcf.{key}`")
    # v1.11 (Sravan, Dec 8 2026): revenue is built from operating drivers, as in the professor's AAPL model
    # (iPhone units x price per unit), for any company: a line that multiplies two other lines.
    try:
        rl = (m.get("revenue") or {}).get("lines") or []
        pat = re.compile(r"\{(?!prev\}|param\})[^}]+\}\s*\*\s*\{(?!prev\}|param\})[^}]+\}")
        built = [ln["name"] for ln in rl if pat.search(str(ln.get("forecast", "")))
                 and "operating" not in ln["name"].lower() and "margin" not in ln["name"].lower()
                 and "income" not in ln["name"].lower() and "profit" not in ln["name"].lower()]
        dr = str((m.get("revenue") or {}).get("driver_reason", "")).strip()
        if built:
            rep.passed("Revenue is built from operating drivers", "0.11",
                       f"{len(built)} line(s) as volume x price: " + ", ".join(built[:6]))
        elif dr:
            hint16 = str((m.get("revenue") or {}).get("volume_hint", "")).strip()
            rep.warn("Revenue is built from operating drivers", "0.11", f"growth per line only: {dr[:200]}"
                     + (f". Companies in this industry report {hint16}: look there before settling for growth "
                        f"per line" if hint16 else ""))
        else:
            rep.fail("Revenue is built from operating drivers", "0.11",
                     "no revenue line is volume x price. Build the largest line(s) from their operating drivers "
                     "(units, subscribers, stores, deliveries, shipments x revenue per unit), from the company's own "
                     "metrics or a cited estimate; if no volume figure can be found, say where you looked in "
                     "`revenue.driver_reason`")
    except Exception:                  # noqa: BLE001
        pass
    try:    # tax: the 3-year average effective rate
        pre, tax = role_line(m, "income_statement", "pretax_income"), role_line(m, "income_statement", "tax")
        if pre and tax:
            cols = b.hcols[-3:] + b.fcols
            pv, tv = V.line("IS", pre, cols), V.line("IS", tax, cols)
            hist = [abs(t / p) for p, t in zip(pv[:3], tv[:3]) if num(p) and num(t) and p > 0]
            fc = [(y, abs(t / p)) for y, p, t in zip(b.fcst, pv[3:], tv[3:]) if num(p) and num(t) and p > 0]
            if len(hist) >= 2 and fc:
                avg = sum(hist) / len(hist)
                off = [f"{y} {r:.1%}" for y, r in fc if abs(r - avg) > 0.02]
                gate("Tax rate near the 3-year average", "0.21", off,
                     f"3-year average effective rate {avg:.1%}; forecast {min(r for _, r in fc):.1%}-"
                     f"{max(r for _, r in fc):.1%}", "tax_rate_reason",
                     "Use the 3-year average (within 2 points) unless the company guides a rate")
    except Exception:                  # noqa: BLE001 - a review line never blocks the check
        pass
    try:    # capex: the final year at the 5-year median of capex / revenue
        rev = role_line(m, "revenue", "total_revenue")
        cap = role_line(m, "schedules", "capex")
        if rev and cap and "Sch" in b.rows and "Rev" in b.rows:
            r_all, c_all = V.line("Rev", rev, b.hcols + b.fcols), V.line("Sch", cap, b.hcols + b.fcols)
            hist = sorted([abs(c) / r for c, r in zip(c_all[:b.nh], r_all[:b.nh]) if num(c) and num(r) and r][-5:])
            if len(hist) >= 3 and num(c_all[-1]) and num(r_all[-1]) and r_all[-1]:
                med = hist[len(hist) // 2] if len(hist) % 2 else (hist[len(hist) // 2 - 1] + hist[len(hist) // 2]) / 2
                last = abs(c_all[-1]) / r_all[-1]
                gate("Final-year capex at its 5-year median", "0.21", abs(last - med) > max(0.1 * med, 0.005),
                     f"{b.fcst[-1]} capex {last:.1%} of revenue; median of the last {len(hist)} years {med:.1%}",
                     "capex_path_reason",
                     "Set year 1 from guidance and glide to the median (within 10% of it, or half a point) by the final year")
    except Exception:                  # noqa: BLE001
        pass
    try:    # funding: debt grows no faster than operating income
        oi = role_line(m, "income_statement", "operating_income")
        debt = [ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("debt") and ln.get("role") != "credit_line"]
        if oi and debt:
            cols = [b.hcols[-1]] + b.fcols
            tot = [sum(x for x in col if num(x)) for col in zip(*[V.line("BS", d, cols) for d in debt])]
            ov = V.line("IS", oi, cols)
            if tot[0] > 0 and num(ov[0]) and ov[0] > 0:
                base = tot[0] / ov[0]
                off = [f"{y} {t / o:.2f}x" for y, t, o in zip(b.fcst, tot[1:], ov[1:])
                       if num(o) and o > 0 and t / o > base * 1.25 and t > tot[0] * 1.05]
                if off and why("debt_increase_reason") and not re.search(r"\bS\d+\b", why("debt_increase_reason")):
                    dcf = dict(dcf, debt_increase_reason="")      # v1.8: a reason without a source id does not count
                gate("Debt grows no faster than operating income", "0.21", off,
                     f"debt / operating income {base:.2f}x in {b.hist[-1]}; debt {fmt(tot[0])} -> {fmt(tot[-1])} in "
                     f"{b.fcst[-1]}" + (f" (above 1.25x of today's ratio: {', '.join(off[:6])})" if off else ""),
                     "debt_increase_reason",
                     "Hold debt to operating income at today's level; fund a build-out from operating cash and cash "
                     "first, and add borrowing only for issuance the company has announced")
    except Exception:                  # noqa: BLE001
        pass
    try:    # v1.8 funding order: operating cash, then cash down to its minimum, then debt
        cash = role_line(m, "balance_sheet", "cash")
        rev = role_line(m, "revenue", "total_revenue")
        debt = [ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("debt") and ln.get("role") != "credit_line"]
        if cash and rev and "Rev" in b.rows:
            cv, rv = V.line("BS", cash, b.hcols + b.fcols), V.line("Rev", rev, b.hcols + b.fcols)
            hist = [c / r for c, r in zip(cv[:b.nh], rv[:b.nh]) if num(c) and num(r) and r][-5:]
            if len(hist) >= 3:
                floor = min(hist)
                fc = [(y, c, r) for y, c, r in zip(b.fcst, cv[b.nh:], rv[b.nh:]) if num(c) and num(r) and r]
                low = [f"{y} {c / r:.1%}" for y, c, r in fc if c < 0.8 * floor * r]
                gate("Cash stays above its minimum", "0.22", low,
                     f"minimum cash {floor:.1%} of revenue (lowest of the last {len(hist)} years); forecast lowest "
                     f"{min(c / r for _, c, r in fc):.1%}" + (f" (below it: {', '.join(low[:6])})" if low else ""),
                     "funding_reason", "When cash would fall below the minimum, fund the gap with debt (cited rate)")
                if debt:
                    cols = [b.hcols[-1]] + b.fcols
                    tot = [sum(x for x in col if num(x)) for col in zip(*[V.line("BS", d, cols) for d in debt])]
                    spare = [f"{y} debt +{fmt(tot[i + 1] - tot[i])} with cash {c / r:.1%} of revenue"
                             for i, (y, c, r) in enumerate(fc) if i + 1 < len(tot)
                             and tot[i + 1] > tot[i] * 1.05 and c > 1.5 * floor * r]
                    gate("No new debt while cash is spare", "0.22", spare,
                         f"new borrowing only when cash is near its minimum ({floor:.1%} of revenue)"
                         + (f"; {'; '.join(spare[:4])}" if spare else ""),
                         "funding_reason", "Use cash down to the minimum before borrowing (order: operating cash, "
                         "cash, then debt)")
    except Exception:                  # noqa: BLE001
        pass
    # the stake: valued as the company's latest filing values it
    noa = [x for x in (dcf.get("non_operating_assets") or []) if x.get("include")]
    if noa:
        bad, soft = [], []
        for x in noa:
            basis = str(x.get("basis", "")).lower()
            if basis == "filing":
                continue
            if basis == "disclosed_stake" and isinstance(x.get("ownership_pct"), (int, float)) \
                    and str(x.get("ownership_source", "")).strip():
                continue
            (soft if str(x.get("basis_reason", "")).strip() else bad).append(str(x.get("name", "?")))
        if bad:
            rep.fail("Non-operating assets valued from the filing", "0.19a",
                     ", ".join(bad) + ": set `basis: filing` with the carrying or fair value in the company's latest "
                     "10-Q or 10-K; a higher figure needs `basis: disclosed_stake` with `ownership_pct` and "
                     "`ownership_source` (a share the company or the investee has disclosed); anything else needs "
                     "`basis_reason`")
        elif soft:
            rep.warn("Non-operating assets valued from the filing", "0.19a",
                     ", ".join(soft) + ": valued another way, with a reason")
        else:
            rep.passed("Non-operating assets valued from the filing", "0.19a",
                       "; ".join(f"{x.get('name')}: {x.get('basis')}" for x in noa))
    # the market growth rate: one named series
    sp = (m.get("cost_of_equity") or {}).get("sp500") or {}
    if isinstance(sp.get("eps_growth"), (int, float)):
        gb = str(sp.get("growth_basis", "")).lower()
        if gb == "lteg":
            rep.passed("S&P 500 growth is the LTEG consensus", "0.3", f"{sp['eps_growth']:.1%}")
        elif str(sp.get("growth_basis_reason", "")).strip():
            rep.warn("S&P 500 growth is the LTEG consensus", "0.3",
                     f"{sp['eps_growth']:.1%} from another series: {str(sp['growth_basis_reason'])[:160]}")
        else:
            rep.fail("S&P 500 growth is the LTEG consensus", "0.3",
                     f"sp500.eps_growth {sp['eps_growth']:.1%} has no `growth_basis: lteg`. Use the analysts' "
                     "consensus long-term EPS growth for the S&P 500 (LSEG I/B/E/S 'LTEG', charted by Yardeni Research "
                     "under S&P 500 long-term earnings growth), dated, and set `growth_basis: lteg`; if it cannot be "
                     "reached, use the best 5-year figure and say where you looked in `growth_basis_reason`")


def run_consistency_checks(rep, b, V, m):
    """v1.16 (Dec 8 2026, twelve live runs on v1.15): calls that two runs of one company made differently with
    nothing in the model to show it. Each check compares the forecast with a figure from the filings and asks for a
    cited reason when it leaves it. The reason is shown; nothing here sets a value."""
    dcf = m.get("dcf") or {}
    co = m.get("company") or {}
    ev = co.get("year1_evidence") or {}
    import rules as R16

    def gate(check, off, detail, key, fix):
        why = str(dcf.get(key, "")).strip()
        if not off:
            rep.passed(check, "0.26", detail)
        elif why:
            # v1.17: a departure with its reason is a judgment to review, so it shows under Warnings (the v1.16
            # round listed NVDA, LIN and UPS departures under Passed, where nobody reads them)
            rep.warn(check, "0.26", f"{detail}; your call, because: {why[:200]}")
        else:
            rep.warn(check, "0.26", f"{detail}. {fix}, or give the cited reason in `dcf.{key}`")
    rev_n, oi_n = role_line(m, "income_statement", "revenue"), role_line(m, "income_statement", "operating_income")
    try:
        allc = b.hcols + b.fcols
        rv = oi = None
        if rev_n and oi_n:
            rv, oi = V.line("IS", rev_n, allc), V.line("IS", oi_n, allc)
        else:
            # v1.17 (JNJ live): an income statement with no operating income line; the Revenue sheet always has one
            r2, o2 = role_line(m, "revenue", "total_revenue"), "Operating income"
            if r2 and o2 in b.rows.get("Rev", {}) and r2 in b.rows.get("Rev", {}):
                rv, oi = V.line("Rev", r2, allc), V.line("Rev", o2, allc)
        if rv and oi:
            mg = [o / r if num(o) and num(r) and r else None for o, r in zip(oi, rv)]
            hist = [x for x in mg[:b.nh][-5:] if x is not None]
            if len(hist) >= 3 and mg[-1] is not None:
                lo, hi = min(hist), max(hist)
                off = mg[-1] > hi + R16.MARGIN_BAND or mg[-1] < lo - R16.MARGIN_BAND
                gate("Final-year operating margin inside the 5-year range", off,
                     f"{b.fcst[-1]} {mg[-1]:.1%}; the last {len(hist)} years ran {lo:.1%} to {hi:.1%}",
                     "margin_path_reason",
                     "A margin the company has not earned in five years needs a named cause (mix, a cost programme "
                     "with a stated target, guidance)")
            e = ev.get("operating_income") or {}
            if all(num(e.get(k)) for k in ("ytd", "ytd_prior", "last")) and num(oi[b.nh]):
                implied = e["ytd"] + (e["last"] - e["ytd_prior"])
                if implied > 0:
                    gap = oi[b.nh] / implied - 1
                    gate("Year-1 operating income in line with the 10-Q", abs(gap) > R16.YEAR1_OI_BAND,
                         f"{b.fcst[0]} {fmt(oi[b.nh])} vs {fmt(implied)} implied by the {e.get('months')}-month "
                         f"figure ({fmt(e['ytd'])} vs {fmt(e['ytd_prior'])} a year earlier, {e.get('source', '')}): "
                         f"{gap:+.1%}", "year1_operating_income_reason",
                         "Year 1 is mostly reported: start from the 10-Q; if a one-off charge or gain in the year "
                         "to date is taken out or kept, name it and its amount")
    except Exception:                  # noqa: BLE001
        pass
    try:        # buybacks: the cash already paid is a fact; a programme is spread over its term
        e = ev.get("repurchases") or {}
        if num(e.get("ytd")) and "Repurchase value" in b.rows.get("Eq", {}):
            bb = [abs(v) if num(v) else None for v in V.line("Eq", "Repurchase value", b.fcols)]
            if bb and bb[0] is not None:
                why = str(dcf.get("buyback_year1_reason", "")).strip()
                d_ = (f"{b.fcst[0]} {fmt(bb[0])}; the 10-Q shows {fmt(e['ytd'])} paid in {e.get('months')} months "
                      f"({e.get('source', '')})")
                if bb[0] < 0.98 * e["ytd"]:
                    (rep.warn if why else rep.fail)(
                        "Year-1 buybacks cover the cash already paid", "0.26",
                        d_ + (f"; reason: {why[:200]}" if why else ". Year 1 cannot be below what the company has "
                              "already paid: raise it, or give the reason in `dcf.buyback_year1_reason`"))
                else:
                    rep.passed("Year-1 buybacks cover the cash already paid", "0.26", d_)
                later = [v for v in bb[1:] if v is not None]
                pace = max(e["ytd"] * 12.0 / (e.get("months") or 12), max(later) if later else 0)
                gate("Year-1 buybacks are not a programme taken in one year",
                     pace > 0 and bb[0] > R16.BUYBACK_BURST * pace and bb[0] > e["ytd"] * 1.02,
                     f"{d_}; later years reach {fmt(max(later)) if later else 'n/a'}", "buyback_year1_reason",
                     "Cash already paid (an accelerated repurchase) stays in year 1; what is left of an "
                     "authorisation is spread over the term the company gives")
    except Exception:                  # noqa: BLE001
        pass
    try:        # v1.17 (NVDA 70,000 vs 120,000 a year): later buybacks start from the share of net income paid out
        ni_n = m["income_statement"]["net_income_line"]
        if "Repurchase value" in b.rows.get("Eq", {}):
            allc2 = b.hcols[-3:] + b.fcols
            ni_a = V.line("IS", ni_n, allc2)
            bb_f = [abs(v) if num(v) else None for v in V.line("Eq", "Repurchase value", b.fcols)]
            hist_bb = ev.get("repurchase_history") or []
            hr = [abs(x) / n_ for x, n_ in zip(hist_bb[-3:], ni_a[:3]) if num(x) and num(n_) and n_ > 0]
            if len(hr) >= 2 and bb_f and bb_f[-1] is not None and num(ni_a[-1]) and ni_a[-1] > 0:
                avg, last = sum(hr) / len(hr), bb_f[-1] / ni_a[-1]
                gate("Later buybacks near the share of net income paid out before",
                     abs(last - avg) > 0.20,
                     f"{b.fcst[-1]} buybacks {last:.0%} of net income; the last {len(hr)} years averaged {avg:.0%}",
                     "buyback_path_reason",
                     "Start later years from that share of forecast net income (within 20 points); a stated "
                     "capital-return policy is the reason to leave it")
    except Exception:                  # noqa: BLE001
        pass
    try:        # guidance: looked for once, the same five items every run
        gd = co.get("guidance")
        if isinstance(gd, dict):
            open_ = [k for k, v in gd.items() if not (isinstance(v, dict) and isinstance(v.get("found"), bool))]
            found = [k for k, v in gd.items() if isinstance(v, dict) and v.get("found") is True]
            if open_:
                rep.warn("Management guidance is recorded", "0.26",
                         "not answered: " + ", ".join(open_) + ". Set `found: true` with text, quote and source, or "
                         "`found: false`, under company.guidance")
            else:
                rep.passed("Management guidance is recorded", "0.26",
                           ("found: " + ", ".join(found)) if found else "none found for any of the five items")
            tr = (gd.get("tax_rate") or {})
            pre, tax = role_line(m, "income_statement", "pretax_income"), role_line(m, "income_statement", "tax")
            ref, what = None, ""
            # v1.17 (NKE 24 vs 20, CRM 20.5 vs 23): one run read the GAAP rate and the other the adjusted one
            if tr.get("found") is True and num(tr.get("rate")) and str(tr.get("basis", "gaap")).lower() != "non_gaap":
                ref, what = tr["rate"], "the guided GAAP rate"
            elif num((ev.get("tax_rate") or {}).get("ytd_rate")):
                ref, what = ev["tax_rate"]["ytd_rate"], f"the {ev['tax_rate'].get('months')}-month rate in the 10-Q"
            if ref is not None and pre and tax:
                p1, t1 = V.line("IS", pre, b.fcols)[0], V.line("IS", tax, b.fcols)[0]
                if num(p1) and num(t1) and p1 > 0:
                    r1 = abs(t1 / p1)
                    why = str(dcf.get("tax_rate_reason", "")).strip()
                    if abs(r1 - ref) <= 0.02:
                        rep.passed("Year-1 tax rate follows guidance or the 10-Q", "0.26",
                                   f"{b.fcst[0]} {r1:.1%}; {what} {ref:.1%}")
                    elif why:
                        rep.passed("Year-1 tax rate follows guidance or the 10-Q", "0.26",
                                   f"{b.fcst[0]} {r1:.1%}; {what} {ref:.1%}; kept, because: {why[:200]}")
                    else:
                        rep.warn("Year-1 tax rate follows guidance or the 10-Q", "0.26",
                                 f"{b.fcst[0]} {r1:.1%}; {what} {ref:.1%}. Year 1 takes the guided rate, else the "
                                 f"year-to-date rate; later years the 3-year average. Or give `dcf.tax_rate_reason`")
    except Exception:                  # noqa: BLE001
        pass


def reverse_dcf(rep, b, V, D, m, ke, g, price, vps):
    """v1.5: what the market price implies, shown beside the value (display only; it changes no number). The model's
    own discounting is rebuilt from the recalculated DCF sheet, checked against its value per share, then solved for
    the terminal growth that gives today's price (Ke held) and the Ke that gives it (g held)."""
    try:
        if not all(num(x) for x in (ke, g, price, vps)) or "cv_t" not in D or "tb_tfcfe" not in D:
            return
        cols = range(3, 3 + len(b.fcst))
        ts = [V.get("DCF", D["cv_t"], c) for c in cols]
        ws = [V.get("DCF", D["cv_w"], c) for c in cols]
        shares = V.get("DCF", D["Shares, current (millions)"], 2)
        if not all(num(x) for x in ts + ws + [shares]) or shares <= 0:
            return
        if "tb_roe" in D:
            ni, roe = V.get("DCF", D["tb_ni"], 2), V.get("DCF", D["tb_roe"], 2)
            tf = lambda gg: ni * (1 + gg) * (1 - gg / roe)                       # noqa: E731
        else:
            base, debt, lev = (V.get("DCF", D[k], 2) for k in ("tb_base", "tb_debt", "tb_lev"))
            tf = lambda gg: base * (1 + gg) + debt * gg * lev                     # noqa: E731

        def value(k, gg):
            pv = sum(w / (1 + k) ** t for w, t in zip(ws, ts))
            return (pv + tf(gg) / (k - gg) / (1 + k) ** ts[-1]) / shares
        noa = V.get("DCF", D["noa_total"], 2) if "noa_total" in D else 0
        noa = noa if num(noa) else 0
        try:    # v1.11: the professor's plain terminal formula (final-year FCFE grown at g), shown beside the value
            pv_ = sum(w / (1 + ke) ** t for w, t in zip(ws, ts))
            plain = (pv_ + ws[-1] * (1 + g) / (ke - g) / (1 + ke) ** ts[-1] + noa) / shares
            rep.facts["Value with the plain terminal formula"] = (
                f"{plain:,.2f} a share (final-year FCFE x (1+g) / (Ke - g)); the model's {vps:,.2f} uses "
                + ("net income x (1+g) x (1 - g / return on new equity)" if "tb_roe" in D else "the terminal bridge"))
        except Exception:              # noqa: BLE001
            pass
        if noa:
            rep.facts["Non-operating assets added"] = (f"{noa:,.1f} ($ millions), {noa / shares:,.2f} a share; value "
                                                       f"without them {vps - noa / shares:,.2f}")
        base_value = value
        value = lambda k, gg: base_value(k, gg) + noa / shares                   # noqa: E731
        if abs(value(ke, g) - vps) > max(0.01, 0.001 * abs(vps)):
            return                                                               # layout changed: say nothing

        def solve(f, lo, hi):
            flo = f(lo)
            if flo * f(hi) > 0:
                return None
            for _ in range(80):
                mid = (lo + hi) / 2
                if (f(mid) > 0) == (flo > 0):
                    lo, flo = mid, f(mid)
                else:
                    hi = mid
            return (lo + hi) / 2
        g_imp = solve(lambda gg: value(ke, gg) - price, -0.10, ke - 0.0005)
        k_imp = solve(lambda k: value(k, g) - price, g + 0.0005, 0.60)
        rep.facts["Reverse DCF (what the price implies)"] = (
            f"at {price:,.2f}: terminal growth {'n/a' if g_imp is None else f'{g_imp:.2%}'} with Ke held at {ke:.2%}, "
            f"or Ke {'n/a' if k_imp is None else f'{k_imp:.2%}'} with g held at {g:.2%}; the model uses {g:.2%} and "
            f"{ke:.2%}")
    except Exception:                  # noqa: BLE001 - a display line never blocks the check
        return


class Values:
    """Recalculated values, addressed the way the builder lays the sheets out."""

    def __init__(self, b, path):
        self.b = b
        self.wb = openpyxl.load_workbook(path, data_only=True)

    def get(self, key, row, col):
        return self.wb[TITLES[key]].cell(row, col).value

    def line(self, key, name, cols):
        return [self.get(key, self.b.rows[key][name], c) for c in cols]

    def errors(self):
        found = []
        for ws in self.wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    v = cell.value
                    if isinstance(v, str) and (v in ERRORS or v.startswith("Err:")):
                        found.append(f"{ws.title}!{cell.coordinate} {v}")
        return found


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def fmt(v, d=1):
    return f"{v:,.{d}f}" if num(v) else repr(v)


def role_line(m, section, role):
    for ln in m.get(section, {}).get("lines", []):
        if ln.get("role") == role:
            return ln["name"]
    return None


# ---------------------------------------------------------------- value checks (base case)
def value_checks(b, V, rep):
    m = b.m
    allc, years = b.hcols + b.fcols, b.hist + b.fcst
    errs = V.errors()
    rep.verdict("No formula errors", "design", errs, "0 errors after recalculation")

    bs = m["balance_sheet"]
    ta, tle = V.line("BS", bs["total_assets_line"], allc), V.line("BS", bs["total_liabilities_and_equity_line"], allc)
    off = [f"{y}: assets {fmt(a)} vs liabilities and equity {fmt(e)}" for y, a, e in zip(years, ta, tle)
           if not (num(a) and num(e) and abs(a - e) < BALANCE_TOL)]
    rep.verdict("Balance sheet balances, every year", "5", off, f"{len(years)} years, history and forecast")

    # history ties to reported 10-K figures
    ties, anchors = [], 0
    for key in expr_sheet_keys(m):
        for ln in m.get(key_section(key), {}).get("lines", []):
            reported = ln.get("reported")
            if not reported:
                continue
            if len(reported) != b.nh:
                ties.append(f"{TITLES[key]} / {ln['name']}: {len(reported)} reported values for {b.nh} years")
                continue
            got = V.line(key, ln["name"], b.hcols)
            base_tol = ln.get("tolerance", TIE_TOL.get(ln.get("format", "num"), 2.0))
            for y, g, r in zip(b.hist, got, reported):
                if r is None:
                    continue
                anchors += 1
                if not num(g) or abs(g - r) > base_tol + 0.0001 * abs(r):
                    ties.append(f"{TITLES[key]} / {ln['name']} {y}: model {fmt(g, 2)} vs reported {fmt(r, 2)}")
    links = 0
    for key in b.expr_sheets:
        for ln in m.get(key_section(key), {}).get("lines", []):
            target = ln.get("ties_to")
            if not target:
                continue
            targets = target if isinstance(target, list) else [target]
            sign = ln.get("ties_sign", 1)
            parts, bad = [], False
            for t in targets:
                tkey, tname = t.split(":", 1)
                if tname not in b.rows.get(tkey, {}):
                    ties.append(f"{TITLES[key]} / {ln['name']}: ties_to {t} does not exist")
                    bad = True
                    break
                parts.append(V.line(tkey, tname, b.hcols + b.fcols))
            if bad:
                continue
            mine = V.line(key, ln["name"], b.hcols + b.fcols)
            label = " + ".join(targets) + (" (sign flipped)" if sign == -1 else "")
            for i, (y, g) in enumerate(zip(b.hist + b.fcst, mine)):
                vals = [p_[i] for p_ in parts]
                t = sign * sum(v for v in vals if num(v)) if all(num(v) for v in vals) else None
                forecast = i >= b.nh
                if forecast and not (num(g) and num(t)):
                    continue                 # forecast columns are compared where both sides exist
                links += 1
                if not (num(g) and num(t) and abs(g - t) <= 2 + 0.0001 * abs(t)):
                    ties.append(f"{TITLES[key]} / {ln['name']} {y}: {fmt(g)} vs {label} {fmt(t)}")
    anchors += links
    if anchors == 0 and not ties:
        rep.fail("History ties to reported figures", "5",
                 "no line carries reported values; add the 10-K totals (revenue, operating income, pretax, net "
                 "income, total assets, total equity) as `reported`")
    else:
        rep.verdict("History ties to reported figures", "5", ties,
                    f"{anchors - links} reported figures and {links} cross-sheet links tie")

    # revenue on the income statement equals the revenue build
    is_rev, rev_tot = role_line(m, "income_statement", "revenue"), role_line(m, "revenue", "total_revenue")
    if is_rev and rev_tot:
        a, t = V.line("IS", is_rev, allc), V.line("Rev", rev_tot, allc)
        off = [f"{y}: income statement {fmt(x)} vs revenue build {fmt(z)}" for y, x, z in zip(years, a, t)
               if not (num(x) and num(z) and abs(x - z) <= 2 + 0.0001 * abs(x))]
        rep.verdict("Revenue build sums to income statement revenue", "3", off, "every year")
    else:
        rep.warn("Revenue build sums to income statement revenue", "3",
                 "tag the income statement line `role: revenue` and the revenue total `role: total_revenue`")

    # 0.17a: income statement operating income equals the Revenue sheet's operating income, every forecast year
    is_oi = role_line(m, "income_statement", "operating_income")
    oi_names, _ = operating_income_link(m)
    if is_oi and oi_names:
        mine = V.line("IS", is_oi, b.fcols)
        best = None
        for n in oi_names:
            theirs = V.line("Rev", n, b.fcols)
            off = [f"{y}: income statement {fmt(x)} vs Rev:{n} {fmt(z)}" for y, x, z in zip(b.fcst, mine, theirs)
                   if not (num(x) and num(z) and abs(x - z) <= 2 + 0.0001 * abs(z))]
            if best is None or len(off) < len(best[1]):
                best = (n, off)
        rep.verdict("Operating income ties to the Revenue sheet", "0.17a", best[1],
                    f"income statement = Rev:{best[0]}, every forecast year")

    # cash: opening, roll-forward, closing, sign
    cash = role_line(m, "balance_sheet", "cash")
    opening, net, closing = (V.line("CF", k, b.fcols) for k in ("Opening cash", "Net cash flow", "Closing cash"))
    bs_cash = V.line("BS", cash, allc)
    prob = []
    last = bs_cash[b.nh - 1]
    if not (num(opening[0]) and num(last) and abs(opening[0] - last) < BALANCE_TOL):
        prob.append(f"{b.fcst[0]} opening cash {fmt(opening[0])} vs {b.hist[-1]} balance sheet {fmt(last)}")
    for i, y in enumerate(b.fcst):
        o, n_, c_ = opening[i], net[i], closing[i]
        if not (num(o) and num(n_) and num(c_) and abs(o + n_ - c_) < BALANCE_TOL):
            prob.append(f"{y}: opening {fmt(o)} + net {fmt(n_)} != closing {fmt(c_)}")
        if i and not (num(o) and abs(o - closing[i - 1]) < BALANCE_TOL):
            prob.append(f"{y}: opening cash is not last year's closing")
        if not (num(c_) and num(bs_cash[b.nh + i]) and abs(c_ - bs_cash[b.nh + i]) < BALANCE_TOL):
            prob.append(f"{y}: balance sheet cash {fmt(bs_cash[b.nh + i])} vs closing cash {fmt(c_)}")
    rep.verdict("Cash rolls forward into the balance sheet", "5", prob, "opening + net cash flow = closing = balance "
                "sheet cash, every forecast year")
    neg = [f"{y}: {fmt(c_)}" for y, c_ in zip(b.fcst, closing) if not num(c_) or c_ < 0]
    rep.verdict("Cash never negative", "5", neg, f"lowest closing cash {fmt(min(x for x in closing if num(x)))}")
    # v1.5: the credit line is a bear-case safety valve with no interest (it would make the workbook circular). A
    # base case that draws on it borrows for free, which overstates FCFE (AMZN v1.4 run c: 2026 FCFE -122.6B and
    # cash at zero, passed with warnings). The base case must fund itself: debt issued at a rate, lower buybacks,
    # or a different capex path.
    long_run_checks(rep, b, V, m)
    steady_checks(rep, b, V, m)
    run_consistency_checks(rep, b, V, m)
    cl = next((ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("role") == "credit_line"), None)
    if cl:
        drawn = V.line("BS", cl, b.fcols)
        used = [f"{y}: {fmt(x)}" for y, x in zip(b.fcst, drawn) if num(x) and x > 1]
        rep.verdict("Base case does not draw the credit line", "0.9", used,
                    "no draw in the base case (it carries no interest; only scenarios may use it)")

    # equity lines on the balance sheet come from the changes-in-equity sheet
    roles = {ln.get("role"): ln["name"] for ln in bs["lines"] if ln.get("role")}
    pairs = [("retained_earnings", "Closing retained earnings"), ("treasury_stock", "Treasury stock"),
             ("apic", "Additional paid-in capital")]
    prob = []
    for role, eq_name in pairs:
        a, e = V.line("BS", roles[role], b.fcols), V.line("Eq", eq_name, b.fcols)
        prob += [f"{roles[role]} {y}: {fmt(x)} vs {eq_name} {fmt(z)}" for y, x, z in zip(b.fcst, a, e)
                 if not (num(x) and num(z) and abs(x - z) < BALANCE_TOL)]
    rep.verdict("Equity lines tie to Changes in Equity", "5", prob, "retained earnings, treasury stock, APIC")

    # shares
    prob = []
    for name in ("Share count", "Price per share"):
        prob += [f"{name} {y}: {fmt(v, 2)}" for y, v in zip(b.fcst, V.line("Eq", name, b.fcols))
                 if not (num(v) and v > 0)]
    bought = V.line("Eq", "Shares repurchased", b.fcols)
    prob += [f"Shares repurchased {y}: {fmt(v, 2)}" for y, v in zip(b.fcst, bought) if not (num(v) and v >= 0)]
    basic, dil = role_line(m, "income_statement", "shares_basic"), role_line(m, "income_statement", "shares_diluted")
    if basic and dil:
        pairs = zip(years, V.line("IS", basic, allc), V.line("IS", dil, allc))
        prob += [f"{y}: diluted {fmt(d_, 2)} < basic {fmt(s_, 2)}" for y, s_, d_ in pairs
                 if not (num(s_) and num(d_) and d_ >= s_)]
        rep.verdict("Share counts are sensible (diluted >= basic)", "5", prob, "every year")
    else:
        rep.verdict("Share counts are sensible", "5", prob, "positive share count and buyback price")
        rep.warn("Diluted >= basic shares", "5", "no `shares_basic` / `shares_diluted` lines on the income statement")

    # cost of equity, rule 0.2
    K = b.rows["Ke"]
    est = {n: (V.get("Ke", K[f"ke_{n}"], KE_VALUE), V.get("Ke", K[f"ke_{n}"], KE_VALUE + 1)) for n in ("forward", "comparable",
                                                                                     "historical")}
    avail = {n: e for n, (e, w) in est.items() if num(e) and not (n == "forward" and e == 0 and w == 0)}
    # a forward Ke built on more than 15% EPS growth is not an estimate of the cost of equity (AMZN run, Dec 2026:
    # 19% growth gave a forward beta of 3.3 and a 26.8% Ke, which moved the median and pushed the peer Ke out).
    # It stays on the sheet at weight 0 but leaves the median.
    g_fw = ((m.get("cost_of_equity") or {}).get("forward_beta") or {}).get("eps_growth")
    fw_out = isinstance(g_fw, (int, float)) and g_fw > 0.15 and "forward" in avail
    if fw_out:
        avail.pop("forward")
        if num(est["forward"][1]) and est["forward"][1] > 0:
            rep.fail("Forward Ke out of the median", "0.2",
                     f"forward Ke uses {g_fw:.1%} EPS growth as perpetual; give it weight 0")
    med = statistics.median(avail.values()) if avail else None
    # v1.9 (rule 0.2b, Sravan Dec 8 2026): distance from the median no longer zeroes an estimate (AAPL v1.8: the
    # forward 7.2% was dropped while two estimates near 12-13% kept 50/50). A far estimate gets half weight by
    # default; other weights are Claude's judgement and need weights_reason.
    kk = m.get("cost_of_equity") or {}
    wmax = max([w for n, (e, w) in est.items() if n in avail and num(w)] or [0])
    judged = str(kk.get("weights_reason", "")).strip() and kk.get("weights") != "auto"
    # v1.13: with automatic weights the builder has already applied the rule (lead 60/30/10, half weight beyond 2
    # points). The test below compared a halved lead weight with the largest weight and failed on it (COST and CAT,
    # Dec 8 2026): a correct model had to switch to typed weights to pass. Automatic weights are the rule.
    auto_w = kk.get("weights") == "auto"
    wsum = sum(w for n, (e, w) in est.items() if num(w)) or 1.0
    if abs(wsum - 1) > 0.01:      # typed weights such as 1 / 3 / 3 are shares, not percentages
        est = {n: (e, (w / wsum if num(w) else w)) for n, (e, w) in est.items()}
        wmax = max([w for n, (e, w) in est.items() if n in avail and num(w)] or [0])
    far = [f"{n} {e:.2%} is {abs(e - med):.2%} from the median {med:.2%}, weighted {w:.0%}"
           for n, (e, w) in est.items() if n in avail and abs(e - med) > 0.02 and num(w) and w > 0.5 * wmax + 0.01]
    prob = [] if (judged or auto_w) else [x + " (default: half the weight of the others; or give weights_reason)"
                                          for x in far]
    if judged and far:
        rep.warn("Ke weights are a stated judgement", "0.2", "; ".join(far) + f": {str(kk['weights_reason'])[:200]}")
    bad_peers = [str(p_.get("ticker")) for p_ in kk.get("comparable_peers") or []
                 if isinstance(p_.get("weight"), (int, float)) and not str(p_.get("weight_reason", "")).strip()]
    rep.verdict("Peer beta weights carry a reason", "0.2", [f"{t}: `weight` needs `weight_reason`" for t in bad_peers],
                "automatic (half weight more than 0.3 from the peer median)" if kk.get("peer_weights", "auto") == "auto"
                else f"peer_weights: {kk.get('peer_weights')}")
    sp_ = kk.get("sp500") or {}
    if str(sp_.get("growth_basis", "")).lower() == "lteg":
        miss = [f for f in ("growth_quote", "growth_asof") if not str(sp_.get(f, "")).strip()]
        rep.verdict("S&P 500 growth is quoted and dated", "0.3",
                    [f"sp500.{f} is missing: copy the line that states the figure, and its date" for f in miss],
                    f"as of {sp_.get('growth_asof')}: {str(sp_.get('growth_quote'))[:120]}")
        if not miss and kk.get("weights") == "auto":
            # v1.15: 11.0%, 12.5%, 12.9%, 13.0% and 20.2% were all cited as "the" figure in one test round
            import rules as _rules
            pub = _rules.standard_sources([sp_.get("growth_quote"), sp_.get("growth_publisher"), sp_.get("source")],
                                          _rules.GROWTH_SOURCES)
            if pub:
                rep.passed("S&P 500 growth comes from a standard source", "0.3", pub[0])
            else:
                rep.warn("S&P 500 growth comes from a standard source", "0.3",
                         "name the publisher in `growth_quote` or `growth_publisher`: Yardeni's S&P 500 LTEG first, "
                         "then FactSet, then LSEG; other publishers give figures several points apart")
    cap_ = sp_.get("growth_cap", 0.15)
    if isinstance(sp_.get("eps_growth"), (int, float)) and isinstance(cap_, (int, float)) \
            and not isinstance(cap_, bool) and sp_["eps_growth"] > cap_:
        rep.passed("S&P 500 growth capped", "0.2", f"{sp_['eps_growth']:.1%} cited; {cap_:.0%} used in the implied "
                   "market return (growth above it is not growth forever)")
    # v1.10 (rule 0.2c): the main value keeps the historical premium; today's implied premium is a cited second line
    et_ = kk.get("erp_today") or {}
    stale = None
    try:    # v1.13: one CAT run used July's premium in December; the figure is restated every month
        import datetime as _dt
        import rules as _rules
        vd_ = str((m.get("company") or {}).get("valuation_date", "today"))
        ref = _dt.date.today() if vd_.lower() in ("today", "none", "") else _dt.date.fromisoformat(vd_[:10])
        asof_ = str(et_.get("asof", "")).strip()
        asof_d = _dt.date.fromisoformat(asof_[:10] if len(asof_) >= 10 else asof_[:7] + "-01")
        if (ref - asof_d).days > _rules.PREMIUM_MAX_AGE:
            stale = (f"erp_today is dated {asof_}, {(ref - asof_d).days} days before the valuation date {ref}. Use "
                     f"Damodaran's implied premium for the first of the current month (at most "
                     f"{_rules.PREMIUM_MAX_AGE} days old)")
    except Exception:                  # noqa: BLE001 - an unreadable date is caught by the cited check below
        if isinstance(et_.get("value"), (int, float)) and str(et_.get("asof", "")).strip():
            stale = f"erp_today.asof {et_.get('asof')!r} is not a date; write it as YYYY-MM-DD"
    if stale and kk.get("weights") == "auto":
        rep.fail("Today's implied premium is current", "0.2", stale)
    if isinstance(et_.get("value"), (int, float)) and str(et_.get("asof", "")).strip() \
            and str(et_.get("source", "")).strip():
        (rep.passed if 0.03 <= et_["value"] <= 0.065 else rep.warn)(
            "Today's implied premium is cited", "0.2",
            f"{et_['value']:.2%} as of {et_['asof']} ({et_['source']}); main premium {kk.get('erp', 0):.2%}"
            + ("" if 0.03 <= et_["value"] <= 0.065 else ": outside 3-6.5%, check the figure"))
        if kk.get("weights") == "auto":
            # v1.16: eight runs on one day used four different figures for "today's premium"
            ok_h, prob_h = _rules.premium_headline(et_)
            why_h = str(et_.get("basis_reason", "")).strip()
            if ok_h:
                rep.passed("Today's premium is Damodaran's headline figure", "0.26",
                           f"{et_['value']:.2%}, trailing 12 month with adjusted payout")
            elif why_h:
                rep.warn("Today's premium is Damodaran's headline figure", "0.26",
                         f"{et_['value']:.2%} is another figure, because: {why_h[:200]}")
            else:
                rep.fail("Today's premium is Damodaran's headline figure", "0.26", prob_h
                         + ". If the page cannot be read, say so in `erp_today.basis_reason`")
    elif kk.get("weights") == "auto":
        rep.fail("Today's implied premium is cited", "0.2",
                 "set `cost_of_equity.erp_today: {value, asof, source}`: Damodaran's implied equity risk premium for "
                 "the S&P 500 (his home page states it for the first of each month). The main value keeps `erp` "
                 "(historical 6.5%); the workbook shows the cost of equity and value at today's premium beside it")
    if kk.get("weights") == "auto":       # rule 0.2b: which beta leads, from two fixed tests
        lead, tests = str(kk.get("lead", "")).lower(), kk.get("lead_tests") or {}
        st, ch = tests.get("stable_mature"), tests.get("business_or_debt_changed")
        if lead not in ("historical", "comparable") or not isinstance(st, bool) or not isinstance(ch, bool) \
                or not str(kk.get("lead_reason", "")).strip():
            rep.fail("The lead beta fits the company", "0.2",
                     "set `cost_of_equity.lead` (historical = the company's own past beta, for a stable, mature "
                     "business; comparable = the sector beta, when the business or its debt has changed or the "
                     "history is short), `lead_tests: {stable_mature: true/false, business_or_debt_changed: "
                     "true/false}` and `lead_reason`. The forward estimate is the cross-check")
        else:
            want = "historical" if st and not ch else "comparable"
            txt = (f"stable and mature {'yes' if st else 'no'}, business or debt changed {'yes' if ch else 'no'} "
                   f"-> tests say {want}; model leads with {lead}: {str(kk['lead_reason'])[:160]}")
            (rep.passed if want == lead else rep.warn)("The lead beta fits the company", "0.2", txt)
            # v1.13: the same two tests answered from the model's own figures (history, plus the debt the forecast
            # adds in its first two years). Two CRM runs answered them in opposite ways.
            try:
                import rules as _rules
                rv_n = role_line(m, "revenue", "total_revenue")
                ni_n = m["income_statement"]["net_income_line"]
                dl = [ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("debt")
                      and ln.get("role") != "credit_line"]
                cols_ = b.hcols + b.fcols[:2]
                dt_ = [sum(x for x in col if num(x)) for col in zip(*[V.line("BS", d_, cols_) for d_ in dl])] \
                    if dl else []
                bd_ = (kk.get("beta_data") or {}).get("months")
                auto_t, evid = _rules.lead_tests_auto(
                    V.line("Rev", rv_n, b.hcols) if rv_n else [], V.line("IS", ni_n, b.hcols), dt_,
                    V.line("BS", m["balance_sheet"]["total_assets_line"], b.hcols),
                    len(bd_) - 1 if bd_ else None)
                diff = [f"{k.replace('_', ' ')}: figures say {'yes' if auto_t[k] else 'no'}, model says "
                        f"{'yes' if tests.get(k) else 'no'}" for k in ("stable_mature", "business_or_debt_changed")
                        if isinstance(auto_t.get(k), bool) and auto_t[k] != tests.get(k)]
                why_t = str(kk.get("lead_tests_reason", "")).strip()
                if not diff:
                    rep.passed("Lead beta tests match the figures", "0.2", evid)
                elif why_t:
                    rep.warn("Lead beta tests match the figures", "0.2",
                             "; ".join(diff) + f" ({evid}). Reason given: {why_t[:200]}")
                else:
                    rep.fail("Lead beta tests match the figures", "0.2",
                             "; ".join(diff) + f" ({evid}). Use the answers the figures give, or keep yours and say "
                             "why in `cost_of_equity.lead_tests_reason`")
            except Exception:                  # noqa: BLE001
                pass
    rep.verdict("Ke weights follow rule 0.2", "0.2", prob,
                ", ".join(f"{n} {e:.2%} w {w:.0%}" for n, (e, w) in est.items() if num(e)) + f"; median {med:.2%}"
                + (" of comparable and historical (forward left out: growth above 15%)" if fw_out else ""))
    live = [w for n, (e, w) in est.items() if n in avail and num(w) and w > 0]
    if live and max(live) - min(live) > 0.01 and m["cost_of_equity"].get("weights") != "auto" \
            and not str(m["cost_of_equity"].get("weights_reason", "")).strip():
        rep.warn("Ke weights", "0.2", "weights are unequal and no weights_reason is given")

    D = b.rows["DCF"]
    ke, g = V.get("DCF", D["Cost of equity"], 2), V.get("DCF", D["Terminal growth rate"], 2)
    price = V.get("DCF", D["Current price"], 2)
    vps, tgt, tvs = (V.get("DCF", D[k], 2) for k in ("Value per share", "12-month target", "TV share"))
    # v1.10 (Sravan, Dec 8 2026): show the value both ways, beside what analysts use for this company
    ar = (m.get("cost_of_equity") or {}).get("analyst_range") or {}
    lo_, hi_ = ar.get("low"), ar.get("high")
    if (m.get("cost_of_equity") or {}).get("weights") == "auto":
        # v1.13: the range is the lowest and highest published cost of equity, each figure listed with its source
        try:
            import rules as _rules
            e_lo, e_hi, e_prob = _rules.analyst_estimates(ar)
            if not e_prob and e_lo is not None and all(isinstance(x, (int, float)) for x in (lo_, hi_)) \
                    and (abs(lo_ - e_lo) > 0.0005 or abs(hi_ - e_hi) > 0.0005):
                e_prob = [f"low/high {lo_:.2%}-{hi_:.2%} are not the lowest and highest listed "
                          f"({e_lo:.2%}-{e_hi:.2%}); leave low and high out and the compiler fills them"]
            kinds = [str(e.get("kind", "")).lower() for e in ar.get("estimates") or [] if isinstance(e, dict)]
            if not e_prob:
                whos = [e.get("who") for e in ar.get("estimates") or [] if isinstance(e, dict)
                        and str(e.get("kind", "")).lower() == "ke"]
                std = _rules.standard_sources(whos, _rules.KE_SOURCES)
                why_src = str(ar.get("sources_reason", "")).strip()
                if len(std) >= 2:
                    rep.passed("Analyst figures come from the standard sources", "0.2", ", ".join(std))
                else:
                    rep.warn("Analyst figures come from the standard sources", "0.2",
                             f"{len(std)} of {', '.join(_rules.KE_SOURCES)} listed as a cost of equity (kind: ke); two "
                             f"runs that read different sites report different ranges"
                             + (f"; reason: {why_src[:160]}" if why_src else ""))
            rep.verdict("Analyst cost of equity figures are listed", "0.2", e_prob,
                        f"{len(kinds)} published figures ({kinds.count('ke')} cost of equity, {kinds.count('wacc')} "
                        f"WACC): " + ", ".join(f"{str(e.get('who'))[:30]} {e.get('value'):.2%}"
                                               for e in (ar.get("estimates") or [])[:6]) if not e_prob else "")
        except Exception:                  # noqa: BLE001
            pass
    ke_t = V.get("Ke", K["ke_today"], KE_VALUE) if "ke_today" in K else None
    vps_t = V.get("Ke", K["vps_today"], KE_VALUE) if "vps_today" in K else None
    if num(ke_t) and num(vps_t):
        rep.facts["At today's market premium"] = (f"cost of equity {ke_t:.2%}, value per share {vps_t:,.2f} "
                                                   f"(main: {ke:.2%}, {vps:,.2f})")
    elif "vps_today" in K:
        rep.fail("Value at today's premium computes", "0.2", f"cost of equity {ke_t}, value {vps_t}")
    # v1.14 (Sravan, Dec 8 2026): the value is shown as a range and the rating reads both ends
    tgt_t = V.get("Ke", K["tgt_today"], KE_VALUE) if "tgt_today" in K else None
    if num(tgt_t) and num(tgt) and num(price):
        lo_v, hi_v = min(tgt, tgt_t), max(tgt, tgt_t)
        where = "below the range" if price < lo_v else "above the range" if price > hi_v else "inside the range"
        rep.facts["12-month value range"] = (f"{lo_v:,.2f} to {hi_v:,.2f} (6.5% premium to today's premium); "
                                             f"price {price:,.2f} is {where}")
        try:    # v1.16 (NKE live): a price inside the range with DO NOT BUY read as a contradiction
            dy = V.get("Cover", b.rows["Cover"]["Dividend Yield"], COVER_VALUE) if "Dividend Yield" in b.rows["Cover"] else 0
            dy = dy if num(dy) else 0
            r_main, r_today = tgt / price - 1 + dy, tgt_t / price - 1 + dy
            rep.facts["Rating test"] = (
                f"expected 12-month return (value change plus dividend yield) against the cost of equity: "
                f"{r_main:+.1%} vs {ke:.2%} at the 6.5% premium ({'clears' if r_main >= ke else 'falls short'}); "
                f"{r_today:+.1%} vs {ke_t:.2%} at today's premium ({'clears' if r_today >= ke_t else 'falls short'}). "
                f"The rating asks whether the stock earns its cost of equity, so a price inside the value range can "
                f"still be DO NOT BUY")
        except Exception:              # noqa: BLE001
            pass
    elif "tgt_today" in K:
        rep.fail("12-month value at today's premium computes", "0.2", f"value {tgt_t}")
    if all(isinstance(x, (int, float)) for x in (lo_, hi_)) and num(ke) and str(ar.get("source", "")).strip():
        def inside(x):
            return num(x) and lo_ - 0.005 <= x <= hi_ + 0.005
        txt = (f"analysts {lo_:.1%}-{hi_:.1%} ({str(ar.get('who', ''))[:120]}, as of {ar.get('asof', '?')}, "
               f"{ar['source']}); main Ke {ke:.2%} {'inside' if inside(ke) else 'outside'}"
               + (f"; at today's premium {ke_t:.2%} {'inside' if inside(ke_t) else 'outside'}" if num(ke_t) else ""))
        why_ = str(ar.get("outside_reason", "")).strip()
        if inside(ke) or inside(ke_t):
            rep.passed("Cost of equity beside the analyst range", "0.2", txt)
        else:
            rep.warn("Cost of equity beside the analyst range", "0.2",
                     txt + (f"; reason: {why_[:200]}" if why_ else ". Neither figure is in the range: check the lead "
                            "beta and the inputs, or say why in `analyst_range.outside_reason`"))
        rep.facts["Analyst cost of equity range"] = f"{lo_:.1%}-{hi_:.1%}"
    elif (m.get("cost_of_equity") or {}).get("weights") == "auto":
        rep.fail("Cost of equity beside the analyst range", "0.2",
                 "cite what analysts use: `cost_of_equity.analyst_range: {low, high, who, asof, source}` from at "
                 "least two named, dated sources (a cost of equity; or a WACC with the note that Ke sits above it)")
    if not (num(g) and num(ke) and g < ke):
        rep.fail("Terminal growth below Ke", "0.4", f"g {g} vs Ke {ke}")
    elif 0.03 < g <= 0.04 and str((m.get("dcf") or {}).get("terminal_growth_reason", "")).strip():
        # v1.11: up to 4% for a business with durable growth above the economy (the professor's AAPL model uses 4%)
        rep.passed("Terminal growth in 2-4% and below Ke", "0.4",
                   f"g {g:.2%} (above 3%: {str(m['dcf']['terminal_growth_reason'])[:160]}), Ke {ke:.2%}")
    elif not 0.02 <= g <= 0.03:
        rep.warn("Terminal growth in 2-3%", "0.4", f"g = {g:.2%}")
    else:
        rep.passed("Terminal growth in 2-3% and below Ke", "0.4", f"g {g:.2%}, Ke {ke:.2%}")
    g0 = (m.get("dcf") or {}).get("terminal_growth_default")
    if num(g) and isinstance(g0, (int, float)):
        # v1.15: terminal growth starts from a figure computed from the revenue history; a different one is shown
        basis = str((m.get("dcf") or {}).get("terminal_growth_basis", ""))
        if abs(g - g0) > 0.0005:
            rep.warn("Terminal growth follows the revenue history", "0.4",
                     f"g {g:.2%} vs {basis}; reason: {str((m.get('dcf') or {}).get('terminal_growth_reason', ''))[:160]}")
        else:
            rep.passed("Terminal growth follows the revenue history", "0.4", basis)
    ok_val = num(vps) and num(tgt) and vps > 0 and tgt > 0
    if not ok_val:
        rep.fail("Valuation produces a positive value", "4", f"value {vps}, target {tgt}")
    else:
        rep.passed("Valuation produces a positive value", "4", f"value {vps:.2f}, 12-month target {tgt:.2f}")

    reverse_dcf(rep, b, V, D, m, ke, g, price, vps)
    noa = (m.get("dcf") or {}).get("non_operating_assets") or []
    if noa:
        bad = [str(x.get("name", "?")) for x in noa if not (isinstance(x.get("value_musd"), (int, float))
               and str(x.get("reason", "")).strip() and str(x.get("source", "")).strip())]
        rep.verdict("Non-operating assets are cited", "0.19", [f"{n}: needs value_musd, reason and source"
                                                                for n in bad],
                    "; ".join(f"{x.get('name')}: {'added' if x.get('include') else 'shown, not added'}" for x in noa))
        # v1.8 (Sravan, Dec 7 2026): adding a stake stays Claude's call on each run, but two AMZN runs on v1.7 made
        # opposite calls on the same facts ($13.29 a share). The same three tests every run; the tests suggest, Claude
        # decides, and a call against the tests carries its reason.
        try:
            shares = V.get("DCF", D["Shares, current (millions)"], 2)
            tot_noa = V.get("DCF", D["noa_total"], 2) if "noa_total" in D else 0
            core = vps - (tot_noa / shares if num(tot_noa) and num(shares) and shares else 0)
            missing, against, agree = [], [], []
            # v1.16: whether a stake's earnings are in the forecast is read from the model, not asserted. An income
            # statement line for equity income or investment gains that is not zero in the forecast puts them in.
            auto_inf, auto_txt = None, ""
            try:
                import rules as _r16
                pat16 = re.compile(_r16.STAKE_INCOME, re.I)
                inc_l = [ln["name"] for ln in m["income_statement"]["lines"] if not ln.get("header")
                         and pat16.search(ln["name"]) and ln["name"] in b.rows.get("IS", {})]
                if inc_l:
                    tot16 = [sum(abs(v) for v in V.line("IS", n_, b.fcols) if num(v)) for n_ in inc_l]
                    auto_inf = any(t > 0.5 for t in tot16)
                    auto_txt = "; ".join(f"`{n_}` forecast {'is not zero' if t > 0.5 else 'is zero'}"
                                         for n_, t in zip(inc_l, tot16))
            except Exception:          # noqa: BLE001
                pass
            for x in noa:
                nm, val = str(x.get("name", "?")), x.get("value_musd")
                inf = x.get("earnings_in_forecast")
                if isinstance(inf, bool) and auto_inf is not None and inf != auto_inf:
                    if str(x.get("earnings_reason", "")).strip():
                        rep.warn("Stake earnings read from the forecast", "0.26",
                                 f"{nm}: earnings_in_forecast {str(inf).lower()} although {auto_txt}; reason: "
                                 f"{str(x['earnings_reason'])[:160]}")
                    else:
                        against.append(f"{nm}: earnings_in_forecast is {str(inf).lower()}, but {auto_txt}. Set it to "
                                       f"{str(auto_inf).lower()}, or say in `earnings_reason` why this stake's "
                                       f"earnings are {'not ' if auto_inf else ''}in the forecast")
                        continue
                if not isinstance(inf, bool) or not isinstance(val, (int, float)) or not num(shares) or not shares:
                    missing.append(nm)
                    continue
                basis = str(x.get("basis", "")).lower()
                share = val / shares / core if core else 0
                # v1.17 (NVDA live): two stakes of 1.8% and 1.5% of value were each "not material" in one run and
                # 2.5% "material" in the other. Stakes are judged together: when everything listed adds up to 2% of
                # the value without them, each one is material.
                all_ = sum(abs(y["value_musd"]) for y in noa if isinstance(y.get("value_musd"), (int, float)))
                share_all = all_ / shares / core if core else 0
                t1, t2, t3 = (not inf), basis in ("filing", "disclosed_stake"), max(share, share_all) >= 0.02
                suggest = t1 and t2 and t3
                txt = (f"{nm}: outside the forecast {'yes' if t1 else 'no'}, filing value {'yes' if t2 else 'no'}, "
                       f"material {'yes' if t3 else 'no'} ({share:.1%} of value, {share_all:.1%} with the other stakes) -> tests say "
                       f"{'add' if suggest else 'do not add'}; model {'adds' if x.get('include') else 'does not add'}")
                if bool(x.get("include")) == suggest:
                    agree.append(txt)
                elif str(x.get("override_reason", "")).strip():
                    agree.append(txt + f" (your call: {str(x['override_reason'])[:140]})")
                    rep.warn("Non-operating asset call differs from the three tests", "0.19a", txt)
                else:
                    against.append(txt + ". Follow the tests, or give `override_reason`")
            rep.verdict("Non-operating assets pass the three tests", "0.19a",
                        [f"{n}: set `earnings_in_forecast: true/false` (are its earnings, dividends or gains already "
                         f"in the forecast FCFE?)" for n in missing] + against, "; ".join(agree))
        except Exception:              # noqa: BLE001
            pass
    # v1.16: every material stake the newest filing shows gets a call (added or shown), so two runs differ only by a
    # stated judgment and never because one of them did not look
    try:
        cands = (m.get("dcf") or {}).get("stake_candidates") or []
        if cands and num(vps) and vps > 0:
            import rules as _r16
            shares_ = V.get("DCF", D["Shares, current (millions)"], 2)
            listed = [x for x in noa if isinstance(x, dict)]
            big = [c for c in cands if num(c.get("value_musd")) and num(shares_) and shares_
                   and abs(c["value_musd"]) / shares_ / vps >= _r16.MATERIAL_STAKE]
            open_ = [c for c in big if not any(
                str(x.get("name", "")).strip().lower() == str(c["name"]).strip().lower()
                or (num(x.get("value_musd")) and abs(x["value_musd"] - c["value_musd"]) <= 0.01 * abs(c["value_musd"]))
                for x in listed)]
            why_s = str((m.get("dcf") or {}).get("stakes_reason", "")).strip()
            txt = "; ".join(f"{c['name']} {c['value_musd']:,.0f} ({abs(c['value_musd']) / shares_ / vps:.1%} of value)"
                            for c in open_[:4])
            if not big:
                rep.passed("Stakes in the filing each have a call", "0.26", "none at 2% of value or more")
            elif not open_:
                rep.passed("Stakes in the filing each have a call", "0.26",
                           f"{len(big)} at 2% of value or more, each listed under non-operating assets")
            elif why_s:
                rep.warn("Stakes in the filing each have a call", "0.26", f"not listed: {txt}; because: {why_s[:200]}")
            else:
                rep.fail("Stakes in the filing each have a call", "0.26",
                         f"not listed: {txt}. List each under `dcf.non_operating_assets` (include true or false by "
                         f"the three tests), or say in `dcf.stakes_reason` why it is not a stake (it repeats another "
                         f"line, or it is an operating asset)")
    except Exception:                  # noqa: BLE001
        pass

    # ---- warnings, shown for review
    if num(tvs):
        (rep.warn if tvs > 0.75 else rep.passed)("Terminal value share of PV", "5", f"{tvs:.1%} (flag above 75%)")
    policy = m.get("dcf", {}).get("terminal_policy", "constant_leverage")
    if "tb_tfcfe" in D:
        tf, nb, ff = (V.get("DCF", D[k], 2) for k in ("tb_tfcfe", "tb_nb", "tb_fcfe"))
        rep.facts["Terminal bridge"] = (f"{b.fcst[-1]} FCFE {fmt(ff)}, net borrowing {fmt(nb)}; terminal-year FCFE "
                                        f"{fmt(tf)} ({policy.replace('_', ' ')})")
        if policy == "as_is" and num(nb) and num(ff) and abs(nb) > 0.01 * abs(ff):
            rep.warn("Terminal year financing is sustainable", "0.4",
                     f"{b.fcst[-1]} FCFE includes {fmt(nb)} of net borrowing, grown forever; set terminal_policy")
        else:
            rep.passed("Terminal year financing is sustainable", "0.4", policy.replace("_", " "))
        roe = (m.get("dcf") or {}).get("terminal_return_on_equity")
        if "tb_roe" in D:
            rv, rr = V.get("DCF", D["tb_roe"], 2), V.get("DCF", D["tb_rr"], 2)
            ref = V.get("DCF", D["tb_ref"], 2)
            rep.facts["Terminal FCFE"] = (f"net income x (1+g) x (1 - {fmt(rr * 100 if num(rr) else rr)}% reinvestment) "
                                          f"= {fmt(tf)}, at a {fmt(rv * 100 if num(rv) else rv)}% return on new equity; "
                                          f"cash-flow bridge for reference {fmt(ref)}")
            miss = [k for k in ("reason", "source") if not str(roe.get(k, "")).strip()]
            if miss:
                rep.fail("Terminal return on new equity is cited", "0.4", "terminal_return_on_equity needs "
                         + " and ".join(miss))
            elif num(rv) and num(ke) and rv < ke:
                rep.warn("Terminal return on new equity", "0.4",
                         f"{rv:.1%} is below the cost of equity {ke:.1%}: terminal growth destroys value; the reason "
                         "should say why the company earns less than its cost of equity on new investment")
            elif num(rv) and rv > 0.4:
                rep.warn("Terminal return on new equity", "0.4", f"{rv:.1%} is above 40% for new investment forever")
            else:
                rep.passed("Terminal return on new equity", "0.4", f"{rv:.1%}, reinvestment rate {rr:.1%}")
            # v1.5: the default is the 5-year average reported ROE (the draft's figure); a departure of more than
            # 3 points is shown for review with its reason, so runs that differ say why
            dv = roe.get("default_value") if isinstance(roe, dict) else None
            med = roe.get("roe_median") if isinstance(roe, dict) else None
            if num(rv) and num(ke) and isinstance(med, (int, float)):
                # v1.15: the anchor every run starts from (rules.terminal_return_anchor), recomputed with the
                # model's own cost of equity; a choice more than 3 points away is shown with its reason
                import rules as _rules
                anc, how = _rules.terminal_return_anchor(med, ke)
                txt = f"{rv:.1%} vs the anchor {anc:.1%} ({how})"
                if abs(rv - anc) > _rules.RETURN_BAND + 0.0005:
                    rep.warn("Terminal return near its anchor", "0.15a",
                             f"{txt}: {(rv - anc) * 100:+.1f} pts; reason: {str(roe.get('reason', ''))[:160]}")
                else:
                    rep.passed("Terminal return near its anchor", "0.15a", txt)
            elif num(rv) and isinstance(dv, (int, float)):
                if abs(rv - dv) > 0.03:
                    rep.warn("Terminal return near the 5-year average ROE", "0.15a",
                             f"{rv:.1%} vs the 5-year average {dv:.1%} ({(rv - dv) * 100:+.1f} pts); reason: "
                             f"{str(roe.get('reason', ''))[:160]}")
                else:
                    rep.passed("Terminal return near the 5-year average ROE", "0.15a",
                               f"{rv:.1%} vs the 5-year average {dv:.1%}")
        elif str((m.get("dcf") or {}).get("terminal_method", "")) == "cash_flow" and \
                str((m.get("dcf") or {}).get("terminal_method_reason", "")).strip():
            rep.passed("Terminal return on new equity", "0.4", "cash-flow terminal kept: "
                       + str(m["dcf"]["terminal_method_reason"])[:160])
        else:
            rep.fail("Terminal return on new equity", "0.4",
                     "the terminal value is built from a cited return on new equity (Sravan, Dec 6 2026): add "
                     "`dcf.terminal_return_on_equity: {value, reason, source}` (e.g. the 5-year average ROE, or a "
                     "mature peer's), or set `terminal_method: cash_flow` with `terminal_method_reason`")
        if "tb_reinvest" in D and "tb_roe" not in D:
            ratio = V.get("DCF", D["tb_reinvest"], 2)
            # the other side (Sravan, Dec 6 2026, after two AMZN runs at 1.5-1.6x and g 2.5-3%): capex well above
            # depreciation pays for growth the terminal formula never credits, which undervalues the company.
            # The final forecast year should be near steady state, or the model says why not.
            why = str((m.get("dcf") or {}).get("terminal_capex_reason", "")).strip()
            if num(ratio) and ratio > 1.3 and num(g) and g <= 0.03:
                (rep.passed if why else rep.warn)(
                    "Final-year capex near steady state", "0.4",
                    f"capex / depreciation {ratio:.2f}x in {b.fcst[-1]} with terminal growth {g:.1%}: "
                    + (f"kept, because: {why[:200]}" if why else
                       "the terminal value carries growth-level spending forever but credits only terminal growth. "
                       "Bring the final year's capex toward steady state (about depreciation plus growth), or give "
                       "`dcf.terminal_capex_reason`"))
            (rep.warn if num(ratio) and ratio < 1 else rep.passed)(
                "Final-year capex covers depreciation", "0.4",
                f"capex / depreciation {ratio:.2f}x in {b.fcst[-1]}" + (": the terminal year shrinks the asset base"
                                                                        if num(ratio) and ratio < 1 else ""))
    # depreciation must cost something: with operating income fixed by segment margins, a higher depreciation rate
    # only lowers PP&E and so raises FCFE (the AMZN run, Dec 2026: 10% vs 9% of gross PP&E was ~$20B a year)
    dep_name = role_line(m, "schedules", "depreciation")
    rev_name = role_line(m, "revenue", "total_revenue")
    if dep_name and rev_name:
        def mentions(sec, sheet):
            pat = re.compile(r"\{" + re.escape(f"Sch:{dep_name}") + r"(@prev)?\}")
            return any(pat.search(str(ln.get("forecast", "")) + str(ln.get("formula", "")))
                       for ln in m.get(sec, {}).get("lines", []))
        in_oi = mentions("revenue", "Rev") or mentions("income_statement", "IS")
        dep, rev = V.line("Sch", dep_name, b.fcols), V.line("Rev", rev_name, b.fcols)
        share = max((d / r for d, r in zip(dep, rev) if num(d) and num(r) and r), default=0)
        if not in_oi and share > 0.05:
            rep.warn("Depreciation reaches operating income", "0.17a",
                     f"depreciation is up to {share:.1%} of revenue but no revenue or income statement line uses "
                     f"{{Sch:{dep_name}}}: with margins fixing operating income, a higher depreciation rate raises "
                     "FCFE at no cost. Set segment margins on EBITDA and subtract depreciation (SKILL.md step 3)")
        else:
            rep.passed("Depreciation reaches operating income", "0.17a",
                       "operating income is built after depreciation" if in_oi else
                       f"depreciation at most {share:.1%} of revenue (checked above 5%)")
    fcfe = V.line("CF", "FCFE", b.fcols)
    negf = [f"{y} {fmt(v)}" for y, v in zip(b.fcst, fcfe) if num(v) and v < 0]
    (rep.warn if negf else rep.passed)("FCFE positive every year", "5", "; ".join(negf) or "all positive")
    hist_fcfe = role_line(m, "cash_flow_history", "fcfe")
    if hist_fcfe:
        h = [x for x in V.line("RCF", hist_fcfe, b.hcols)[-3:] if num(x)]
        avg = sum(h) / len(h) if h else None
        if avg and avg > 0 and num(fcfe[0]):
            ratio = fcfe[0] / avg
            (rep.warn if not 0.67 <= ratio <= 1.5 else rep.passed)(
                "Forecast FCFE in line with reported history", "0.7",
                f"{b.fcst[0]} derived FCFE {fmt(fcfe[0])} is {ratio:.2f}x the {b.hist[-3]}-{b.hist[-1]} reported "
                f"average {fmt(avg)} (flag outside 0.67-1.5x)")
            rep.facts["FCFE: reported 3-yr avg / first forecast year"] = f"{fmt(avg)} / {fmt(fcfe[0])}"
        steps = []
        for ln in m["cash_flow_history"]["lines"]:
            if not ln.get("forecast") or ln.get("step_check") is False:
                continue
            last, first = V.get("RCF", b.rows["RCF"][ln["name"]], b.last_h), V.line("RCF", ln["name"], b.fcols)[0]
            if num(last) and num(first) and last and not 0.67 <= first / last <= 1.5:
                steps.append(f"{ln['name']}: {b.hist[-1]} {fmt(last, 0)} -> {b.fcst[0]} {fmt(first, 0)} "
                             f"({first / last - 1:+.0%})")
        (rep.warn if steps else rep.passed)("Cash lines step from reported history", "0.7",
                                            "; ".join(steps) + ". Check the driver's reason" if steps
                                            else "first forecast year within 0.67-1.5x of the last reported year")
    else:
        rep.warn("Forecast FCFE in line with reported history", "0.12",
                 "no cash_flow_history section with a `role: fcfe` line; add the 10-K cash flow statement")
    if ok_val and num(price) and price > 0:
        ratio = vps / price
        (rep.warn if not 0.5 <= ratio <= 2 else rep.passed)("Value / price within 0.5-2x", "5", f"{ratio:.2f}x")
    eps = role_line(m, "income_statement", "eps_diluted")
    if eps and num(price):
        e = V.line("IS", eps, b.fcols)
        msgs = []
        if num(e[0]) and e[0] > 0:
            msgs.append(("price / " + b.fcst[0] + " EPS", price / e[0]))
        if num(tgt) and len(e) > 1 and num(e[1]) and e[1] > 0:
            msgs.append(("target / " + b.fcst[1] + " EPS", tgt / e[1]))
        bad = [f"{lab} {x:.1f}x" for lab, x in msgs if not 5 <= x <= 40]
        (rep.warn if bad or not msgs else rep.passed)("Implied P/E within 5-40x", "5",
                                                     "; ".join(bad) if bad else ", ".join(f"{lab} {x:.1f}x"
                                                                                          for lab, x in msgs))
    else:
        rep.warn("Implied P/E within 5-40x", "5", "no `eps_diluted` line on the income statement")

    if is_rev:
        rev = V.line("IS", is_rev, allc)
        if all(num(x) and x > 0 for x in rev):
            hist_cagr = (rev[b.nh - 1] / rev[0]) ** (1 / (b.nh - 1)) - 1
            steps = [f"{years[i]} {rev[i] / rev[i - 1] - 1:+.1%}" for i in range(b.nh, len(rev))
                     if abs(rev[i] / rev[i - 1] - 1 - hist_cagr) > 0.10]
            (rep.warn if steps else rep.passed)("Forecast growth near the 5-year trend", "0.7",
                                                (f"history CAGR {hist_cagr:.1%}; far from it: " + ", ".join(steps))
                                                if steps else f"every forecast year within 10 points of the "
                                                              f"{hist_cagr:.1%} history CAGR")
        oi = role_line(m, "income_statement", "operating_income")
        if oi:
            o = V.line("IS", oi, allc)
            mg = [x / r for x, r in zip(o, rev) if num(x) and num(r) and r]
            if len(mg) == len(allc):
                step = mg[b.nh] - mg[b.nh - 1]
                (rep.warn if abs(step) > 0.03 else rep.passed)(
                    "Operating margin steps smoothly", "0.7",
                    f"{b.hist[-1]} {mg[b.nh - 1]:.1%} -> {b.fcst[0]} {mg[b.nh]:.1%}; {b.fcst[-1]} {mg[-1]:.1%}")
    pre, tax = role_line(m, "income_statement", "pretax_income"), role_line(m, "income_statement", "tax")
    if pre and tax:
        # abs: some statements show the tax charge as a negative number
        rates = [(y, abs(t / p)) for y, p, t in zip(b.fcst, V.line("IS", pre, b.fcols), V.line("IS", tax, b.fcols))
                 if num(p) and num(t) and p]
        bad = [f"{y} {r:.1%}" for y, r in rates if not 0.10 <= r <= 0.30]
        (rep.warn if bad else rep.passed)("Effective tax rate within 10-30%", "5",
                                          "; ".join(bad) or f"{min(r for _, r in rates):.1%}-"
                                                            f"{max(r for _, r in rates):.1%}")
    ni_name = m["income_statement"]["net_income_line"]
    ni = V.line("IS", ni_name, b.fcols)
    ni_last = V.get("IS", b.rows["IS"][ni_name], b.last_h)
    if num(ni_last) and ni_last > 0 and num(ni[0]):
        jump = ni[0] / ni_last - 1
        why = next((ln.get("reason") for ln in m["income_statement"]["lines"] if ln["name"] == ni_name), None)
        # v1.16: the reason can be given before the first full run (decisions template), so the check does not cost
        # a rerun; it still has to be there, and it is shown
        why = why or str(m["income_statement"].get("year1_net_income_reason", "") or "").strip() or None
        detail = f"{b.hist[-1]} {fmt(ni_last)} -> {b.fcst[0]} {fmt(ni[0])} ({jump:+.1%})"
        # v1.13: a jump the company has already reported is not an error. When the latest 10-Q's year-to-date net
        # income, with last year's remaining months, gives a full year within 25% of the forecast, the check passes
        # on that evidence (CAT, Dec 8 2026: income really rises about 40% and both runs failed here twice).
        ev = ((m.get("company") or {}).get("year1_evidence") or {}).get("net_income") or {}
        implied = None
        if all(isinstance(ev.get(k), (int, float)) for k in ("ytd", "ytd_prior")):
            implied = ev["ytd"] + (ni_last - ev["ytd_prior"])
        if abs(jump) <= 0.25:
            rep.passed("Year-1 net income within 25% of the last actual", "5", detail)
        elif implied and implied > 0 and abs(ni[0] / implied - 1) <= 0.25:
            rep.passed("Year-1 net income within 25% of the last actual", "5",
                       f"{detail}; in line with the 10-Q: {ev.get('months')}-month net income {fmt(ev['ytd'])} vs "
                       f"{fmt(ev['ytd_prior'])} a year earlier ({ev.get('source', '')}) implies {fmt(implied)} for "
                       f"the year")
        elif why:
            rep.warn("Year-1 net income within 25% of the last actual", "5", f"{detail}; reason: {why}")
        else:
            rep.fail("Year-1 net income within 25% of the last actual", "5",
                     f"{detail}; give the net income line a reason that explains the jump")
    # year-1 interest expense against the last actual: a debt schedule that drops or doubles interest is usually a
    # balance or rate error (the KO run of 2026-12-05 halved it while its reason gave the right figure)
    # the income statement's interest expense line, else the schedule's (some statements show only "Interest, net")
    cands = [("IS", ln) for ln in m["income_statement"]["lines"]
             if "interest expense" in ln["name"].lower() and not ln.get("header")]
    cands += [("Sch", ln) for ln in m.get(key_section("Sch"), {}).get("lines", [])
              if ln["name"].strip().lower() == "interest expense" and not ln.get("header")]
    for sheet, ie_ln in cands:
        ie_name = ie_ln["name"]
        if ie_name not in b.rows.get(sheet, {}):
            continue
        ie_last = V.get(sheet, b.rows[sheet][ie_name], b.last_h)
        ie1 = V.line(sheet, ie_name, b.fcols)[0]
        if num(ie_last) and num(ie1) and abs(ie_last) > 0:
            change = abs(ie1) / abs(ie_last) - 1
            why = ie_ln.get("reason")
            detail = (f"{TITLES[sheet]} / {ie_name}: {b.hist[-1]} {fmt(abs(ie_last))} -> {b.fcst[0]} "
                      f"{fmt(abs(ie1))} ({change:+.1%})")
            # within 25%: pass; 25-50%: warn; over 50% (halved or 1.5x): fail unless the line's reason gives the
            # figure (a reason starts with the number, so a reason without a digit explains nothing)
            check = "Year-1 interest expense within 25% of the last actual"
            # v1.17 (NVDA live): three failed checks in one run because the explanation sat on the line's rate
            # assumption, which this check did not read. It is read when it names the year-1 figure, and the line
            # takes `year1_reason` so there is one obvious place for it.
            if not why:
                why = ie_ln.get("year1_reason")
            if not why:
                pr_ = str((ie_ln.get("param") or {}).get("reason", "") or "")
                digits = re.sub(r"[^0-9]", "", pr_)
                for shown in (f"{abs(ie1):.0f}", f"{abs(ie1):.1f}".replace(".", "")):
                    if len(shown) >= 2 and shown in digits and (f"{abs(ie1):,.0f}" in pr_ or f"{abs(ie1):.0f}" in pr_
                                                               or f"{abs(ie1):,.1f}" in pr_):
                        why = pr_
                        break
            # v1.13: interest that moves because debt moved is right. Compare the rate on average debt, year 1
            # against the last actual year; within 25% of each other, the change in interest is the change in debt
            # (AMZN, Dec 8 2026: four failed checks in one run on a correct debt schedule).
            rate_ok, rate_txt = False, ""
            try:
                dl = [x["name"] for x in m["balance_sheet"]["lines"] if x.get("debt") and x.get("role") != "credit_line"]
                cols3 = [b.hcols[-2], b.hcols[-1], b.fcols[0]]
                d3 = [sum(v for v in col if num(v)) for col in zip(*[V.line("BS", d_, cols3) for d_ in dl])]
                if len(d3) == 3 and d3[0] + d3[1] > 0 and d3[1] + d3[2] > 0:
                    r0, r1 = abs(ie_last) / ((d3[0] + d3[1]) / 2), abs(ie1) / ((d3[1] + d3[2]) / 2)
                    rate_ok = r0 > 0 and abs(r1 / r0 - 1) <= 0.25
                    rate_txt = (f"; rate on average debt {r0:.2%} -> {r1:.2%}, debt {fmt(d3[1])} -> {fmt(d3[2])}")
            except Exception:                  # noqa: BLE001
                pass
            if abs(change) <= 0.25:
                rep.passed(check, "0.17", detail)
            elif rate_ok:
                rep.passed(check, "0.17", detail + rate_txt + ": the change in interest is the change in debt")
            elif abs(change) <= 0.50 or (why and re.search(r"\d", str(why))):
                rep.warn(check, "0.17", f"{detail}" + (f"; reason: {why}" if why else ""))
            else:
                rep.fail(check, "0.17",
                         f"{detail}; check the debt schedule's balances and rates against the latest 10-Q. If the "
                         f"figure is right, say why in one place the checker reads: under params, "
                         f"`\"{sheet}:{ie_name}\": {{year1_reason: \"{fmt(abs(ie1))} in {b.fcst[0]}: ...\"}}` "
                         f"(the reason of the rate assumption is not read unless it names {fmt(abs(ie1), 0)})")
            break

    div = V.line("Eq", "Dividends", b.fcols)
    over = [f"{y} dividends {fmt(d_)} > net income {fmt(n_)}" for y, d_, n_ in zip(b.fcst, div, ni)
            if num(d_) and num(n_) and d_ > n_]
    (rep.warn if over else rep.passed)("Dividends covered by net income", "5", "; ".join(over) or "every year")

    rep.facts.update({"Current price": fmt(price, 2), "Value per share": fmt(vps, 2),
                      "12-month target": fmt(tgt, 2), "Cost of equity": f"{ke:.2%}" if num(ke) else ke,
                      "Rating": V.get("Cover", b.rows["Cover"]["Rating"], COVER_VALUE)})
    return {"value": vps, "target": tgt}


# ---------------------------------------------------------------- Python tie-outs (no LibreOffice)
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"MAX": max, "MIN": min, "ABS": abs, "SUM": lambda *a: sum(a)}


class CannotEvaluate(Exception):
    pass


def _arith(node, slots):
    """Evaluate +, -, *, /, ^, MAX, MIN, ABS, SUM over numbers and value slots. Anything else: CannotEvaluate."""
    if isinstance(node, ast.Expression):
        return _arith(node.body, slots)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in slots:
        v = slots[node.id]
        return v if num(v) else 0            # Excel reads a blank cell as 0 in arithmetic
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        try:
            return _OPS[type(node.op)](_arith(node.left, slots), _arith(node.right, slots))
        except ZeroDivisionError:
            raise CannotEvaluate("division by zero")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_arith(node.operand, slots))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.upper() in _FUNCS:
        return _FUNCS[node.func.id.upper()](*(_arith(a, slots) for a in node.args))
    raise CannotEvaluate(f"unsupported expression ({type(node).__name__})")


class History:
    """History values of every expression-sheet line, computed from the model file the way the builder writes them:
    typed `history`, else `history_formula`, else `formula`, else the `sum` of the listed lines."""

    def __init__(self, m):
        self.m = m
        self.nh = len(m["company"]["history_years"])
        self.lines = {(k, ln["name"]): ln for k in expr_sheet_keys(m)
                      for ln in m.get(key_section(k), {}).get("lines", []) if not ln.get("header")}
        self.memo = {}

    def get(self, sheet, name, i):
        key = (sheet, name, i)
        if key in self.memo:
            if self.memo[key] is CannotEvaluate:
                raise CannotEvaluate(f"circular reference at {name}")
            return self.memo[key]
        ln = self.lines.get((sheet, name))
        if ln is None:
            raise CannotEvaluate(f"{sheet}:{name} is not a history line")
        if i < 0:
            raise CannotEvaluate("no year before the first history year")
        self.memo[key] = CannotEvaluate
        try:
            if "history" in ln:
                v = ln["history"][i] if i < len(ln["history"]) else None
            else:
                expr = ln.get("history_formula") or ln.get("formula") or (
                    " + ".join("{%s}" % n for n in ln["sum"]) if "sum" in ln else None)
                v = self.evaluate(expr, sheet, name, i) if expr else None    # no history: blank cells
        except CannotEvaluate:
            del self.memo[key]
            raise
        self.memo[key] = v
        return v

    def evaluate(self, expr, sheet, line, i):
        slots = {}

        def sub(mt):
            tok = mt.group(0)[1:-1].strip()
            j = i
            if tok.endswith("@prev"):
                tok, j = tok[:-5], i - 1
            elif tok.endswith("@next"):
                raise CannotEvaluate("@next in a history formula")
            if tok in ("param", "prev"):
                raise CannotEvaluate(f"{{{tok}}} in a history formula")
            sh, name = sheet, tok
            if ":" in tok and tok.split(":", 1)[0] in TITLES:
                sh, name = tok.split(":", 1)
            slot = f"v{len(slots)}"
            slots[slot] = self.get(sh, name, j)
            return slot
        text = TOKEN.sub(sub, str(expr)).replace("^", "**")
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError:
            raise CannotEvaluate("not plain arithmetic")
        return _arith(tree, slots)

    def line(self, sheet, name):
        out = []
        for i in range(self.nh):
            try:
                out.append(self.get(sheet, name, i))
            except CannotEvaluate:
                out.append(None)
        return out


def _safe(H, name, i):
    try:
        return H.get("Rev", name, i)
    except CannotEvaluate:
        return None


def restated_segments_check(m, rep):
    """v1.13: segment lines that start where the latest 10-K restates them must still add up to total revenue in
    every year they carry (the total keeps all its reported years). Computed from the model file."""
    H = History(m)
    years = [str(y) for y in m["company"]["history_years"]]
    try:
        rv = m.get("revenue") or {}
        tot = next((ln for ln in rv.get("lines", []) if ln.get("role") == "total_revenue"), None)
        if rv.get("segments_since") and tot and "sum" not in tot and tot.get("history"):
            parts = re.findall(r"\{([^}]+)\}", str(tot.get("forecast", "")))
            off = []
            for i, y in enumerate(years):
                vals = []
                for p_ in parts:
                    try:
                        vals.append(H.get("Rev", p_, i))
                    except CannotEvaluate:
                        vals.append(None)
                if parts and all(num(v) for v in vals) and num(tot["history"][i]) \
                        and abs(sum(vals) - tot["history"][i]) > 0.005 * abs(tot["history"][i]) + 1:
                    off.append(f"{y}: lines {fmt(sum(vals))} vs total {fmt(tot['history'][i])}")
            covered = [y for i, y in enumerate(years)
                       if parts and all(num(_safe(H, p_, i)) for p_ in parts)]
            rep.verdict("Segment lines add up to total revenue in the restated years", "0.11", off,
                        f"{', '.join(covered) or 'no year'}; segments start in {rv['segments_since']} "
                        f"(the latest 10-K's restated years)")
    except Exception:                  # noqa: BLE001
        pass


def python_tieouts(m, rep):
    """The checks that need no recalculation, on history recomputed from the model file."""
    H = History(m)
    years = [str(y) for y in m["company"]["history_years"]]
    ties, skipped, anchors = [], [], 0
    for key in expr_sheet_keys(m):
        for ln in m.get(key_section(key), {}).get("lines", []):
            reported = ln.get("reported")
            if not reported or ln.get("header"):
                continue
            if len(reported) != H.nh:
                ties.append(f"{TITLES[key]} / {ln['name']}: {len(reported)} reported values for {H.nh} years")
                continue
            tol = ln.get("tolerance", TIE_TOL.get(ln.get("format", "num"), 2.0))
            for i, (y, r) in enumerate(zip(years, reported)):
                if r is None:
                    continue
                try:
                    g = H.get(key, ln["name"], i)
                except CannotEvaluate as why:
                    skipped.append(f"{TITLES[key]} / {ln['name']} {y}: {why}")
                    continue
                anchors += 1
                if not num(g) or abs(g - r) > tol + 0.0001 * abs(r):
                    ties.append(f"{TITLES[key]} / {ln['name']} {y}: model {fmt(g, 2)} vs reported {fmt(r, 2)}")
            target = ln.get("ties_to")
            for t in (target if isinstance(target, list) else [target]) if target else []:
                if ":" not in t or t.split(":", 1)[1] not in {n for (k, n) in H.lines if k == t.split(":", 1)[0]}:
                    ties.append(f"{TITLES[key]} / {ln['name']}: ties_to {t} does not exist")
    if anchors == 0 and not ties:
        rep.fail("History ties to reported figures (Python)", "5", "no line carries reported values")
    else:
        rep.verdict("History ties to reported figures (Python)", "5", ties,
                    f"{anchors} reported figures tie, recomputed from the model file")
    if skipped:
        rep.warn("History tie-outs not computed in Python", "5", "; ".join(skipped[:6]) +
                 (f" (+{len(skipped) - 6} more)" if len(skipped) > 6 else ""))

    bs = m["balance_sheet"]
    ta, tle = H.line("BS", bs["total_assets_line"]), H.line("BS", bs["total_liabilities_and_equity_line"])
    off = [f"{y}: assets {fmt(a)} vs liabilities and equity {fmt(e)}" for y, a, e in zip(years, ta, tle)
           if not (num(a) and num(e) and abs(a - e) < BALANCE_TOL)]
    rep.verdict("Balance sheet balances, history (Python)", "5", off, f"{len(years)} history years")

    is_rev, rev_tot = role_line(m, "income_statement", "revenue"), role_line(m, "revenue", "total_revenue")
    if is_rev and rev_tot:
        a, t = H.line("IS", is_rev), H.line("Rev", rev_tot)
        off = [f"{y}: income statement {fmt(x)} vs revenue build {fmt(z)}" for y, x, z in zip(years, a, t)
               if not (num(x) and num(z) and abs(x - z) <= 2 + 0.0001 * abs(x))]
        rep.verdict("Revenue build sums to income statement revenue, history (Python)", "3", off, "every history year")
    rep.warn("Not checked without recalculation", "5",
             "forecast balance, cash roll-forward, equity ties, Ke weights, DCF flags and scenarios need LibreOffice; "
             "the workbook computes them when opened in Excel")


def mark_unverified(path):
    """Say on the Cover that no one has recalculated this workbook, and ask Excel to calculate it on open."""
    from openpyxl.styles import Font
    wb = openpyxl.load_workbook(path)
    ws = wb["Cover"]
    ws.cell(10, 4).value = ("UNVERIFIED: built without LibreOffice, so the checker could not recalculate it. History "
                           "ties were checked in Python; forecast checks were not run.")
    ws.cell(10, 4).font = Font(bold=True, color="C00000")
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)


# ---------------------------------------------------------------- scenarios
def scenario_run(b, src, tmp, name, setting):
    path = os.path.join(tmp, f"{name}.xlsx")
    wb = openpyxl.load_workbook(src)
    ws = wb["Cover"]
    for short, r in b.switch_label_row.items():
        ws.cell(r, SW_COL).value = setting.get(short, 2)
    wb.save(path)
    recalc(path)
    V = Values(b, path)
    D, bs = b.rows["DCF"], b.m["balance_sheet"]
    allc = b.hcols + b.fcols
    ta, tle = V.line("BS", bs["total_assets_line"], allc), V.line("BS", bs["total_liabilities_and_equity_line"], allc)
    closing = V.line("CF", "Closing cash", b.fcols)
    return {"value": V.get("DCF", D["Value per share"], 2), "target": V.get("DCF", D["12-month target"], 2),
            "balanced": all(num(a) and num(e) and abs(a - e) < BALANCE_TOL for a, e in zip(ta, tle)),
            "min_cash": (min(closing) if closing and all(num(c) for c in closing) else -1e18),
            "errors": len(V.errors())}


TEXT_KEYS = ("reason", "source", "sources", "history_source", "reported_source", "rating_rationale", "depth")


def scenario_key(m):
    """A hash of what moves the numbers: a reworded reason or a new source keeps finished scenario runs."""
    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items() if not (k in TEXT_KEYS or k.endswith("_reason")
                                                               or k.endswith("_source"))}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o
    m = copy.deepcopy(m)                # Cover-only fields never change a number: editing them keeps the runs
    for k in ("sector", "industry", "exchange", "name"):
        (m.get("company") or {}).pop(k, None)
    for k in ("brand", "compiled_from"):
        m.pop(k, None)
    code = hashlib.sha256()             # a changed builder or checker recalculates the scenarios
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("build_workbook.py", "verify_model.py", "house_style.py", "runlog.py"):
        try:
            with open(os.path.join(here, f), "rb") as fh:
                code.update(fh.read())
        except OSError:
            pass
    return hashlib.sha256((code.hexdigest() + json.dumps(strip(m), sort_keys=True, default=str)).encode()
                          ).hexdigest()[:16]


def recalc_workers():
    """The shared recalc script uses one LibreOffice profile, so its runs go one at a time; private profiles run 4."""
    return 1 if os.path.exists(os.environ.get("RECALC_SCRIPT", RECALC_DEFAULT)) else 4


class NotDone(Exception):
    """The time budget ran out with scenario runs left; finished runs are saved."""


def scenario_checks(b, src, base, rep, cache_path, model_key, deadline):
    if not b.switches:
        rep.warn("Scenario switches exist", "0.10", "no switched drivers; add one for each driver that moves value 5%+")
        return
    labels = list(b.switch_label_row)
    jobs = {"all bull": {s: 1 for s in labels}, "all bear": {s: 3 for s in labels}}
    for short in labels:
        jobs[f"{short} bull"] = {short: 1}
        jobs[f"{short} bear"] = {short: 3}
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as fh:
            saved = json.load(fh)
        if saved.get("model") == model_key:          # a changed model file starts the scenarios again
            cache = saved["runs"]
    res = {k: cache[k] for k in jobs if k in cache}
    todo = [k for k in jobs if k not in res]
    with tempfile.TemporaryDirectory(prefix="verify-") as tmp:
        workers = recalc_workers()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            ran = False
            while todo:
                if ran and deadline and time.monotonic() > deadline:     # every call finishes at least one batch
                    raise NotDone(f"{len(res)} of {len(jobs)} scenario runs done")
                ran = True
                batch, todo = todo[:workers], todo[workers:]
                print(f"  scenario runs {len(res) + 1}-{len(res) + len(batch)} of {len(jobs)}", flush=True)
                futs = {k: pool.submit(scenario_run, b, src, tmp, f"s{list(jobs).index(k)}", jobs[k]) for k in batch}
                for k, f in futs.items():
                    res[k] = f.result()
                with open(cache_path + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump({"model": model_key, "runs": res}, fh, default=str)
                os.replace(cache_path + ".tmp", cache_path)
    broken = []
    for k, r in res.items():
        why = ([] if r["balanced"] else ["unbalanced"]) + (["negative cash"] if num(r["min_cash"]) and
                                                            r["min_cash"] < 0 else [])
        why += [f"{r['errors']} formula errors"] if r["errors"] else []
        if why:
            broken.append(f"{k}: {', '.join(why)}")
    rep.verdict("Every scenario balances, with no errors or negative cash", "5", broken, f"{len(res)} scenario runs")
    order = []
    for item in ("value", "target"):
        bull, mid, bear = res["all bull"][item], base[item], res["all bear"][item]
        if not (num(bull) and num(bear) and bear <= mid <= bull):
            order.append(f"{item}: bear {fmt(bear, 2)}, base {fmt(mid, 2)}, bull {fmt(bull, 2)}")
    v = (res["all bull"]["value"], base["value"], res["all bear"]["value"])
    rep.verdict("Bear <= base <= bull", "4", order, f"value per share {fmt(v[2], 2)} / {fmt(v[1], 2)} / {fmt(v[0], 2)}")
    wrong, small, moves = [], [], []
    basis = {}
    for key in b.expr_sheets:
        for ln in b.m.get(key_section(key), {}).get("lines", []):
            p = ln.get("param") or {}
            if p.get("switch"):
                basis[p["switch"]] = p.get("switch_basis", "value_spread")
    for short in labels:
        up, dn = res[f"{short} bull"]["value"], res[f"{short} bear"]["value"]
        if not (num(up) and num(dn) and dn <= base["value"] <= up):
            wrong.append(f"{short}: bear {fmt(dn, 2)}, base {fmt(base['value'], 2)}, bull {fmt(up, 2)}")
            continue
        spread = (up - dn) / base["value"]
        why = {"largest_line": " (largest revenue line)", "core_segment": " (core segment)"}.get(basis.get(short), "")
        moves.append(f"{short} {spread:.1%}{why}")
        if spread < 0.05 and basis.get(short) not in ("largest_line", "core_segment"):
            small.append(f"{short}: bull-bear spread {spread:.1%} of value")
    rep.verdict("Each switch points the right way", "0.10", wrong, "bull raises and bear lowers value, every switch")
    (rep.warn if small else rep.passed)(
        "Each switch earns its place", "0.10",
        ("; ".join(small) + ". Keep only if it drives a largest revenue line (switch_basis: largest_line)")
        if small else "bull-bear spread: " + ", ".join(moves))
    rep.facts["All bull / all bear value"] = f"{fmt(v[0], 2)} / {fmt(v[2], 2)}"
    rep.facts["Switch spreads (bull - bear)"] = ", ".join(moves)


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("model")
    ap.add_argument("out")
    ap.add_argument("--no-scenarios", action="store_true")
    ap.add_argument("--budget", type=float, default=100, help="seconds before scenario runs pause (0 = no limit)")
    a = ap.parse_args(argv)
    deadline = time.monotonic() + a.budget if a.budget else None
    with open(a.model, "rb") as fh:
        raw = fh.read()
    try:
        m = yaml.safe_load(raw)
    except yaml.YAMLError as err:          # a short message, not a traceback: fix the model file and run again
        mark = getattr(err, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        print(f"YAML ERROR in {a.model}{where}: {getattr(err, 'problem', err)}")
        return 2
    model_key = scenario_key(m)
    rep = Report(a.model, a.out)
    static_checks(m, rep)
    b = Builder(m)
    try:
        b.build(a.out)
    except ModelError as err:
        print(f"MODEL ERROR: {err}")
        return 2
    formula_checks(b, a.out, rep)
    stem = os.path.splitext(a.out)[0]
    for ext in (".checks.md", ".checks.json"):       # never leave an earlier verdict next to a new workbook
        if os.path.exists(stem + ext):
            os.remove(stem + ext)
    if not can_recalc():
        rep.unverified = True
        python_tieouts(m, rep)
        mark_unverified(a.out)
    else:
        clean = a.out + ".formulas.tmp.xlsx"
        shutil.copyfile(a.out, clean)          # scenario runs start from the formulas, not cached values
        try:
            info = recalc(a.out)
            rep.facts["Formulas"] = info.get("total_formulas", "")
            base = value_checks(b, Values(b, a.out), rep)
            if not a.no_scenarios:
                scenario_checks(b, clean, base, rep, stem + ".scenarios.json", model_key, deadline)
        except NotDone as nd:
            print(f"{nd}; saved in {stem}.scenarios.json")
            print("NOT DONE: run the same command again to continue")
            return 3
        finally:
            os.remove(clean)
    with open(stem + ".checks.md", "w", encoding="utf-8") as fh:
        fh.write(rep.markdown())
    with open(stem + ".checks.json", "w", encoding="utf-8") as fh:
        json.dump({"status": rep.status(), "facts": rep.facts, "items": rep.items}, fh, indent=2, default=str)
    print(rep.console())
    if rep.failures:                   # v1.8: the log names the failed checks, so retry loops can be read afterwards
        try:
            import runlog
            runlog.mark(os.path.dirname(os.path.abspath(a.model)),
                        "checker failed: " + "; ".join(i["check"] for i in rep.failures)[:400])
        except Exception:              # noqa: BLE001
            pass
    return 1 if rep.failures else 4 if rep.unverified else 0


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("verify_model", lambda: main(),
                          os.path.dirname(os.path.abspath(sys.argv[1])) if len(sys.argv) > 1 else None))
