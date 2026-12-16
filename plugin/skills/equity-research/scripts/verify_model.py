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
import analysis  # noqa: E402
import risk  # noqa: E402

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


def debt_bridge_check(m, rep):
    """v1.21 (outside review of v1.18, Deere and Adobe). One debt figure, tied to the balance sheet, behind every
    calculation that uses debt. Deere's published model treated 13.8 of 63.9 billion of borrowings as debt: the rest
    was forecast like a payable and carried no interest, while the leverage ratio used a third figure. Adobe's ratio
    left out the current part of its notes. The lines are named and totalled here; a borrowing line that is not
    flagged, or a ratio that does not tie, fails until the model says why."""
    import rules
    try:
        bs = (m.get("balance_sheet") or {}).get("lines", [])
        yr = (m.get("company") or {}).get("history_years") or [""]

        def lastv(ln):
            return next((v for v in reversed(ln.get("history") or []) if isinstance(v, (int, float))), None)
        debt = [ln for ln in bs if ln.get("debt") and ln.get("role") != "credit_line"]
        loose = [ln for ln in bs if ln.get("kind") == "liability" and "history" in ln and not ln.get("debt")
                 and rules.is_borrowing(ln.get("concept"), ln.get("label") or ln.get("name"))]
        said = [ln for ln in loose if not rules.blank(ln.get("debt_reason"))]
        loose = [ln for ln in loose if ln not in said]
        total = sum(lastv(ln) or 0 for ln in debt)
        txt = " + ".join(f"{ln['name']} {lastv(ln) or 0:,.0f}" for ln in debt) or "no debt line"
        if loose:
            rep.fail("Every borrowing line counts as debt", "0.15",
                     "; ".join(f"{ln['name']} {lastv(ln) or 0:,.0f}" for ln in loose[:6]) +
                     f": borrowed money by its name or tag, but not flagged `debt: true` ({yr[-1]} debt lines: {txt} "
                     f"= {total:,.0f}). Interest, the terminal bridge, the debt checks and the leverage ratio read "
                     f"the flag, and an unflagged line is forecast like a payable. Flag it, or give the line a "
                     f"`debt_reason` saying why it is not a borrowing")
        else:
            rep.passed("Every borrowing line counts as debt", "0.15",
                       f"{yr[-1]}: {txt}" + (f" = {total:,.0f}" if len(debt) > 1 else "") +
                       ("; not debt, with a reason: " + "; ".join(f"{ln['name']} ({str(ln['debt_reason'])[:80]})"
                                                                   for ln in said) if said else ""))
        # which debt lines the forecast charges interest on
        names = [ln["name"] for ln in debt]
        charged = set()
        for sec in ("income_statement", "schedules"):
            for ln in (m.get(sec) or {}).get("lines", []):
                f = str(ln.get("forecast", ""))
                if "{param}" in f or re.search(r"interest", str(ln.get("name", "")), re.I):
                    charged.update(n for n in names if "{BS:" + n + "}" in f or "{BS:" + n + "@prev}" in f)
        live = [ln["name"] for ln in debt if (lastv(ln) or 0) > 0]
        left = [n for n in live if n not in charged]
        if charged and left:
            arm = bool(((m.get("cost_of_equity") or {}).get("company_capital_structure") or {}).get("finance_arm"))
            rep.warn("Interest is charged on every debt line", "0.15",
                     f"the interest forecast uses {', '.join(sorted(charged))} and not {', '.join(left)}. A rate "
                     f"worked out on part of the debt is too high for that part and charges nothing on the rest; "
                     f"use every debt line, or build the interest on the Schedules sheet and say so"
                     + (". Finance arm: when pretax income is built from segment profit, the arm's profit is "
                        "already after its own interest; do not take that interest off a second time, and say in "
                        "the interest line's reason which borrowings the line covers" if arm else ""))
        elif charged:
            rep.passed("Interest is charged on every debt line", "0.15", f"{len(charged)} of {len(names)} "
                       f"debt lines in the interest forecast")
        ccs = (m.get("cost_of_equity") or {}).get("company_capital_structure") or {}
        d, mc, de = ccs.get("debt_musd"), ccs.get("market_cap_musd"), ccs.get("debt_to_equity")
        lines = ccs.get("debt_lines") or []
        if not lines and not num(d):
            return                                   # a model written before v1.21 carries no bridge
        lt = sum((x.get("value") or 0) for x in lines if isinstance(x, dict))
        why = ccs.get("debt_basis_reason")
        stated = not rules.blank(why) and bool(rules.source_ids(why))
        probs = []
        if num(d) and num(mc) and mc and num(de) and abs(de - d / mc) > 0.0006:
            probs.append(f"the ratio {de:.4f} is not the bridge's {d:,.0f} / {mc:,.0f} = {d / mc:.4f}")
        if lines and num(d) and abs(d - lt) > max(1.0, 0.01 * max(abs(d), abs(lt))):
            probs.append(f"the debt behind the ratio, {d:,.0f}, is not the {ccs.get('debt_as_of', '')} balance "
                         f"sheet's borrowing lines, {lt:,.0f} ("
                         + " + ".join(f"{x.get('line')} {x.get('value') or 0:,.0f}" for x in lines[:6]) + ")")
        rep.facts["Debt bridge"] = (
            f"{yr[-1]} balance sheet: {txt}" + (f" = {total:,.0f}" if len(debt) > 1 else "") + "; interest on "
            + (f"{len(charged)} of {len(names)} debt lines" if charged else "a schedule or a typed line")
            + (f"; leverage ratio {de:.2%} = {d:,.0f} at {ccs.get('debt_as_of', '')} ({ccs.get('debt_basis', '')}) / "
               f"market value {mc:,.0f}" if num(d) and num(mc) and num(de) else ""))
        if probs and not stated:
            rep.fail("Leverage ratio ties to the balance sheet", "0.2",
                     "; ".join(probs) + ". Use the balance-sheet total, or state in cost_of_equity."
                     "company_capital_structure.debt_basis_reason which lines are left out and on what basis, with "
                     "a source id (for a finance arm: the lines, the note that splits them, and the same basis for "
                     "the peers)")
        elif ccs.get("finance_arm") and not stated:
            rep.warn("Leverage ratio ties to the balance sheet", "0.2",
                     f"{d:,.0f} of consolidated borrowings for a company with a finance arm"
                     + (" (" + ", ".join(str(x.get("line")) for x in lines if x.get("arm"))[:160] + " name the arm)"
                        if any(x.get("arm") for x in lines) else "")
                     + "; the basis is not stated. Say in debt_basis_reason, with a source id, whether the ratio "
                       "keeps the finance arm's borrowings (and the peers' likewise) or leaves them out")
        else:
            rep.passed("Leverage ratio ties to the balance sheet", "0.2",
                       (f"{d:,.0f} at {ccs.get('debt_as_of', '')}: {ccs.get('debt_basis', '')}" if num(d) else "")
                       + (f"; basis: {str(why)[:200]}" if stated else ""))
    except Exception:                  # noqa: BLE001 - a bridge that cannot be read never blocks the other checks
        return


def finance_arm_funding_check(rep, b, V, m):
    """v1.21 (outside review of v1.18, Deere). A finance arm borrows to lend, so its borrowings and its lending
    move together. Deere's published model held the lending flat (59.0 billion of financing receivables and leased
    equipment) while two borrowing lines grew with sales like a payable: 8.0 billion of new borrowing with no asset
    behind it went to owners' cash flow, 9.5% of the value (dev/deere_debt_diagnostic.py). The opposite pair,
    lending that grows beside flat borrowings, takes the growth out of owners' cash flow. Nothing is set here: the
    two changes are shown, and a gap above a tenth of the larger of the two asks for the run's reason (a tenth, so
    that a bond repaid or issued by the industrial side does not raise it)."""
    import rules
    try:
        bs = (m.get("balance_sheet") or {}).get("lines", [])
        rows = b.rows.get("BS", {})
        lend = [ln for ln in bs if ln.get("kind") == "asset" and ln.get("name") in rows
                and rules.finance_arm_lending(ln.get("concept"), ln.get("label") or ln.get("name"))]
        debt = [ln for ln in bs if ln.get("debt") and ln.get("role") != "credit_line" and ln.get("name") in rows]
        if not lend or not debt:
            return
        cols = [b.hcols[-1]] + list(b.fcols)

        def tot(lines):
            return [sum(v for v in col if num(v)) for col in zip(*(V.line("BS", ln["name"], cols) for ln in lines))]
        L, D = tot(lend), tot(debt)
        ta_n = (m.get("balance_sheet") or {}).get("total_assets_line")
        ta = V.line("BS", ta_n, cols[:1])[0] if ta_n in rows else None
        ccs = (m.get("cost_of_equity") or {}).get("company_capital_structure") or {}
        if not L[0] or not (ccs.get("finance_arm") or (num(ta) and ta and L[0] >= rules.CAPTIVE_SHARE * ta)):
            return
        dl, dd = L[-1] - L[0], D[-1] - D[0]
        gap = dd - dl
        y0, y1 = (m.get("company") or {}).get("history_years", [""])[-1], b.fcst[-1]
        detail = (f"lending ({', '.join(ln['name'] for ln in lend)[:140]}) goes from {L[0]:,.0f} in {y0} to "
                  f"{L[-1]:,.0f} in {y1} ({dl:+,.0f}); borrowings from {D[0]:,.0f} to {D[-1]:,.0f} ({dd:+,.0f})")
        if abs(gap) <= rules.FUNDING_GAP * max(L[0], D[0]):
            rep.passed("Finance arm: borrowings move with the lending they fund", "0.15", detail)
            return
        detail += (f": borrowings rise {gap:,.0f} more than the lending, and borrowing with no lending behind it "
                   f"reaches owners' cash flow" if gap > 0 else
                   f": borrowings fall {-gap:,.0f} behind the lending, and owners' cash flow pays the difference")
        why = (m.get("dcf") or {}).get("finance_arm_funding_reason")
        if not rules.blank(why):
            rep.warn("Finance arm: borrowings move with the lending they fund", "0.15",
                     f"{detail}; your call, because: {str(why)[:200]}")
        else:
            rep.warn("Finance arm: borrowings move with the lending they fund", "0.15",
                     f"{detail}. Forecast the finance arm's borrowings and the lending they fund on one basis (both "
                     f"held, or borrowings as a share of the lending), or give the cited reason in "
                     f"`dcf.finance_arm_funding_reason`")
    except Exception:                  # noqa: BLE001 - a line that cannot be read never blocks the other checks
        return


def filing_extract_check(m, rep, run_dir):
    """v1.21 (review, Dec 13 2026): every figure read from the filings is compared with the read-only extract the
    draft wrote (`filing_extract.json`), one figure at a time. Tie-outs test totals, so $100M moved from one
    reported segment to another passed all of them. A figure may differ only where the model's `corrections` list
    records it with a reason and a source; those are printed as a warning so a reader sees each one."""
    import rules
    corr = [c for c in m.get("corrections") or [] if isinstance(c, dict)]
    ids = {str(s_.get("id")) for s_ in m.get("sources") or []}
    bad = []
    for c in corr:
        what = c.get("field") or f"{c.get('line')} {c.get('year')}"
        if rules.blank(c.get("reason")):
            bad.append(f"{what}: no reason")
        got = rules.source_ids(c.get("source"))
        if not got or [x for x in got if x not in ids]:
            bad.append(f"{what}: source {str(c.get('source'))[:30]!r} names no source in the list")
    if corr:
        rep.verdict("Corrections carry a reason and a source", "0.12", bad,
                    f"{len(corr)} corrected filing figure(s), each with a reason and a source id")
    path = os.path.join(run_dir, rules.EXTRACT_FILE)
    ex = None
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                ex = json.load(fh)
        except (OSError, ValueError):
            ex = {}
        if not ex or ex.get("sha256") != rules.extract_digest(ex):
            rep.fail("Filing extract is as the draft wrote it", "0.12",
                     f"{rules.EXTRACT_FILE} was changed after the draft wrote it (its figures no longer match its "
                     f"digest); run scripts/draft_model.py again")
            ex = None
    if ex:
        renamed = (m.get("compiled_from") or {}).get("renamed") or {}
        changed, st = rules.extract_compare(m, ex, renamed, corr)
        typed = []
        back = {v: k for k, v in renamed.items()}
        for sec, sh in rules.SHEET_OF.items():
            for ln in (m.get(sec) or {}).get("lines") or []:
                if isinstance(ln.get("history"), list) \
                        and f"{sh}:{back.get(ln.get('name'), ln.get('name'))}" not in ex.get("lines", {}):
                    typed.append((f"{sh}:{ln.get('name')}", ln.get("history_source")))
        rep.verdict("Filing figures match the filing extract", "0.12", [rules.figure_text(c) for c in changed],
                    f"{st['figures']} figures on {st['lines']} lines are as read from the filings"
                    + (f"; {len(corr)} corrected (listed under warnings)" if corr else "")
                    + (f"; {len(typed)} line(s) typed by this run are not in the extract" if typed else ""))
        loose = [f"{k}: {str(src)[:40]!r}" for k, src in typed
                 if not rules.source_ids(src) and not str(src or "").lower().startswith("model")]
        if typed:
            rep.verdict("History typed by this run names its filing", "0.12", loose,
                        f"{len(typed)} line(s) typed by this run, each with a source id: "
                        + ", ".join(k for k, _ in typed[:8]), "WARN")
        rep.facts["Filing extract"] = (f"{st['figures']} figures on {st['lines']} lines match; {len(corr)} corrected; "
                                       f"{len(typed)} line(s) typed by this run")
    if corr:
        def one(c):
            what = c.get("field") or f"{c.get('line')} {c.get('year')}" + \
                ("" if c.get("series", "history") == "history" else f" ({c.get('series')} row)")
            return f"{what}: {fmt(c.get('was'))} -> {fmt(c.get('value'))} ({c.get('reason')}; {c.get('source')})"
        rep.warn("Filing figures corrected by this run", "0.12",
                 f"{len(corr)} figure(s) differ from the filing data on purpose: " + "; ".join(one(c) for c in corr[:12])
                 + (f"; and {len(corr) - 12} more" if len(corr) > 12 else ""))


KE_RANGE_ALLOWANCE = 0.005     # the analyst-range alert fires only beyond 50 basis points outside the range


def dividend_problems(m):
    """v2.5.1 (Stryker, Dec 15 2026: three runs passed the v2.4 check with $3.52 or $3.60 a year, a 10-Q figure and a
    year-old declaration, when $0.92 a quarter had been declared a week earlier). A payer's Cover dividend is the
    newest declaration: cover.dividend_declaration {per_payment, payments_per_year, declared, source}, cited to a
    primary source (the company's site, its newswire release or an SEC filing), no older than one payment interval
    and a few weeks, and the indicated annual dividend equal to it."""
    import rules
    cv, last_dps = m.get("cover") or {}, (m.get("equity") or {}).get("last_dividend_per_share")
    ind = cv.get("indicated_annual_dividend")
    num_ = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)        # noqa: E731
    payer = (num_(ind) and ind > 0) or (num_(last_dps) and last_dps > 0)
    if not payer:
        return []
    dd = cv.get("dividend_declaration")
    how = ("give cover.dividend_declaration {per_payment, payments_per_year, declared: YYYY-MM-DD, source} from the "
           "company's newest dividend announcement (its investor relations news page, its newswire release or an "
           "8-K), not a 10-Q, a 10-K or a market data page")
    got = rules.declared_dividend(cv)
    if not isinstance(dd, dict) or got is None:
        return [f"no complete dividend declaration: {how}"]
    annual, per, n, declared = got
    out = []
    if num_(ind) and abs(ind - annual) > 0.006:
        out.append(f"indicated annual dividend {ind:,.2f} is not {per:,.4g} x {n:g} = {annual:,.2f} (the declaration)")
    try:
        d0 = dt.date.fromisoformat(declared[:10])
    except ValueError:
        return out + [f"declared {declared!r}: write the declaration date as YYYY-MM-DD"]
    vd = str((m.get("company") or {}).get("valuation_date", "today"))
    try:
        v0 = dt.date.fromisoformat(vd[:10])
    except ValueError:
        v0 = dt.date.today()
    limit = round(365 / n) + rules.DECLARATION_SLACK
    if (d0 - v0).days > 1:
        out.append(f"declared {d0} is after the valuation date {v0}")
    elif (v0 - d0).days > limit:
        out.append(f"declared {d0}, {(v0 - d0).days} days before the valuation date {v0}: a company paying {n:g} "
                   f"times a year declares again within about {round(365 / n)} days, so a newer declaration is "
                   f"likely; take the newest one from the company's news page")
    out += filing_dividend_problems(m, per, n, dd)
    sid = str(dd.get("source") or "").strip()
    src = next((x for x in m.get("sources") or [] if str(x.get("id")) == sid), None)
    co = m.get("company") or {}
    if not src:
        out.append(f"declaration source {sid or '(none)'} is not in the sources list")
    elif not rules.primary_host(src.get("url"), co.get("name", ""), co.get("ticker", "")):
        out.append(f"declaration source {sid} ({src.get('url') or 'no url'}) is not a primary source: cite the "
                   f"company's own release (its site or a newswire) or an SEC filing")
    return out


DIVIDEND_FILING_GAP = 0.05     # the Cover's payment may sit this far below the 10-Q quarter's own figure
DIVIDEND_CUT_WORDS = re.compile(r"\bcut\b|reduc|lower|suspend|equivalent|unvested|award|rsu", re.I)


def filing_dividend(m, n):
    """v2.5.3: (per-payment dividend the latest 10-Q quarter shows, how it was read) from
    company.year1_evidence.dividends_quarter, or (None, "") when the draft found none. A quarter's total is put on a
    per-share basis with the quarter's diluted share count, else today's; a quarter that holds two declarations of
    a quarterly payer (declared early) counts as two."""
    dq = ((m.get("company") or {}).get("year1_evidence") or {}).get("dividends_quarter")
    num_ = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0      # noqa: E731
    if not isinstance(dq, dict):
        return None, ""
    k = max(1.0, round((n or 4) / 4))                    # declarations in a quarter: 1 for quarterly, 3 for monthly
    if num_(dq.get("per_share")):
        return dq["per_share"] / k, f"{dq['per_share']:,.4g} a share declared in the quarter to {dq.get('end', '')}"
    sh = dq.get("shares")
    if not num_(sh):
        sh = (m.get("equity") or {}).get("current_share_count")
        sh = sh.get("value") if isinstance(sh, dict) else sh
    if not (num_(dq.get("value")) and num_(sh)):
        return None, ""
    return dq["value"] / sh / k, (f"{dq['value']:,.0f} declared in the quarter to {dq.get('end', '')} on {sh:,.0f}M "
                                  f"shares = {dq['value'] / sh:,.4g} a share")


def filing_dividend_problems(m, per, n, dd):
    """v2.5.3 (outside review of the v2.5.2 runs: Delta's run had no web, typed 0.20 a quarter as the latest
    declaration, and the check passed it; Delta had declared 0.215, and its 10-Q shows 142 declared in the quarter
    on about 659 million shares). A declaration below what the latest 10-Q quarter already declared is a cut, and a
    cut needs its own note; a payment twice the quarter's would be an annual figure typed as one payment."""
    fd, how = filing_dividend(m, n)
    if not fd:
        return []
    note = str(dd.get("note") or "")
    if per < fd * (1 - DIVIDEND_FILING_GAP):
        if fd > 1.7 * per and per >= fd / 2 * (1 - DIVIDEND_FILING_GAP):
            return []                                    # the quarter held two declarations (one paid early)
        if DIVIDEND_CUT_WORDS.search(note):
            return []
        return [f"{per:,.4g} a payment is below the latest 10-Q quarter ({how}): take the newest declaration from "
                f"the company's dividend announcement; if it is right (a cut after the quarter, or dividend "
                f"equivalents on unvested awards in the 10-Q's total), say which in cover.dividend_declaration.note"]
    return []


def dividend_ok(m):
    import rules
    got = rules.declared_dividend(m.get("cover") or {})
    if not got:
        return "not a dividend payer"
    annual, per, n, declared = got
    fd, how = filing_dividend(m, n)
    return f"{per:,.4g} x {n:g} = {annual:,.2f} a share, declared {declared} " \
           f"({(m['cover']['dividend_declaration'] or {}).get('source', '')})" + \
        (f"; the latest 10-Q quarter: {how}" if fd else "")


CAPEX_NAME = re.compile(r"(purchases?|additions?|acquisitions?|payments?|expenditures?) (of|to|for) (property|plant|"
                        r"pp&e|capital assets|premises)|capital expenditures|capital spending", re.I)


def required_schedules(m):
    """v2.5.1 (Stryker, Dec 15 2026: two of three runs passed with an empty Schedules sheet, so forecast investing
    cash flow was zero and forecast EBITDA blank). What the reported statements say the Schedules sheet must carry,
    and what is missing: capital spending and depreciation when the company reports capex and property, and the
    run-off of intangibles when the cash flow statement adds back their amortization on its own line. Also any main
    sheet left without a forecast."""
    import skeleton as SK
    miss = []
    for sec, title in (("revenue", "Revenue Model"), ("income_statement", "Income Statement"),
                       ("balance_sheet", "Balance Sheet")):
        if not any(ln.get("forecast") or ln.get("sum") or ln.get("formula")
                   for ln in (m.get(sec) or {}).get("lines") or []):
            miss.append(f"the {title} sheet has no forecast lines")
    cf = (m.get("cash_flow_history") or {}).get("lines") or []
    bs = (m.get("balance_sheet") or {}).get("lines") or []
    sch = (m.get("schedules") or {}).get("lines") or []
    names = {ln["name"] for ln in sch}

    def reads(f):
        return re.findall(r"\{Sch:([^{}@]+)(?:@prev)?\}", str(f or ""))

    reach = {x for ln in bs for x in reads(ln.get("forecast"))}
    reach |= {x for ln in bs for sp in ln.get("cf_split") or [] for x in reads(sp[2] if len(sp) > 2 else "")}
    grew = True
    while grew:
        grew = False
        for ln in sch:
            if ln["name"] in reach:
                for x in re.findall(r"\{([^{}@:]+)(?:@prev)?\}", str(ln.get("forecast") or "")):
                    if x in names and x not in reach:
                        reach.add(x)
                        grew = True

    def recent(d):
        return [v for v in (d.get("history") or [])[-3:] if isinstance(v, (int, float)) and v]

    caps = SK.capex_lines(cf) or [d for d in cf if CAPEX_NAME.search(d.get("name", "")) and recent(d)
                                  and all(v < 0 for v in recent(d))]
    ppe = any(SK.PPE_NAME.search(ln["name"]) and (recent(ln) or ln.get("formula") or ln.get("sum")) for ln in bs)
    if ppe and any(recent(c) for c in caps):
        for role, what in (("capex", "capital expenditures"), ("depreciation", "depreciation")):
            ln = next((d for d in sch if d.get("role") == role), None)
            if not ln:
                miss.append(f"capital expenditures: the cash flow statement reports {caps[0]['name']} but no "
                            f"Schedules line has role capex, so forecast investing cash flow is missing"
                            if role == "capex" else
                            "depreciation: no Schedules line has role depreciation, so forecast EBITDA is blank")
            elif ln["name"] not in reach:
                miss.append(f"{what}: Sch:{ln['name']} is not read by any balance sheet line")
    am, it = SK.amortization_line(cf), SK.intangibles_line(bs)
    last_it = next((v for v in reversed((it or {}).get("history") or []) if isinstance(v, (int, float))), 0)
    if am and it and last_it > 0 and not reads(it.get("forecast")):
        a = next((abs(v) for v in reversed(am["history"]) if isinstance(v, (int, float))), 0)
        miss.append(f"amortization of intangibles: the cash flow statement adds back {a:,.0f} a year "
                    f"({am['name']}) but BS:{it['name']} does not read a Schedules line, so it is never added back")
    return miss


def da_problems(m):
    """v2.5.2 (Home Depot live, Dec 15 2026: the Schedules sheet showed depreciation 3,514 and amortization of
    intangibles 3,514 for the same year, when the 10-K's amortization was 607, so historical EBITDA counted
    depreciation twice). Two checks: amortization of intangibles never carries the depreciation figure, and the
    schedule's amortization history is no more than the cash flow statement's own amortization line where there is one."""
    import skeleton as SK
    years = m["company"].get("history_years") or []
    out = []

    def typed(d):
        return [v if isinstance(v, (int, float)) else None for v in (d.get("history") or [])]

    lines = [(sec, d) for sec in ("schedules", "income_statement") for d in (m.get(sec) or {}).get("lines") or []
             if d.get("history") and not d.get("header") and not d.get("member")]
    amort = [(s, d) for s, d in lines if SK.is_amortization(d) or d["name"] == SK.SCH_AMORT]
    dep = [(s, d) for s, d in lines if (d.get("role") == "depreciation" or re.search(r"depreciation", d["name"], re.I))
           and (s, d) not in amort]
    tag = {"schedules": "Sch", "income_statement": "IS"}
    for sa, a in amort:
        for sd, d in dep:
            same = [(y, x) for y, x, z in zip(years, typed(a), typed(d))
                    if x is not None and z is not None and abs(x) > 1 and abs(abs(x) - abs(z)) < 0.5]
            if len(same) >= 2:
                out.append(f"{tag[sa]}:{a['name']} carries the same history as {tag[sd]}:{d['name']} "
                           f"({', '.join(f'{y} {abs(x):,.0f}' for y, x in same[-2:])}): one figure counted twice")
    # the cash flow statement's amortization line can hold more than intangibles (GD: "Amortization of intangibles
    # and finance lease assets", 244 against the schedule's 174), never less, so the schedule may not exceed it
    am = SK.amortization_line((m.get("cash_flow_history") or {}).get("lines") or [])
    if am:
        for sa, a in amort:
            if sa != "schedules":
                continue
            off = [f"{y} {abs(x):,.0f} vs {abs(z):,.0f}" for y, x, z in zip(years, typed(a), typed(am))
                   if x is not None and z is not None and abs(x) > abs(z) + 2 + 0.005 * abs(z)]
            if off:
                out.append(f"Sch:{a['name']} history is more than the cash flow statement's {am['name']} "
                           f"({'; '.join(off[-2:])})")
    return out


BUYBACK_MATERIAL = 0.05


def buyback_problems(m):
    """v2.5.2 (Salesforce live, Dec 15 2026): the 25 billion accelerated buyback, completed before the valuation date
    (133 million shares at 187.91, plus 11 million in the market), was re-priced at today's 164.50, so year 1 retired
    194 million shares instead of the 144 million the 10-Q reports. A completed buyback keeps the shares it
    actually retired; one this year worth 5% or more of the market value must be given as reported."""
    import rules
    e, out = m.get("equity") or {}, []
    ev = ((m.get("company") or {}).get("year1_evidence") or {}).get("repurchases") or {}
    ytd = ev.get("ytd")
    price = (m.get("cost_of_equity") or {}).get("current_price")
    cur = (e.get("current_share_count") or {}).get("value") if isinstance(e.get("current_share_count"), dict) else None
    d = e.get("repurchased_to_date")
    if isinstance(d, dict):
        v, n = d.get("value"), d.get("shares")
        if not (isinstance(v, (int, float)) and v > 0 and isinstance(n, (int, float)) and n > 0):
            out.append("equity.repurchased_to_date needs the cash paid (value) and the shares retired (shares), "
                       "both above zero, as the latest 10-Q reports them")
            return out
        if not rules.source_ids(d.get("source")) or rules.blank(d.get("reason")):
            out.append("equity.repurchased_to_date needs a reason and a source id (the 10-Q)")
        if isinstance(price, (int, float)) and price > 0 and not 0.5 <= (v / n) / price <= 2.0:
            out.append(f"equity.repurchased_to_date: {v:,.0f} for {n:,.1f}M shares is {v / n:,.2f} a share, "
                       f"outside half to twice today's price {price:,.2f}; check the unit (millions of shares)")
        if isinstance(ytd, (int, float)) and ytd and abs(v - ytd) > 1 + 0.01 * ytd:
            out.append(f"equity.repurchased_to_date: {v:,.0f} paid, but the 10-Q's cash flow statement shows "
                       f"{ytd:,.0f} for the {ev.get('months', '?')} months to {ev.get('period_end', '?')}")
    elif isinstance(ytd, (int, float)) and isinstance(price, (int, float)) and isinstance(cur, (int, float)) \
            and price > 0 and cur > 0 and ytd >= BUYBACK_MATERIAL * price * cur:
        out.append(f"the 10-Q shows {ytd:,.0f} already paid for buybacks this year ({ytd / (price * cur):.0%} of "
                   f"market value) but equity.repurchased_to_date is missing: give the cash and the shares retired "
                   f"as the 10-Q reports them, so year 1 does not re-price a completed buyback at today's price")
    return out


def buyback_ok(m):
    d = (m.get("equity") or {}).get("repurchased_to_date")
    if isinstance(d, dict) and d.get("shares"):
        return (f"{d['shares']:,.1f}M shares for {d['value']:,.0f} ({d['value'] / d['shares']:,.2f} a share) to "
                f"{d.get('period_end', '?')} ({d.get('source', '')}), retired as reported in year 1")
    return f"no buyback this year worth {BUYBACK_MATERIAL:.0%} of market value or more"


def static_checks(m, rep):
    # 0.1: every input carries a reason and a source
    # v1.21 (outside review of v1.18): a source of "TBD" and a reason of YAML null both passed, because any text
    # counted, and `str(None)` is the text "None". A reason must say something (rules.blank), and a source must name
    # at least one id of the source list.
    import rules
    ids = {str(s.get("id")) for s in m.get("sources", [])}
    missing = []

    def src_problem(v):
        if rules.blank(v):
            return "no source"
        named = rules.source_ids(v)
        if not named:
            return f"source {str(v)[:40]!r} names no source id (S1, S2...)"
        return ""               # an id that is not in the list is reported by "Source ids resolve"

    def need_both(where, p, fields=("reason", "source"), plain_source_ok=False):
        for f in fields:
            v = p.get(f)
            if f == "source":
                prob = "" if (plain_source_ok and not rules.blank(v)) else src_problem(v)
                if prob:
                    missing.append(f"{where}: {prob}")
            elif rules.blank(v):
                missing.append(f"{where}: no {f}" + (f" ({str(v)[:20]!r} is a placeholder)"
                                                     if v is not None and str(v).strip() else ""))
    for key in expr_sheet_keys(m):
        for ln in m.get(key_section(key), {}).get("lines", []):
            p = ln.get("param")
            if p:
                # the credit line is model plumbing (zero unless cash runs short), not a sourced assumption
                need_both(f"{TITLES[key]} / {ln['name']}", p, plain_source_ok=ln.get("role") == "credit_line")
    for field, p in m.get("equity", {}).items():
        if isinstance(p, dict):
            # base "ke" is a method rule (buyback price grows at the cost of equity), so it needs a reason only
            need_both(f"Changes in Equity / {field}", p, ("reason",) if p.get("base") == "ke" else ("reason", "source"))
    k = m.get("cost_of_equity", {})
    need = [("S&P 500 inputs", k.get("sp500", {}).get("source")), ("risk-free rate", k.get("risk_free_source")),
            ("current price", k.get("price_source")), ("historical beta", k.get("historical_beta", {}).get("source")),
            ("equity risk premium", k.get("erp_source")),
            ("company capital structure", k.get("company_capital_structure", {}).get("source"))]
    fw = k.get("forward_beta", {})
    if fw.get("available", True):
        need.append(("forward beta", fw.get("source")))
    elif rules.blank(fw.get("reason")):
        missing.append("Ke / forward beta: marked unavailable with no reason")
    need += [(f"peer {p.get('ticker')}", p.get("source")) for p in k.get("comparable_peers", [])]
    missing += [f"Ke / {what}: {src_problem(v)}" for what, v in need if src_problem(v)]
    if rules.blank(m.get("dcf", {}).get("terminal_growth_reason")):
        missing.append("DCF / terminal growth: no reason")
    rep.verdict("Every input has a reason and a source", "0.1", missing, "all inputs carry both", limit=10)
    restated_segments_check(m, rep)
    debt_bridge_check(m, rep)
    # v1.21 (outside review, Deere): dividends declared per share were forecast as a percentage of revenue (4.77
    # beside 6.48 on Changes in Equity). A per-share figure is never a share of sales.
    try:
        isl = (m.get("income_statement") or {}).get("lines", [])
        revs = [ln["name"] for ln in isl if ln.get("role") == "revenue"]
        per = [ln for ln in isl if not ln.get("header") and (
            ln.get("format") == "num2" or re.search(r"per (common |ordinary |diluted |basic )?share", str(ln.get("name")),
                                                    re.I))]
        off = [ln["name"] for ln in per
               if "{param}" in str(ln.get("forecast", "")) and (
                   any("{" + r + "}" in str(ln.get("forecast", "")) for r in revs)
                   or "% of revenue" in str((ln.get("param") or {}).get("label", "")))]
        if per:
            rep.verdict("Per-share lines are not a share of sales", "0.1",
                        [f"{n}: forecast as a percentage of revenue. Link a dividend per share to "
                         f"{{Eq:Dividend per share}}; hold or build any other per-share line from its own driver"
                         for n in off], f"{len(per)} per-share line(s), none forecast from revenue")
    except Exception:                  # noqa: BLE001
        pass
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

    rep.verdict("Required schedules are built", "0.34", required_schedules(m),
                "capital spending, depreciation and amortization run through the Schedules sheet")

    rep.verdict("Cover dividend is the latest declaration", "0.34", dividend_problems(m),
                dividend_ok(m))

    rep.verdict("Depreciation and amortization are counted once", "0.35", da_problems(m),
                "amortization of intangibles has its own history, within the cash flow statement's line where it has one")

    rep.verdict("Completed buybacks keep their reported shares", "0.35", buyback_problems(m), buyback_ok(m))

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
_REF = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_][\w.]*))!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)"
                  r"|(?<![A-Za-z_!$'\d.])(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)(?![\w(!])")


def precedents(wb, start):
    """Every cell the start cells' formulas read, directly or through other cells: (sheet title, row, col)."""
    from openpyxl.utils.cell import range_boundaries
    seen, todo = set(), list(start)
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        sh, r, c = key
        if sh not in wb.sheetnames:
            continue
        v = wb[sh].cell(r, c).value
        if not (isinstance(v, str) and v.startswith("=")):
            continue
        f = re.sub(r'"[^"]*"', '""', v)
        for mo in _REF.finditer(f):
            sheet = (mo.group(1) or "").replace("''", "'") or mo.group(2) or sh
            rng = mo.group(3) or mo.group(4)
            try:
                c1, r1, c2, r2 = range_boundaries(rng.replace("$", ""))
            except ValueError:
                continue
            if (r2 - r1 + 1) * (c2 - c1 + 1) > 20000:
                continue
            for rr in range(r1, r2 + 1):
                for cc in range(c1, c2 + 1):
                    if (sheet, rr, cc) not in seen:
                        todo.append((sheet, rr, cc))
    return seen


def value_path_check(b, wb, rep):
    """v2.5 (outside review of the v2.4 runs: Philip Morris's capex assumption moved from 3.4% to 4.4% of revenue and
    the value did not move, because the balance-sheet-derived FCFE never read that schedule): every forecast
    assumption feeds the value per share, or says it is kept for reference. A warning, so the reader knows which
    inputs are display only."""
    D = b.rows["DCF"]
    start = [(TITLES["DCF"], D[k], 2) for k in ("Value per share", "12-month target") if k in D]
    seen = precedents(wb, start)
    # display by design: with operating income built on the Revenue sheet (rule 0.17a) the income statement's cost
    # lines above it only split that figure into costs, and diluted shares serve earnings per share
    oi = role_line(b.m, "income_statement", "operating_income")
    oi_row = b.rows["IS"].get(oi) if oi else None
    oi_built = bool(oi_row) and bool(operating_income_link(b.m)[0])
    idle, kept, shown = [], [], []
    for key in b.expr_sheets:
        for ln in b.m.get(key_section(key), {}).get("lines", []):
            p = ln.get("param")
            if not p or ("param", ln["name"]) not in b.rows[key]:
                continue
            r = b.rows[key][("param", ln["name"])]
            if any((TITLES[key], r, c) in seen for c in b.fcols):
                continue
            label = f"{TITLES[key]} / {ln['name']} ({p.get('label', 'assumption')})"
            if ln.get("reference") or p.get("reference"):
                kept.append(label)
            elif key == "IS" and ((oi_built and b.rows["IS"][ln["name"]] < oi_row)
                                  or re.search(r"dilut|per share|\bEPS\b", ln["name"], re.I)):
                shown.append(ln["name"])
            else:
                idle.append(label)
    ok = ("every forecast assumption feeds the value per share"
          + (f"; display only by design: {', '.join(shown[:6])} (cost lines split operating income built on the "
             f"Revenue sheet; diluted shares serve earnings per share)" if shown else "")
          + (f"; kept for reference, moving nothing: {', '.join(kept[:6])}" if kept else ""))
    rep.verdict("Every assumption moves the value", "0.1",
                [f"{x}: no cell on the way to the value per share reads it, so changing it changes nothing. Make "
                 f"the model use it, remove it, or mark the line `reference: true` if it is only there to show "
                 f"something" for x in idle], ok, level="WARN", limit=4)


def formula_checks(b, path, rep):
    wb = openpyxl.load_workbook(path)
    value_path_check(b, wb, rep)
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
            # v1.20 (NFLX b live, v1.17 round: cash at 6.4% of revenue against a 16.3% minimum sat under Passed):
            # a departure with its reason is a judgment to review, so it shows under Warnings, as rule 0.26's do
            rep.warn(check, rule, f"{detail}; your call, because: {why(key)[:200]}")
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
                # v1.20 (MCD a 47.0% vs 46.1%, DAL b 10.5% vs 9.7%): a margin past the range but inside the
                # 1-point allowance passed with a line that read as if it were inside; the line now says which
                edge = ""
                if not off and (mg[-1] > hi or mg[-1] < lo):
                    edge = (f" ({abs(mg[-1] - (hi if mg[-1] > hi else lo)) * 100:.1f} points "
                            f"{'above' if mg[-1] > hi else 'below'} the range, inside the "
                            f"{R16.MARGIN_BAND * 100:.0f}-point allowance)")
                gate("Final-year operating margin inside the 5-year range", off,
                     f"{b.fcst[-1]} {mg[-1]:.1%}; the last {len(hist)} years ran {lo:.1%} to {hi:.1%}{edge}",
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


def dcf_timing_check(rep, b, V, D, m, ke):
    """v1.21 (outside review of v1.18, Dec 13 2026). The DCF dated Home Depot's and Johnson & Johnson's forecast
    years a year early, and counted in full a year that was partly over (Deere). Nothing checked the dates. Here the
    period ends are read back from the recalculated sheet and tested against the last reported year end, and the
    present value of the forecast years is rebuilt from the dates and the raw FCFE row alone (the sheet's own
    weighted rows are not used) for both the value today and the 12-month target."""
    import datetime as _dt
    if "cv_date" not in D or not num(ke):
        return
    c = m.get("company") or {}
    cols = list(range(3, 3 + len(b.fcst)))

    def d_(v):
        return v.date() if isinstance(v, _dt.datetime) else v if isinstance(v, _dt.date) else None
    ends = [d_(V.get("DCF", D["cv_date"], col)) for col in cols]
    val = d_(V.get("DCF", D["Valuation date"], 2))
    tgt = d_(V.get("DCF", 4, 7))
    if not val or not all(ends):
        rep.fail("Forecast years are dated after the last reported year", "0.12",
                 "the DCF sheet's period ends or valuation date could not be read as dates")
        return
    bad = []
    la = None
    try:
        la = _dt.date.fromisoformat(str(c.get("last_actual_period_end"))[:10])
    except (TypeError, ValueError):
        pass
    if la:
        gap0 = (ends[0] - la).days
        if not 357 <= gap0 <= 378:
            bad.append(f"{b.fcst[0]} ends {ends[0]}, {gap0} days after the last reported year end {la} (a fiscal "
                       f"year is 52 or 53 weeks)")
    for (y0, e0), (y1, e1) in zip(zip(b.fcst, ends), zip(b.fcst[1:], ends[1:])):
        if not 357 <= (e1 - e0).days <= 378:
            bad.append(f"{y1} ends {e1}, {(e1 - e0).days} days after {y0} ({e0})")
    shown = ", ".join(e.isoformat() for e in ends)
    basis = str(c.get("forecast_period_ends_basis", "")).strip()
    if bad:
        rep.fail("Forecast years are dated after the last reported year", "0.12", "; ".join(bad[:4])
                 + ". Set company.forecast_period_ends: one date per forecast year, each one fiscal year after "
                   "the one before, starting from company.last_actual_period_end")
    elif la:
        rep.passed("Forecast years are dated after the last reported year", "0.12",
                   f"last reported year ended {la}; forecast years end {shown}" + (f" ({basis[:140]})" if basis else ""))
    elif str(c.get("fiscal_year_end", "")) == "12-31" and all((e.month, e.day) == (12, 31) for e in ends) \
            and b.hist and str(b.hist[-1])[:4].isdigit() and ends[0].year == int(str(b.hist[-1])[:4]) + 1:
        rep.passed("Forecast years are dated after the last reported year", "0.12",
                   f"calendar fiscal year: {b.hist[-1]} ended December 31; forecast years end {shown}")
    else:
        rep.warn("Forecast years are dated after the last reported year", "0.12",
                 f"forecast years end {shown}, built from the year labels and company.fiscal_year_end; the model "
                 f"does not give company.last_actual_period_end, so this could not be checked against the last "
                 f"reported year end. A company whose fiscal year label differs from the calendar year of its "
                 f"year end (January year ends, 52/53-week years) needs company.forecast_period_ends")
    hz = (ends[-1] - val).days / 365.0
    if hz < 4.5:
        (rep.fail if la else rep.warn)(
            "Forecast horizon of at least 4.5 years", "0.16",
            f"the last forecast year ends {ends[-1]}, {hz:.2f} years after the valuation date {val}: add a forecast "
            f"year")
    else:
        rep.passed("Forecast horizon of at least 4.5 years", "0.16",
                   f"the last forecast year ends {ends[-1]}, {hz:.2f} years after the valuation date {val}")
    out, worst = [], 0.0
    for name, date, kf, kpv in (("value today", val, "cv_f", "cv_pv"), ("12-month target", tgt, "tm_f", "tm_pv")):
        if not date or kf not in D:
            continue
        f = [V.get("DCF", D[kf], col) for col in cols]
        pv = [V.get("DCF", D[kpv], col) for col in cols]
        if not all(num(x) for x in f + pv):
            continue
        ts = [max((e - date).days / 365.0, 0.0) for e in ends]
        mine = sum(x * min(t, 1.0) / (1 + ke) ** t for x, t in zip(f, ts))
        got = sum(pv)
        worst = max(worst, abs(mine - got) / max(abs(got), 1.0))
        counted = ", ".join(f"{y} {min(t, 1.0):.3f}" for y, t in zip(b.fcst, ts) if t < 1.0) or "every year in full"
        out.append(f"{name} at {date}: PV of the forecast years {fmt(got)} on the sheet, {fmt(mine)} rebuilt from "
                   f"the dates and raw FCFE (part of the year counted: {counted})")
    if out:
        rep.verdict("DCF timing rebuilt from dates and raw FCFE", "0.16",
                    [] if worst <= 0.0005 else ["the sheet's discounted cash flows do not match a rebuild from its "
                                                "own dates: " + "; ".join(out)], "; ".join(out))
    if ends[0] < val:
        rep.warn("Share count date for the 12-month target", "0.16",
                 f"the 12-month target divides by the share count at the end of {b.fcst[0]} ({ends[0]}), a date "
                 f"that had passed on the valuation date {val} (the hand models' convention, kept). That year is an "
                 f"estimate until its 10-K arrives: check its closing share count against the latest reported "
                 f"count")


def terminal_figures(b, V, m, g):
    """v2.5: the terminal year is the last column of the Derived Cash Flow. Its figures, read from the recalculated
    workbook: the terminal FCFE in use and the cells behind it, and the cash-flow bridge of rule 0.15 (final FCFE less
    its net borrowing, grown at g, plus debt x g) worked out here for reference, as the DCF sheet showed it before."""
    t = getattr(b, "terminal", None)
    tc = getattr(b, "cf_terminal_col", None)
    if not t or not tc:
        return None
    cf, last, prev = b.rows["CF"], b.fcols[-1], b.fcols[-2]
    out = {"tf": V.get("CF", cf["FCFE"], tc), "ni_t": V.get("CF", cf["Net income"], tc),
           "ff": V.get("CF", cf["FCFE"], last), "roe_on": t["roe_on"], "policy": t["policy"]}
    ni_name = m["income_statement"]["net_income_line"]
    out["ni"] = V.get("IS", b.rows["IS"][ni_name], last)
    dl = [V.get("BS", r, last) for r in t["debt_rows"]]
    dp = [V.get("BS", r, prev) for r in t["debt_rows"]]
    dl = sum(x for x in dl if num(x)) if t["debt_rows"] else 0.0
    dp = sum(x for x in dp if num(x)) if t["debt_rows"] else 0.0
    out["debt"], out["nb"] = dl, dl - dp
    lev = 1.0 if t["policy"] == "constant_leverage" else 0.0
    if num(out["ff"]) and num(g):
        out["base"] = out["ff"] - (out["nb"] if t["policy"] != "as_is" else 0.0)
        out["ref"] = out["base"] * (1 + g) + dl * g * lev
    if t["roe_on"]:
        out["roe"] = V.get("DCF", b.rows["DCF"]["Return on new equity"], 2)
        out["rr"] = g / out["roe"] if num(g) and num(out["roe"]) and out["roe"] else None
    cap = [ln["name"] for ln in m.get("schedules", {}).get("lines", []) if ln.get("role") == "capex"]
    dep = [ln["name"] for ln in m.get("schedules", {}).get("lines", []) if ln.get("role") == "depreciation"]
    if cap and dep:
        c_, d_ = V.get("Sch", b.rows["Sch"][cap[0]], last), V.get("Sch", b.rows["Sch"][dep[0]], last)
        out["reinvest"] = c_ / d_ if num(c_) and num(d_) and d_ else None
    return out


_SUBJ = r"(?:valuation|value|base case|base-case|target|fair value|dcf|model|estimate)"
_PRICE = r"(?:price|market|stock|shares?)"
_UP = r"(?:above|over|exceeds?|higher than|ahead of|a premium to)"
_DOWN = r"(?:below|under|lower than|short of|beneath|a discount to)"
_SIDE = re.compile(r"\b(?:bull|bear|upside case|downside case|today'?s (?:market )?premium|severe|stress)", re.I)
_KE_QUOTE = re.compile(r"\b(?:cost of equity|ke|coe|required return)\b[^.%\d]{0,40}?(\d{1,2}(?:\.\d+)?)\s*%"
                       r"|(\d{1,2}(?:\.\d+)?)\s*%\s*(?:cost of equity|ke\b|coe\b|required return)", re.I)


def rationale_claims(text):
    """What a rationale says about value against price, sentence by sentence: [(sentence, 'value above' or 'value
    below', subject)]. Clauses about the bull or bear case or today's premium are left out."""
    out = []
    for sent in re.split(r"(?<=[.;!?])\s+", str(text or "")):
        if _SIDE.search(sent):
            continue
        w60, w40 = r"(?:[^.;]|\.(?=\d)){0,60}?", r"(?:[^.;]|\.(?=\d)){0,40}?"     # a decimal point is no full stop
        for pat, claim in ((rf"\b({_SUBJ})\b{w60}\b{_UP}\b{w40}\b{_PRICE}\b", "value above"),
                           (rf"\b({_SUBJ})\b{w60}\b{_DOWN}\b{w40}\b{_PRICE}\b", "value below"),
                           (rf"\b{_PRICE}\b{w60}\b{_UP}\b{w40}\b({_SUBJ}|range)\b", "value below"),
                           (rf"\b{_PRICE}\b{w60}\b{_DOWN}\b{w40}\b({_SUBJ}|range)\b", "value above")):
            mo = re.search(pat, sent, re.I)
            if mo:
                out.append((sent.strip(), claim, mo.group(1).lower()))
                break
    return out


def rationale_check(rep, m, ke, ke_t, estimates, analyst, vps, tgt, price):
    """v2.5: the rationale's words against the Cover's cells. A sentence that puts the value above the price when the
    model's value is below it (or the other way round), by more than 2%, or a cost of equity quoted at a figure the
    model does not have (the one it uses, the one at today's premium, an estimate on the Ke sheet or the analysts'
    range), blocks the run until the words are fixed. The words are the run's; the figures are the workbook's."""
    text = str((m.get("cover") or {}).get("rating_rationale") or "")
    if not text.strip() or not all(num(x) for x in (vps, price)) or price <= 0:
        rep.passed("Rationale agrees with the Cover", "0.6", "no rationale to read" if not text.strip() else
                   "no value or price to compare")
        return
    bad = []
    for sent, claim, subj in rationale_claims(text):
        ref = tgt if subj == "target" and num(tgt) else vps
        gap = ref / price - 1
        if (claim == "value above" and gap < -0.02) or (claim == "value below" and gap > 0.02):
            bad.append(f"\"{sent[:140]}\" says the {'12-month target' if ref is tgt else 'value'} is "
                       f"{claim.split()[1]} the price, but the Cover shows {ref:,.2f} against {price:,.2f} "
                       f"({gap:+.0%})")
    allowed = [x for x in [ke, ke_t] + list(estimates) if num(x)]
    lo, hi = analyst if all(num(x) for x in analyst) else (None, None)
    for mo in _KE_QUOTE.finditer(text):
        fig = mo.group(1) or mo.group(2)
        if re.search(r"impl|peer|analyst|publish|consensus", text[max(0, mo.start() - 60):mo.end()], re.I):
            continue                    # the price's implied rate or another's figure, not this model's
        q = float(fig) / 100
        dec = len(fig.split(".")[1]) if "." in fig else 0
        tol = max(0.5 * 10 ** (-dec) / 100, 0.0005) + 1e-9
        if not allowed or any(abs(q - a) <= tol for a in allowed) or (lo is not None and lo - tol <= q <= hi + tol):
            continue
        bad.append(f"the rationale quotes a cost of equity of {fig}%, which is not a figure of this model (it uses "
                   f"{ke:.2%}" + (f", and {ke_t:.2%} at today's premium" if num(ke_t) else "") + ")")
    rep.verdict("Rationale agrees with the Cover", "0.6",
                [x + ". Rewrite `cover.rating_rationale` from the Cover's figures" for x in bad],
                f"{len(rationale_claims(text))} statement(s) of value against price and "
                f"{len(_KE_QUOTE.findall(text))} cost of equity figure(s) agree with the Cover")


def reverse_dcf(rep, b, V, D, m, ke, g, price, vps):
    """v1.5: what the market price implies, shown beside the value (display only; it changes no number). The model's
    own discounting is rebuilt from the recalculated DCF sheet, checked against its value per share, then solved for
    the terminal growth that gives today's price (Ke held) and the Ke that gives it (g held)."""
    try:
        tfig = terminal_figures(b, V, m, g)
        if not all(num(x) for x in (ke, g, price, vps)) or "cv_t" not in D or not tfig:
            return None
        cols = range(3, 3 + len(b.fcst))
        ts = [V.get("DCF", D["cv_t"], c) for c in cols]
        ws = [V.get("DCF", D["cv_w"], c) for c in cols]
        shares = V.get("DCF", D["Shares, current (millions)"], 2)
        if not all(num(x) for x in ts + ws + [shares]) or shares <= 0:
            return None
        if tfig["roe_on"]:
            ni, roe = tfig["ni"], tfig["roe"]
            tf = lambda gg: ni * (1 + gg) * (1 - gg / roe)                       # noqa: E731
        else:
            base, debt = tfig["base"], tfig["debt"]
            lev = 1.0 if tfig["policy"] == "constant_leverage" else 0.0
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
                + ("net income x (1+g) x (1 - g / return on new equity)" if tfig["roe_on"] else
                   "the terminal year on the Derived Cash Flow"))
        except Exception:              # noqa: BLE001
            pass
        if noa:
            rep.facts["Non-operating assets added"] = (f"{noa:,.1f} ($ millions), {noa / shares:,.2f} a share; value "
                                                       f"without them {vps - noa / shares:,.2f}")
        base_value = value
        value = lambda k, gg: base_value(k, gg) + noa / shares                   # noqa: E731
        if abs(value(ke, g) - vps) > max(0.01, 0.001 * abs(vps)):
            return None                                                          # layout changed: say nothing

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
        # v2.2: the Price Implied sheet makes the same two solves in cells, over the same ranges
        g_imp = solve(lambda gg: value(ke, gg) - price, analysis.G_LOW, ke - analysis.G_GAP)
        k_imp = solve(lambda k: value(k, g) - price, g + analysis.KE_GAP, analysis.KE_HIGH)
        rep.facts["Reverse DCF (what the price implies)"] = (
            f"at {price:,.2f}: terminal growth {'n/a' if g_imp is None else f'{g_imp:.2%}'} with Ke held at {ke:.2%}, "
            f"or Ke {'n/a' if k_imp is None else f'{k_imp:.2%}'} with g held at {g:.2%}; the model uses {g:.2%} and "
            f"{ke:.2%}")
        return {"g": g_imp, "ke": k_imp}
    except Exception:                  # noqa: BLE001 - a display line never blocks the check
        return None


def implied_check(rep, b, V, solved):
    """v2.2: the Price Implied sheet solves the same two questions in cells (a bisection worked beside the sheet).
    Its answers are compared with the checker's own solve above: two workings of one question, so a slip in either
    shows."""
    cells = getattr(b, "implied", None)
    if not cells or solved is None or "Implied" not in b.ws:
        return
    off = []
    for key, what in (("g", "terminal growth"), ("ke", "cost of equity")):
        sheet, mine = V.get("Implied", cells[key], 2), solved.get(key)
        if mine is None and not num(sheet):
            continue                                                             # both say there is no answer
        if not (num(sheet) and num(mine) and abs(sheet - mine) <= 1e-5):
            off.append(f"implied {what}: the sheet says {fmt(sheet, 5) if num(sheet) else repr(sheet)}, the checker "
                       f"{fmt(mine, 5) if num(mine) else 'no answer'}")
    tie = V.get("Implied", cells["tie"], 2)
    vps = V.get("DCF", b.rows["DCF"]["Value per share"], 2)
    if not (num(tie) and num(vps) and abs(tie - vps) <= 0.005):
        off.append(f"the sheet's value formula gives {fmt(tie, 2) if num(tie) else repr(tie)} at the model's own "
                   f"inputs, the DCF sheet {fmt(vps, 2)}")
    rep.verdict("Price Implied agrees with the checker's own solve", "0.31", off,
                "implied terminal growth and implied cost of equity match to 0.001 point; the sheet's value formula "
                "returns the DCF value")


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
def sp500_growth_source(sp_, rep):
    """S&P 500 growth is quoted, dated and read from the one fixed series (v2.4, item 30: on Dec 14 2026 two runs
    used 20.2% and a third 13% from another publisher on the same day, so their costs of equity differed)."""
    if str(sp_.get("growth_basis", "")).lower() != "lteg":
        return
    miss = [f for f in ("growth_quote", "growth_asof") if not str(sp_.get(f, "")).strip()]
    rep.verdict("S&P 500 growth is quoted and dated", "0.3",
                [f"sp500.{f} is missing: copy the line that states the figure, and its date" for f in miss],
                f"as of {sp_.get('growth_asof')}: {str(sp_.get('growth_quote'))[:120]}")
    if miss:
        return
    import rules as _rules
    pub = _rules.standard_sources([sp_.get("growth_quote"), sp_.get("growth_publisher"), sp_.get("source")],
                                  _rules.GROWTH_SOURCES)
    if pub:
        rep.passed("S&P 500 growth comes from the one fixed source", "0.3", pub[0])
    else:
        rep.warn("S&P 500 growth comes from the one fixed source", "0.3",
                 "every run reads S&P 500 growth from one series, the LSEG I/B/E/S long-term growth (LTEG) that "
                 "Yardeni Research charts; name it in `growth_quote` or `growth_publisher`. Other publishers "
                 "(FactSet's calendar-year growth, a bank's forecast) give figures several points apart, so same-day "
                 "runs would get different costs of equity")


def parts_problems(m, b, V):
    """v2.5.2 (Delta live, Dec 15 2026): lines that split a reported total by member (passenger, cargo, other
    revenue) added up to 88.67 billion against total revenue of 73.13 billion. Where the parts add up to their
    total in the reported years, they must add up in every forecast year too."""
    is_lines = m["income_statement"]["lines"]
    groups = {}
    for ln in is_lines:
        if ln.get("member") and not ln.get("header") and ln.get("concept") and ln["name"] in b.rows["IS"]:
            groups.setdefault(ln["concept"], []).append(ln["name"])
    cols, years = b.hcols + b.fcols, b.hist + b.fcst
    out, n = [], 0
    for c, names in groups.items():
        face = next((x for x in is_lines if x.get("concept") == c and not x.get("member") and not x.get("header")
                     and x["name"] in b.rows["IS"]), None)
        if not face or len(names) < 2:
            continue
        tot = V.line("IS", face["name"], cols)
        parts = [V.line("IS", nm, cols) for nm in names]

        def gap(i):
            vals = [p_[i] for p_ in parts]
            return sum(vals) - tot[i] if all(num(v) for v in vals) and num(tot[i]) else None

        def off(i):
            g = gap(i)
            return g is not None and abs(g) > 2 + 0.005 * abs(tot[i])

        hist = [i for i in range(b.nh) if gap(i) is not None]
        if not hist or any(off(i) for i in hist):
            continue                    # the parts never added up to the total, so nothing to hold them to
        n += 1
        bad = [i for i in range(b.nh, len(cols)) if off(i)]
        if bad:
            i = bad[0]
            out.append(f"{face['name']}: {', '.join(names[:3])}{'...' if len(names) > 3 else ''} add up to "
                       f"{fmt(tot[i] + gap(i))} in {years[i]} against the total {fmt(tot[i])} "
                       f"({len(bad)} forecast year(s) off; they add up in the reported years)")
    return out, n


GROSS_NAME = re.compile(r"^\s*gross (profit|margin)\b", re.I)


def sign_problems(m, b, V):
    """v2.5.2 (Salesforce live, Dec 15 2026: cost of revenues went negative in the forecast, gross margin came out at
    122% and the balancing sales and marketing line grew larger than revenue; the value did not move because the
    operating margin sets operating income). Every cost line between revenue and operating income keeps the sign it
    has in every reported year, no cost line grows larger than revenue when it never was, and gross margin stays at
    or below 100%."""
    is_lines = m["income_statement"]["lines"]
    rev, oi = role_line(m, "income_statement", "revenue"), role_line(m, "income_statement", "operating_income")
    names = [ln["name"] for ln in is_lines]
    if not rev or not oi or rev not in names or oi not in names:
        return [], 0
    rh, rf = V.line("IS", rev, b.hcols), V.line("IS", rev, b.fcols)
    out, n = [], 0
    for ln in is_lines[names.index(rev) + 1:names.index(oi)]:
        if ln.get("header") or ln.get("member") or "sum" in ln or "formula" in ln or not ln.get("history") \
                or ln["name"] not in b.rows["IS"]:
            continue
        h = V.line("IS", ln["name"], b.hcols)
        nz = [v for v in h if num(v) and abs(v) > 0.5]
        if len(nz) < 3 or not (all(v > 0 for v in nz) or all(v < 0 for v in nz)):
            continue
        n += 1
        pos = nz[0] > 0
        f = V.line("IS", ln["name"], b.fcols)
        flip = [(y, v) for y, v in zip(b.fcst, f) if num(v) and abs(v) > 0.5 and (v > 0) != pos]
        if flip:
            out.append(f"{ln['name']}: {'positive' if pos else 'negative'} in every reported year, "
                       f"{fmt(flip[0][1])} in {flip[0][0]} ({len(flip)} forecast year(s) with the other sign)")
            continue
        under = all(abs(v) < abs(r) for v, r in zip(h, rh) if num(v) and num(r) and r)
        big = [(y, v, r) for y, v, r in zip(b.fcst, f, rf) if num(v) and num(r) and r and abs(v) > abs(r)]
        if under and big:
            y, v, r = big[0]
            out.append(f"{ln['name']}: {fmt(v)} in {y} is more than revenue {fmt(r)} (below revenue in every "
                       f"reported year)")
    gp = next((ln for ln in is_lines if ln["name"] in b.rows["IS"] and not ln.get("member") and not ln.get("header")
               and (ln.get("concept") == "us-gaap:GrossProfit" or GROSS_NAME.search(ln["name"]))), None)
    if gp:
        n += 1
        g = V.line("IS", gp["name"], b.fcols)
        hi = [(y, v / r) for y, v, r in zip(b.fcst, g, rf) if num(v) and num(r) and r > 0 and v / r > 1.0 + 1e-6]
        if hi:
            out.append(f"{gp['name']}: gross margin {hi[0][1]:.0%} in {hi[0][0]}, above 100% of revenue "
                       f"({len(hi)} forecast year(s)); a cost line has the wrong sign")
    return out, n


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

    # v2.5.2: parts add up to their reported totals; costs keep their reported signs (rule 0.35)
    bad, n = parts_problems(m, b, V)
    if n or bad:
        rep.verdict("Revenue parts add up to the total", "0.35", bad,
                    f"{n} split(s) of a reported total add up to it in every forecast year")
    bad, n = sign_problems(m, b, V)
    rep.verdict("Costs keep their reported signs", "0.35", bad,
                f"{n} cost line(s) keep the sign they have in every reported year; no cost line above revenue; "
                f"gross margin at most 100%")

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
    na = negative_assets(b, V)              # v2.5: no asset line below zero in the base case either
    rep.verdict("No asset below zero", "5", [x + ": an asset cannot be negative" for x in na],
                "every balance-sheet asset line stays at or above zero in every forecast year")
    # v1.5: the credit line is a bear-case safety valve with no interest (it would make the workbook circular). A
    # base case that draws on it borrows for free, which overstates FCFE (AMZN v1.4 run c: 2026 FCFE -122.6B and
    # cash at zero, passed with warnings). The base case must fund itself: debt issued at a rate, lower buybacks,
    # or a different capex path.
    long_run_checks(rep, b, V, m)
    steady_checks(rep, b, V, m)
    run_consistency_checks(rep, b, V, m)
    finance_arm_funding_check(rep, b, V, m)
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
    sp500_growth_source(sp_, rep)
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
            # v2.5 (Sravan, Dec 15): the rating reads the cost of equity the model uses; today's premium is shown
            rep.facts["Rating test"] = (
                f"expected 12-month return (value change plus dividend yield) against the cost of equity used: "
                f"{r_main:+.1%} vs {ke:.2%} ({'clears: BUY' if r_main >= ke else 'falls short: DO NOT BUY'}). "
                f"For information, at today's premium: {r_today:+.1%} vs {ke_t:.2%}. The rating asks whether the "
                f"stock earns its cost of equity, so a price inside the value range can still be DO NOT BUY")
        except Exception:              # noqa: BLE001
            pass
    elif "tgt_today" in K:
        rep.fail("12-month value at today's premium computes", "0.2", f"value {tgt_t}")
    # v2.5 (outside review of the v2.4 runs: Stryker's rationale said "the base case sits modestly above the current
    # price" beside a Cover that showed the price 20% above the top of the value range, and quoted costs of equity
    # of 9.6% and 8.2% for a model at 9.12% and 7.89%): the run's own words must agree with the Cover
    try:
        rationale_check(rep, m, ke, ke_t, [e for e, _ in est.values()], (lo_, hi_), vps, tgt, price)
    except Exception as exc:          # noqa: BLE001
        rep.warn("Rationale agrees with the Cover", "0.6", f"could not be checked: {exc}")
    if all(isinstance(x, (int, float)) for x in (lo_, hi_)) and num(ke) and str(ar.get("source", "")).strip():
        # v1.21 (review, Dec 13 2026): 6.65% beside a 6.95%-8.01% range was printed as "inside", because the
        # alert allows 50 basis points either side. The range and the allowance are now said apart: where the
        # figure sits against the range itself, then whether that is within the allowance. The alert is unchanged.
        def place(x):
            if not num(x):
                return "not computed", False
            if lo_ <= x <= hi_:
                return "inside the range", True
            gap, side = (lo_ - x, "below") if x < lo_ else (x - hi_, "above")
            bp = gap * 1e4
            ok = gap <= KE_RANGE_ALLOWANCE + 1e-12
            return (f"{'less than 1 basis point' if bp < 0.95 else f'{bp:.0f} basis points'} {side} the range, "
                    + (f"within the {KE_RANGE_ALLOWANCE * 1e4:.0f} basis point allowance" if ok else
                       f"outside the {KE_RANGE_ALLOWANCE * 1e4:.0f} basis point allowance")), ok

        def inside(x):
            return place(x)[1]
        txt = (f"analysts {lo_:.2%}-{hi_:.2%} ({str(ar.get('who', ''))[:120]}, as of {ar.get('asof', '?')}, "
               f"{ar['source']}); main Ke {ke:.2%} is {place(ke)[0]}"
               + (f"; at today's premium {ke_t:.2%} is {place(ke_t)[0]}" if num(ke_t) else ""))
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

    dcf_timing_check(rep, b, V, D, m, ke)
    implied_check(rep, b, V, reverse_dcf(rep, b, V, D, m, ke, g, price, vps))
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
            # v1.21 (review): candidates below 2% each are judged together (rules.stakes_to_call), as the three
            # tests judge listed stakes; repeated disclosures of one stake count once
            big, how_s = (_r16.stakes_to_call(cands, shares_ * vps) if num(shares_) and shares_ else ([], ""))
            open_ = [c for c in big if not any(
                str(x.get("name", "")).strip().lower() == str(c["name"]).strip().lower()
                or (num(x.get("value_musd")) and abs(x["value_musd"] - c["value_musd"]) <= 0.01 * abs(c["value_musd"]))
                for x in listed)]
            why_s = str((m.get("dcf") or {}).get("stakes_reason", "")).strip()
            txt = "; ".join(f"{c['name']} {c['value_musd']:,.0f} ({abs(c['value_musd']) / shares_ / vps:.1%} of value)"
                            for c in open_[:4])
            if not big:
                rep.passed("Stakes in the filing each have a call", "0.26",
                           "none at 2% of value or more, alone or together")
            elif not open_:
                rep.passed("Stakes in the filing each have a call", "0.26",
                           f"{len(big)} at 2% of value or more" + (f" ({how_s})" if how_s else "")
                           + ", each listed under non-operating assets")
            elif why_s:
                rep.warn("Stakes in the filing each have a call", "0.26", f"not listed: {txt}; because: {why_s[:200]}")
            else:
                rep.fail("Stakes in the filing each have a call", "0.26",
                         f"not listed: {txt}" + (f"; {how_s}" if how_s else "")
                         + ". List each under `dcf.non_operating_assets` (include true or false by "
                         f"the three tests), or say in `dcf.stakes_reason` why it is not a stake (it repeats another "
                         f"line, or it is an operating asset)")
    except Exception:                  # noqa: BLE001
        pass

    # ---- warnings, shown for review
    if num(tvs):
        (rep.warn if tvs > 0.75 else rep.passed)("Terminal value share of PV", "5", f"{tvs:.1%} (flag above 75%)")
    policy = m.get("dcf", {}).get("terminal_policy", "constant_leverage")
    tfig = terminal_figures(b, V, m, g)
    if tfig:
        tf, nb, ff = tfig["tf"], tfig["nb"], tfig["ff"]
        rep.facts["Terminal bridge"] = (f"{b.fcst[-1]} FCFE {fmt(ff)}, net borrowing {fmt(nb)}; terminal-year FCFE "
                                        f"{fmt(tf)} on the Derived Cash Flow's terminal year "
                                        f"({policy.replace('_', ' ')})")
        if policy == "as_is" and num(nb) and num(ff) and abs(nb) > 0.01 * abs(ff):
            rep.warn("Terminal year financing is sustainable", "0.4",
                     f"{b.fcst[-1]} FCFE includes {fmt(nb)} of net borrowing, grown forever; set terminal_policy")
        else:
            rep.passed("Terminal year financing is sustainable", "0.4", policy.replace("_", " "))
        roe = (m.get("dcf") or {}).get("terminal_return_on_equity")
        if tfig["roe_on"]:
            rv, rr = tfig["roe"], tfig["rr"]
            ref = tfig.get("ref")
            # v2.5: the terminal year is a column of the Derived Cash Flow, its capital expenditure set so equity
            # reinvestment is g / return on new equity; its FCFE must be the rule's figure
            want = tfig["ni"] * (1 + g) * (1 - g / rv) if all(num(x) for x in (tfig["ni"], g, rv)) and rv else None
            if num(tf) and num(want):
                ok_t = abs(tf - want) <= max(0.01, 1e-7 * abs(want))
                (rep.passed if ok_t else rep.fail)(
                    "Terminal year follows its rule", "0.15a",
                    f"terminal-year FCFE {fmt(tf)} on the Derived Cash Flow; {b.fcst[-1]} net income {fmt(tfig['ni'])} "
                    f"x (1+g) x (1 - g / return on new equity) = {fmt(want)}")
            else:
                rep.fail("Terminal year follows its rule", "0.15a",
                         f"the Derived Cash Flow's terminal year did not compute (FCFE {tf}, rule {want})")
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
        if "reinvest" in tfig:
            ratio = tfig["reinvest"]
            # the other side (Sravan, Dec 6 2026, after two AMZN runs at 1.5-1.6x and g 2.5-3%): capex well above
            # depreciation pays for growth the terminal formula never credits, which undervalues the company.
            # The final forecast year should be near steady state, or the model says why not.
            # v1.21 (review, Dec 13 2026): these lines were printed only with the cash-flow terminal, so a model
            # on the return on new equity (the default) showed nothing about its final year: DAL ended at 1.64x
            # depreciation with 2.5% growth and no line said so. The ratio and the terminal-year FCFE under both
            # methods are now shown for every model. The steady-state warning itself (above 1.3x) still applies
            # to the cash-flow terminal only: under the return on new equity it would fire on nearly every model
            # (GD 1.66x, KO 1.59x), which is a call for Sravan, not for a checker fix.
            roe_method = tfig["roe_on"]
            why = str((m.get("dcf") or {}).get("terminal_capex_reason", "")).strip()
            t_used, t_ref = tfig["tf"], tfig.get("ref")
            both = (f"; terminal-year FCFE {fmt(t_used)} on the return on new equity (in use), {fmt(t_ref)} on the "
                    f"cash-flow bridge" if roe_method and num(t_used) and num(t_ref) else "")
            if num(ratio):
                rep.facts["Final-year reinvestment"] = (
                    f"capex / depreciation {ratio:.2f}x in {b.fcst[-1]}; terminal method: "
                    f"{'return on new equity' if roe_method else 'cash-flow bridge'}{both}")
            if not roe_method and num(ratio) and ratio > 1.3 and num(g) and g <= 0.03:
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
                                                                        if num(ratio) and ratio < 1 else "")
                + (both + (f". Reason given for the final year's capex: {why[:160]}" if why else "")
                   + ". The steady-state test (above 1.3x with growth of 3% or less) applies to the cash-flow "
                     "terminal only" if roe_method else ""))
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
    # v1.21 (outside review): the forecast's FCFE is after stock compensation and before cash from option
    # exercises; the reported line is before both. Where the model carries the bridged line, like is compared
    # with like, and both averages are shown.
    like_fcfe = role_line(m, "cash_flow_history", "fcfe_comparable")
    if hist_fcfe:
        h = [x for x in V.line("RCF", hist_fcfe, b.hcols)[-3:] if num(x)]
        avg = sum(h) / len(h) if h else None
        h2 = [x for x in V.line("RCF", like_fcfe, b.hcols)[-3:] if num(x)] if like_fcfe else []
        avg2 = sum(h2) / len(h2) if h2 else None
        ref = avg2 if avg2 is not None else avg
        if ref and ref > 0 and num(fcfe[0]):
            ratio = fcfe[0] / ref
            (rep.warn if not 0.67 <= ratio <= 1.5 else rep.passed)(
                "Forecast FCFE in line with reported history", "0.7",
                f"{b.fcst[0]} derived FCFE {fmt(fcfe[0])} is {ratio:.2f}x the {b.hist[-3]}-{b.hist[-1]} reported "
                f"average {fmt(ref)}" + (f" on the forecast's definition (before stock compensation and cash from "
                                         f"stock plans the average is {fmt(avg)})" if avg2 is not None and avg else "")
                + " (flag outside 0.67-1.5x)")
            rep.facts["FCFE: reported 3-yr avg / first forecast year"] = (
                f"{fmt(ref)} / {fmt(fcfe[0])}" + (f" (reported before stock compensation and stock-plan cash: "
                                                  f"{fmt(avg)})" if avg2 is not None and avg else ""))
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
    try:    # v1.21: the dividend per share is one figure on every sheet that shows it
        dps_eq = V.line("Eq", "Dividend per share", b.fcols)
        rows = [ln for ln in m["income_statement"]["lines"] if not ln.get("header")
                and re.search(r"dividend", str(ln.get("name")), re.I)
                and (ln.get("format") == "num2" or re.search(r"per (common |ordinary )?share", str(ln.get("name")), re.I))]
        diff = []
        for ln in rows:
            if "{Eq:Dividend per share" in str(ln.get("forecast", "")):
                continue                              # built from the equity schedule's figure (a timing bridge counts)
            vals = V.line("IS", ln["name"], b.fcols)
            gap = [(y, a, e) for y, a, e in zip(b.fcst, vals, dps_eq) if num(a) and num(e)
                   and abs(a - e) > max(0.011, 0.01 * abs(e))]
            if gap:
                y, a, e = gap[0]
                diff.append(f"{ln['name']}: {y} {a:,.2f} against {e:,.2f} on Changes in Equity")
        if rows:
            rep.verdict("Dividend per share is one figure across sheets", "0.1",
                        [d + ". Set the line's forecast to {Eq:Dividend per share}, or build it from that figure "
                             "if paid and declared differ in timing" for d in diff],
                        f"{len(rows)} income statement line(s) agree with Changes in Equity")
    except Exception:                  # noqa: BLE001
        pass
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


def chart_files(path):
    """The chart parts inside a saved workbook."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        return [n for n in z.namelist() if re.match(r"xl/charts/chart\d+\.xml$", n)]


def sheet_facts(b, path, rep):
    """v2.4 (v2.2 and v2.3 runs said "all 21 sheets" and "four analysis sheets"): the number of sheets a reader sees
    as tabs, and the parts that sit below another sheet's, for the run's summary to quote."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    names = [ws.title for ws in wb.worksheets]
    wb.close()
    stacked = getattr(sys.modules.get(type(b).__module__), "STACKED", {}) or {}
    titles = getattr(sys.modules.get(type(b).__module__), "PART_BELOW", {})
    parts = [f"{titles.get(k, k)} (below {b.ws[v].title})" for k, v in stacked.items()
             if k in b.ws and v in b.ws and b.ws[k].title in names]
    rep.facts["Sheets"] = f"{len(names)} tabs" + (f"; parts on a shared sheet: {', '.join(parts)}" if parts else "")


def text_fit_check(path, rep, recalculated=True):
    """v2.4 (look review: 111 to 138 cells of each live v2.2 workbook had text cut off by the cell beside it): no
    label, note or sentence in the delivered workbook is cut off. A warning: no number depends on it."""
    import openpyxl
    import house_style
    wb = openpyxl.load_workbook(path)
    wv = openpyxl.load_workbook(path, data_only=True) if recalculated else None
    cut = []
    for ws in wb.worksheets:
        for cell, need, avail in house_style.clipped_cells(ws, wv[ws.title] if wv is not None else None):
            v = cell.value if not str(cell.value).startswith("=") else wv[ws.title][cell.coordinate].value
            cut.append(f"{ws.title}!{cell.coordinate} ({str(v)[:40]!r})")
    rep.verdict("No text is cut off", "design", cut, f"{len(wb.worksheets)} sheets: every label, note and "
                "sentence shows in full or wraps", level="WARN")


def charts_check(b, path, rep):
    """v1.23: the charts the builder drew are still in the file that is delivered (a recalculation that saves the
    workbook again could lose them). A warning, not a failure: no number depends on a chart, and nothing in the
    model file can bring one back."""
    want, have = getattr(b, "chart_count", 0), len(chart_files(path))
    if have < want:
        rep.warn("Charts are in the workbook", "charts",
                 f"{have} of {want} charts are in the saved workbook: recalculating it dropped the rest. The numbers "
                 f"are not affected; say in the reply that the charts are missing.")
    else:
        rep.passed("Charts are in the workbook", "charts",
                   f"{have} charts after recalculation; scenario values "
                   + ("written as of build" if b.scenarios else "not written (this check made no scenario runs)"))


# sheets that carry the checker's own scenario values ("as of build"), or figures computed from them: they differ
# between the checked build and the delivered one by design. v2.1 adds three of the five risk sheets; Credit and
# Liquidity and Market Risk hold only live formulas and typed sources, so they stay in the comparison. v2.2 adds
# Scenarios; Price Implied, Returns and Earnings Quality are live formulas throughout and stay in the comparison.
# v2.3: Price Implied is written below the Scenarios on one sheet; only the rows above it are skipped, so its live
# formulas stay in the comparison as before. The delivered Scenarios part is longer (it carries the runs), so the
# part below starts lower there: each build's rows are counted from where its own part starts.
AS_OF_BUILD_SHEETS = ("Charts", TITLES["RSum"], TITLES["RReg"], TITLES["Stress"], TITLES["Scen"])
AS_OF_BUILD_KEYS = ("Charts", "RSum", "RReg", "Stress", "Scen")


def as_of_build_rows(b):
    """{sheet title: the last row the comparison skips, or None for the whole sheet}. A sheet that also holds a live
    part below its as-of-build part is skipped only down to the row above that part."""
    out, layout = {}, getattr(b, "risk_layout", {}) or {}
    for key in AS_OF_BUILD_KEYS:
        if key not in b.ws or b.ws[key].title not in b.wb.sheetnames:
            continue
        ws = b.ws[key]
        live = [pg.r0 for k, pg in layout.items() if pg.ws is ws and pg.r0 and k not in AS_OF_BUILD_KEYS]
        out[ws.title] = min(live) if live else None
    return out


def same_numbers(Va, Vb, skip=None, tol=1e-6):
    """Cells whose recalculated values differ between two builds of the same model (the parts that carry the
    scenario values aside)."""
    def rows_of(V):
        return as_of_build_rows(V.b) if getattr(V, "b", None) is not None else dict.fromkeys(AS_OF_BUILD_SHEETS)
    skip_a = rows_of(Va) if skip is None else skip
    skip_b = rows_of(Vb) if skip is None else skip
    out = []
    for ws in Va.wb.worksheets:
        if ws.title in skip_a and skip_a[ws.title] is None:
            continue
        upto = skip_a.get(ws.title) or 0
        shift = (skip_b.get(ws.title) or 0) - upto
        other = Vb.wb[ws.title]
        for row in ws.iter_rows(min_row=upto + 1):
            for cell in row:
                x, y = cell.value, other.cell(cell.row + shift, cell.column).value
                if x == y:
                    continue
                if num(x) and num(y) and abs(x - y) <= tol * max(1.0, abs(x), abs(y)):
                    continue
                where = cell.coordinate if not shift else f"{cell.coordinate} (row {cell.row + shift} delivered)"
                out.append(f"{ws.title}!{where}: {x!r} checked, {y!r} delivered")
    return out


def write_scenarios(m, sc, out, checked, rep):
    """v1.23: build the workbook once more with the scenario runs typed onto the Charts sheet, recalculate it, and
    confirm that every number on every other sheet is the one that was checked."""
    b2 = Builder(m)
    b2.scenarios = sc
    b2.build(out)
    info = recalc(out)
    V2 = Values(b2, out)
    problems = V2.errors() + same_numbers(checked, V2)
    rep.verdict("The delivered workbook is the one that was checked", "charts", problems,
                "rebuilt with the scenario values on the Charts sheet, the Scenarios sheet and the risk sheets: "
                "every other number unchanged, 0 errors")
    risk_values_check(b2, V2, sc, rep)
    analysis_values_check(b2, V2, sc, rep)
    return b2, info


# ---------------------------------------------------------------- the analysis sheets (v2.2)
def scenarios_section_check(m, rep):
    """v2.2: the probabilities the Scenarios sheet weights the three cases with. A format error fails; probabilities
    not given yet are a warning, because the sheet then shows the starting weights and says that they are not a
    judgment. A model with no switched driver has no bear or bull case, so nothing is asked of it."""
    if not risk.switch_labels(m):
        return
    hard, soft = analysis.problems(m)
    w, _given = analysis.weights(m)
    said = ", ".join(f"{k} {w[k]:.0%}" for k in ("bull", "base", "bear"))
    if hard:
        rep.fail("Scenario probabilities", "0.31", "; ".join(hard))
    elif soft:
        rep.warn("Scenario probabilities", "0.31", "; ".join(soft))
    elif w["base"] < max(w["bull"], w["bear"]):
        rep.warn("Scenario probabilities", "0.31",
                 f"{said}: the base case is not the most likely of the three. If the bull or the bear case is the "
                 f"likeliest outcome, it is the base case: move the base assumptions instead of the weights")
    else:
        rep.passed("Scenario probabilities", "0.31",
                   f"{said}; reason: {str(analysis.scenario_section(m).get('reason'))[:200]}")


def analysis_values_check(b, V, sc, rep):
    """v2.2: what the analysis sheets of the workbook say, read back after recalculation. With the scenario runs
    (sc) the Scenarios sheet is compared with them and its weighted value is recomputed here."""
    if "Scen" not in b.ws or not getattr(b, "scen", None):
        return
    D = b.rows["DCF"]
    price, vps = V.get("DCF", D["Current price"], 2), V.get("DCF", D["Value per share"], 2)
    if sc:
        st, bad = b.scen, []
        want = {"bear": sc["all"]["bear"]["value"], "base": sc["base"]["value"], "bull": sc["all"]["bull"]["value"]}
        got = {k: V.get("Scen", st["v"], 2 + j) for j, (k, _, _) in enumerate(analysis.CASES)}
        for k in want:
            if not (num(got[k]) and num(want[k]) and abs(got[k] - want[k]) <= 0.005):
                bad.append(f"{k} value {got[k]!r} on the sheet, {fmt(want[k], 2)} in the checker's run")
        if not (num(vps) and num(got["base"]) and abs(got["base"] - vps) <= 0.005):
            bad.append(f"base value {got['base']!r} is not the DCF value {fmt(vps, 2)}")
        w, given = analysis.weights(b.m)
        mine, sheet = analysis.expected(want, w), V.get("Scen", st["v"], 5)
        if not (num(mine) and num(sheet) and abs(mine - sheet) <= 0.005):
            bad.append(f"probability-weighted value {sheet!r} on the sheet, {fmt(mine, 2)} recomputed")
        rep.verdict("Scenarios sheet reads the checked runs", "0.31", bad,
                    f"bear {fmt(want['bear'], 2)}, base {fmt(want['base'], 2)}, bull {fmt(want['bull'], 2)}; "
                    f"weighted {fmt(mine, 2)}")
        if num(mine):
            rep.facts["Probability-weighted value"] = (
                f"{fmt(mine, 2)} a share" + (f" ({mine / price - 1:+.1%} against the price {fmt(price, 2)})"
                                             if num(price) and price > 0 else "")
                + " at " + ", ".join(f"{k} {w[k]:.0%}" for k in ("bull", "base", "bear"))
                + ("" if given else " (the starting weights: the model gives no probabilities)"))
    q = getattr(b, "eq_scan", None)
    if q and "EQ" in b.ws:
        overall = V.get("EQ", *q["overall"])
        found = {word: [] for word in ("Flag", "Watch")}
        for _name, r in q["rows"].items():
            word = V.get("EQ", r, 6)
            if word in found:
                found[word].append(str(V.get("EQ", r, 1)).split(",")[0].split(" (")[0])
        rep.facts["Earnings quality scan (report only)"] = (
            f"overall {overall}" + "".join(f"; {word.lower()}: {', '.join(v)}" for word, v in found.items() if v))


# ---------------------------------------------------------------- the risk profile (v2.1)
def risk_section_check(m, rep, run_dir, full=True):
    """v2.1: the model's `risk:` section is complete. It is required when the data pull saved the 10-K's risk
    sections for the run (`data/risk_10-K_*.md`): the run then had what it needed to write the register. A model
    without those files (the bundled example, a pack pulled by an older version) builds without a register and
    the risk sheets say so. Before the full check (a --check compile) a missing section is a warning, so the model
    itself can be brought to PASSED first; once written, the section is checked in full either way."""
    import glob
    have_text = bool(glob.glob(os.path.join(run_dir, "data", "risk_10-K_*.md"))
                     or glob.glob(os.path.join(run_dir, "risk_10-K_*.md")))
    if m.get("risk") is None and not have_text:
        rep.passed("Risk register", "0.30", "no `risk:` section in this model and no risk text from a pull: the "
                   "risk sheets rate only what the model and the prices measure")
        return
    hard, soft = risk.problems(m)
    if m.get("risk") is None:
        (rep.fail if full else rep.warn)(
            "Risk register", "0.30", "the pull saved the 10-K's risk factors (data/risk_10-K_*.md) but "
            "decisions.yaml has no `risk:` section" + (": write it (SKILL.md step 5) and compile again" if full else
                                                       " yet: write it before the full check (SKILL.md step 5)"))
        return
    reg = risk.register(m)
    rep.verdict("Risk register", "0.30", hard + soft,
                f"{len(reg)} risks over {len({str(x.get('area')).lower() for x in reg})} areas, each with a source, "
                f"a likelihood and its reason, a driver or a typed impact, a mitigant and a warning sign")
    tagged = None                               # v2.5: the 10-K's tagged maturities, from the pull's facts.json
    try:
        for fp in (os.path.join(run_dir, "facts.json"), os.path.join(run_dir, "data", "facts.json")):
            if os.path.exists(fp):
                with open(fp, encoding="utf-8") as fh:
                    yr = re.search(r"\d{4}", str((m.get("company") or {}).get("history_years", [""])[-1]))
                    tagged = risk.tagged_maturities(json.load(fh), yr.group(0) if yr else None)
                break
    except (OSError, ValueError):
        tagged = None
    lp, ld = risk.ladder_problems(m, tagged)   # v2.4: the typed maturity ladder adds up and says its basis
    if ld:
        rep.verdict("Debt maturity ladder is complete", "0.30", lp, ld, level="WARN")
    cp, cn = risk.citation_problems(m)         # v2.4: a 10-K item is cited from a filing
    if cn:
        rep.verdict("Register risks cite the filing they were read in", "0.30", cp,
                    f"{cn} risks name a 10-K item, each from a 10-K or 10-Q", level="WARN")
    if reg and not hard:
        loose = [x for x in reg if risk.drivers_of(x) in (risk.DRIVER_NONE, "")]
        if len(loose) * 2 > len(reg):
            rep.warn("Register risks are measured by the model", "0.30",
                     f"{len(loose)} of {len(reg)} risks name no driver, so their impact is typed, not measured. "
                     f"Tie a risk to the switch it would move wherever one fits")
        else:
            rep.passed("Register risks are measured by the model", "0.30",
                       f"{len(reg) - len(loose)} of {len(reg)} risks name the driver they hit")


def risk_values_check(b, V, sc, rep):
    """v2.1: what the risk sheets of the delivered workbook say, read back after recalculation."""
    if "Stress" not in b.ws or not getattr(b, "stress", None):
        return
    st, bad = b.stress, []
    base = V.get("Stress", st["base"], 3)
    vps = V.get("DCF", b.rows["DCF"]["Value per share"], 2)
    if not (num(base) and num(vps) and abs(base - vps) <= 0.005):
        bad.append(f"Stress Tests base value {fmt(base, 2)} is not the DCF value {fmt(vps, 2)}")
    rr = getattr(b, "register_rows", None) or {}
    unscored = []
    for i in range(rr.get("n", 0)):
        r = rr["first"] + i
        if not num(V.get("RReg", r, risk.C_SCORE)):
            unscored.append(str(i + 1))
    if unscored:
        bad.append(f"register risk(s) {', '.join(unscored)} have no score (a driver with no bear-case run?)")
    rep.verdict("Risk sheets read the checked model", "0.30", bad,
                f"stress base {fmt(base, 2)} = the DCF value; {rr.get('n', 0)} register risk(s) scored")
    overall = V.get("RSum", 4, 2)
    areas = []
    for r in range(8, 8 + 8):
        a, w = V.get("RSum", r, 1), V.get("RSum", r, 2)
        if a and w:
            areas.append(f"{str(a).split(' (')[0]} {w}")
    rep.facts["Risk profile (report only)"] = f"overall {overall}: " + ", ".join(areas)
    stress = (sc or {}).get("stress") or {}
    parts = []
    if num(base) and base > 0:
        bear = sc["all"]["bear"]["value"]
        parts.append(f"all bear {fmt(bear, 2)} ({bear / base - 1:+.1%})")
        sv = (stress.get("severe") or {}).get("value")
        if num(sv):
            parts.append(f"severe {fmt(sv, 2)} ({sv / base - 1:+.1%})")
        ke = V.get("Stress", st["ke"], 3)
        if num(ke):
            parts.append(f"cost of equity +1 point {fmt(ke, 2)} ({ke / base - 1:+.1%})")
    if parts:
        rep.facts["Stress tests"] = "; ".join(parts)


# ---------------------------------------------------------------- scenarios
def negative_assets(b, V):
    """v2.5 (outside review of the v2.4 runs: Stryker's bull case ran its intangible assets to about -52 by 2031): the
    balance-sheet asset lines that fall below zero in a forecast year, as "line year value". Cash is checked on its
    own; a line the company itself reports below zero in its history is left out."""
    out = []
    for ln in b.m["balance_sheet"]["lines"]:
        if ln.get("kind") != "asset" or ln.get("role") == "cash" or ln["name"] not in b.rows["BS"]:
            continue
        hist = [x for x in (ln.get("history") or []) if isinstance(x, (int, float))]
        if hist and min(hist) < 0:
            continue
        for y, v in zip(b.fcst, V.line("BS", ln["name"], b.fcols)):
            if num(v) and v < -0.5:
                out.append(f"{ln['name']} {y} {v:,.0f}")
                break
    return out


def scenario_run(b, src, tmp, name, setting):
    path = os.path.join(tmp, f"{name}.xlsx")
    wb = openpyxl.load_workbook(src)
    ws = wb["Cover"]
    for short, r in b.switch_label_row.items():
        ws.cell(r, SW_COL).value = setting.get(short, 2)
    for sheet in wb.worksheets:         # v1.23: a scenario copy needs the numbers, not the pictures. LibreOffice
        sheet._charts = []              # takes about twice as long to open a workbook with twenty charts in it;
    wb.save(path)                       # the tables the charts read stay, so their formulas are still checked
    recalc(path)
    V = Values(b, path)
    D, bs = b.rows["DCF"], b.m["balance_sheet"]
    allc = b.hcols + b.fcols
    ta, tle = V.line("BS", bs["total_assets_line"], allc), V.line("BS", bs["total_liabilities_and_equity_line"], allc)
    closing = V.line("CF", "Closing cash", b.fcols)
    return {"value": V.get("DCF", D["Value per share"], 2), "target": V.get("DCF", D["12-month target"], 2),
            "balanced": all(num(a) and num(e) and abs(a - e) < BALANCE_TOL for a, e in zip(ta, tle)),
            "min_cash": (min(closing) if closing and all(num(c) for c in closing) else -1e18),
            "errors": len(V.errors()), "neg_assets": negative_assets(b, V), **stress_facts(b, V),
            "case": analysis.case_figures(b, V.get)}


def stress_facts(b, V):
    """v2.1: what the Stress Tests sheet shows for one recalculated copy: the weakest forecast year's leverage and
    cover (Credit and Liquidity sheet), and the value in the grid cell one point up in cost of equity and half a
    point down in growth (the severe case, when the copy is the all-bear run)."""
    out = {"facts": risk.scenario_facts(b, V.get)}
    (r1, c1), (r2, c2) = risk.severe_cells(b)
    out["severe"] = {"value": V.get("DCF", r1, c1), "target": V.get("DCF", r2, c2)}
    return out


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
    for k in ("brand", "compiled_from", "risk", "scenarios"):    # v2.1: the risk section is report-only, so
        m.pop(k, None)             # writing or editing the register keeps the finished scenario runs; v2.2: so
        # are the probabilities of the Scenarios sheet
    code = hashlib.sha256()             # a changed builder or checker recalculates the scenarios
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("build_workbook.py", "verify_model.py", "house_style.py", "runlog.py", "charts.py", "risk.py",
              "analysis.py"):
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
        return None
    labels = list(b.switch_label_row)
    jobs = {"all bull": {s: 1 for s in labels}, "all bear": {s: 3 for s in labels}}
    for short in labels:
        jobs[f"{short} bull"] = {short: 1}
        jobs[f"{short} bear"] = {short: 3}
    # v2.1: two more runs for the Stress Tests sheet, when the switches split into revenue drivers and the rest
    groups = risk.driver_groups(b)
    if groups["revenue"] and groups["other"]:
        jobs["revenue drivers bear"] = {s_: 3 for s_ in groups["revenue"]}
        jobs["other drivers bear"] = {s_: 3 for s_ in groups["other"]}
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
    neg = [f"{k}: {', '.join(r['neg_assets'][:2])}" for k, r in res.items() if r.get("neg_assets")]
    rep.verdict("No asset below zero in any scenario", "5",
                [x + ". An asset cannot be negative: hold the line at zero or let it run off more slowly in that "
                     "case (a fixed amortization on a falling balance, a share of revenue that turns negative)"
                 for x in neg], f"{len(res)} scenario runs: every asset line stays at or above zero", limit=4)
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
    # v1.23: what the Charts sheet shows "as of build" (the value range and "what moves the value" charts)
    both = lambda r: {"value": r["value"], "target": r["target"]}
    if not all(num(res[k][i]) for k in ("all bull", "all bear") for i in ("value", "target")):
        return None

    def facts(r):                       # v2.1: leverage, cover and cash of the weakest forecast year in a run
        f = dict(r.get("facts") or {})
        if num(r.get("min_cash")) and r["min_cash"] > -1e17:
            f["min_cash"] = r["min_cash"]
        return f
    stress = {"groups": [], "facts": {"base": facts(base), "all bear": facts(res["all bear"])}}
    for key, job, label, what in (
            ("revenue", "revenue drivers bear", "Revenue drivers at bear, the rest at base",
             "Bear for every switch that moves a revenue line"),
            ("other", "other drivers bear", "Margin and cost drivers at bear, revenue at base",
             "Bear for every switch that does not move revenue")):
        if job in res and num(res[job]["value"]):
            stress["groups"].append({"key": key, "label": label, "what": f"{what}: {', '.join(groups[key])}",
                                     "value": res[job]["value"], "target": res[job]["target"],
                                     "facts": facts(res[job])})
    for short in labels:
        stress["facts"][f"{short} bear"] = facts(res[f"{short} bear"])
    sv = res["all bear"].get("severe") or {}
    if num(sv.get("value")):
        stress["severe"] = {"value": sv["value"], "target": sv.get("target") if num(sv.get("target")) else None}
    return {"asof": str(b.m["company"].get("valuation_date", ""))[:10], "base": both(base),
            "all": {"bull": both(res["all bull"]), "bear": both(res["all bear"])},
            "switches": [{"label": short, "bull": res[f"{short} bull"]["value"], "bear": res[f"{short} bear"]["value"],
                          "bear_target": res[f"{short} bear"]["target"]}
                         for short in labels
                         if num(res[f"{short} bull"]["value"]) and num(res[f"{short} bear"]["value"])],
            "stress": stress,
            # v2.2: revenue, operating income, net income and FCFE of each case, for the Scenarios sheet
            "cases": {"bear": res["all bear"].get("case") or {}, "base": base.get("case") or {},
                      "bull": res["all bull"].get("case") or {}}}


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
        import rules as _ru
        m, dups = _ru.load_yaml_unique(raw.decode("utf-8"))
        if dups:                           # v1.21: YAML keeps the last of two equal keys and drops the first
            print(f"DUPLICATE KEY in {a.model}:\n{_ru.duplicate_key_message(dups, os.path.basename(a.model))}")
            return 2
    except yaml.YAMLError as err:          # a short message, not a traceback: fix the model file and run again
        mark = getattr(err, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        print(f"YAML ERROR in {a.model}{where}: {getattr(err, 'problem', err)}")
        return 2
    model_key = scenario_key(m)
    rep = Report(a.model, a.out)
    static_checks(m, rep)
    filing_extract_check(m, rep, os.path.dirname(os.path.abspath(a.model)))
    risk_section_check(m, rep, os.path.dirname(os.path.abspath(a.model)), full=not a.no_scenarios)
    scenarios_section_check(m, rep)
    b = Builder(m)
    b.unverified = not can_recalc()        # v1.23: the builder writes the UNVERIFIED note (no reopening the file)
    m_again = copy.deepcopy(m)             # the model as given, for the build that carries the scenario values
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
    if b.unverified:
        rep.unverified = True
        python_tieouts(m, rep)
        charts_check(b, a.out, rep)
        text_fit_check(a.out, rep, recalculated=False)
        sheet_facts(b, a.out, rep)
    else:
        clean = a.out + ".formulas.tmp.xlsx"
        shutil.copyfile(a.out, clean)          # scenario runs start from the formulas, not cached values
        try:
            info = recalc(a.out)
            rep.facts["Formulas"] = info.get("total_formulas", "")
            checked = Values(b, a.out)
            base = value_checks(b, checked, rep)
            closing = checked.line("CF", "Closing cash", b.fcols)        # v2.1: the base row of the stress table
            base = dict(base, min_cash=(min(closing) if closing and all(num(c) for c in closing) else -1e18),
                        **stress_facts(b, checked), case=analysis.case_figures(b, checked.get))
            final = b
            sc = None
            if not a.no_scenarios:
                sc = scenario_checks(b, clean, base, rep, stem + ".scenarios.json", model_key, deadline)
                if sc:                         # v1.23: the same model, built again with those runs on the Charts sheet
                    final, info = write_scenarios(m_again, sc, a.out, checked, rep)
                    rep.facts["Formulas"] = info.get("total_formulas", "")
            if not sc:                         # v2.2: no scenario runs: the analysis sheets are read as checked
                analysis_values_check(b, checked, None, rep)
            charts_check(final, a.out, rep)
            text_fit_check(a.out, rep)
            sheet_facts(final, a.out, rep)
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
