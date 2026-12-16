#!/usr/bin/env python3
"""The skill's tests in one command, and a separate recalculation suite.

    python3 tests/run_tests.py                  offline cases: no network, no LibreOffice, about a minute
    python3 tests/run_tests.py --old PATH       the same cases on an older copy of the skill as well (PATH is its
                                              `equity-research` folder): what failed there and passes here
    python3 tests/run_tests.py --recalc         the recalculation suite (needs LibreOffice, several minutes): the GD
                                              baseline, parity, the demo builds with every scenario switch, and the
                                              cases that need recalculated values
    python3 tests/run_tests.py -k debt          only the cases whose name contains "debt"
    python3 tests/run_tests.py --list           every case and what it shows

Exit code 0 when every case passes on this version. A case that fails on the old version is expected: it is the
fault the case was written for. `--recalc --old PATH` also prints the values before and after on identical inputs.

A draft that runs is not a verified workbook. The offline cases stop at the draft, the compiled model and the
workbook's formulas; only the recalculation suite recalculates a workbook and reads the checker's verdict
(PASSED, BLOCKED or UNVERIFIED), and its table says which of the two each line is.

Written for the independent review of v1.18 (Dec 13 2026). Every case runs the skill's own scripts on frozen
inputs: the five demo packs, real SEC pages and facts saved under tests/live_cases/pages, and simulated web sources.
"""
import argparse
import contextlib
import copy
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import types

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
PAGES = os.path.join(HERE, "live_cases", "pages")
CASES = []


def case(name, section, what, recalc=False):
    def deco(fn):
        CASES.append({"name": name, "section": section, "what": what, "fn": fn, "recalc": recalc})
        return fn
    return deco


def need(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---------------------------------------------------------------- the worker's tools
class Ctx:
    """One version of the skill under test, and the runs the cases share."""

    def __init__(self, skill, tmp):
        self.skill, self.scripts, self.tmp = skill, os.path.join(skill, "scripts"), tmp
        self._demo, self._decided, self._built = {}, {}, {}
        self.n = 0

    def py(self, script, *args, timeout=1800):
        res = subprocess.run([sys.executable, os.path.join(self.scripts, script), *args], capture_output=True,
                             text=True, timeout=timeout, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        return res.returncode, res.stdout + res.stderr

    def demo(self, t):
        """The demo pack of ticker t, pulled and drafted by this version (a draft, not a verified workbook)."""
        if t not in self._demo:
            d = os.path.join(self.tmp, "demo", t)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            rc, out = self.py("pull_data.py", t, d, "--source", "demo")
            need(rc == 0, f"demo pull of {t} failed (exit {rc}): {out[-400:]}")
            rc, out = self.py("draft_model.py", d, os.path.join(d, "model.draft.yaml"))
            need(rc == 0, f"draft of the {t} demo pack failed (exit {rc}): {out[-600:]}")
            self._demo[t] = d
        return self._demo[t]

    def copy(self, src, name):
        self.n += 1
        dst = os.path.join(self.tmp, f"{name}_{self.n}", os.path.basename(src))
        shutil.copytree(src, dst)
        return dst

    def decided(self, t):
        """The demo draft with the test decisions filled in and compiled: model.yaml, not yet built or checked."""
        if t not in self._decided:
            d = self.copy(self.demo(t), "decided")
            res = subprocess.run([sys.executable, os.path.join(HERE, "fill_test_decisions.py"), d],
                                 capture_output=True, text=True)
            need(res.returncode == 0, f"test decisions for {t}: {res.stderr[-400:]}")
            rc, out = self.py("compile_model.py", d)
            need(rc == 0, f"compile of the {t} test decisions failed (exit {rc}): {out[-800:]}")
            self._decided[t] = d
        return self._decided[t]

    def model(self, t):
        import yaml
        with open(os.path.join(self.decided(t), "model.yaml"), encoding="utf-8") as fh:
            return yaml.safe_load(fh)

    def built(self, t):
        """Recalculation suite: the full checker (every scenario switch) on the compiled demo model."""
        if t not in self._built:
            d = self.copy(self.decided(t), "built")
            t0 = time.monotonic()
            rc, out = self.py("compile_model.py", d, "--full")
            rep = None
            p = os.path.join(d, f"{t} model.checks.json")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as fh:
                    rep = json.load(fh)
            self._built[t] = {"dir": d, "rc": rc, "out": out, "rep": rep, "xlsx": os.path.join(d, f"{t} model.xlsx"),
                              "seconds": round(time.monotonic() - t0, 1)}
        return self._built[t]

    def static(self, model):
        """The checker's checks that need no recalculation, on a model dict."""
        import verify_model as V
        rep = V.Report("model.yaml", "model.xlsx")
        V.static_checks(copy.deepcopy(model), rep)
        return rep


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs if hasattr(obj, k)}
    gone = [k for k in attrs if not hasattr(obj, k)]
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)
        for k in gone:
            delattr(obj, k)


def load_yaml(path):
    import yaml
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def dump_yaml(obj, path):
    import yaml
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(obj, fh, sort_keys=False, width=140, allow_unicode=True)


def fixture(name):
    with open(os.path.join(PAGES, name), encoding="utf-8") as fh:
        return json.load(fh) if name.endswith(".json") else fh.read()


def items(rep, level=None, name=None):
    rows = rep.items if hasattr(rep, "items") and not isinstance(rep, dict) else rep["items"]
    return [i for i in rows if (level is None or i["level"] == level) and (name is None or name in i["check"])]


# ---------------------------------------------------------------- section 1: forecast dates and cash-flow weights
WEEKDAY = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def read_dcf(xlsx):
    """The two DCF blocks of a workbook as built (formulas, not values): the period end of each forecast year and
    the share of that year's FCFE the sheet counts, worked out from the formulas at a given date."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx)
    ws = next(w for w in wb.worksheets if w.title.strip().upper().startswith("DCF"))
    tops = [r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").strip() == "Fiscal year end"]
    need(len(tops) == 2, f"expected two DCF blocks, found {len(tops)}")
    out = {}
    for name, r in zip(("today", "12m"), tops):
        cols = [c for c in range(3, 16) if ws.cell(r, c).value not in (None, "")]
        dates = []
        for c in cols:
            mo = re.match(r"=DATE\((\d+),(\d+),(\d+)\)$", str(ws.cell(r, c).value).replace(" ", ""))
            need(mo, f"period end is not a DATE formula: {ws.cell(r, c).value}")
            y, m_, d_ = map(int, mo.groups())
            dates.append(dt.date(y, m_, 1) + dt.timedelta(days=d_ - 1))       # as a spreadsheet reads DATE()
        tform = [str(ws.cell(r + 1, c).value).replace(" ", "") for c in cols]
        need(all(re.match(r"=MAX\(\([A-Z]+\d+-\$[A-Z]+\$\d+\)/365,0\)$", f) for f in tform),
             f"time period is not MAX((end - date)/365, 0): {tform[0]}")
        wform = [str(ws.cell(r + 3, c).value).replace(" ", "") for c in cols]
        out[name] = {"dates": dates, "weights": wform}
    return out


def counted(block, when):
    """The share of each forecast year's FCFE the block counts at the date `when`."""
    out = []
    for end, f in zip(block["dates"], block["weights"]):
        t = max((end - when).days / 365.0, 0.0)
        if f == "=0":
            out.append(0.0)
        elif re.match(r"=[A-Z]+\d+\*MIN\([A-Z]+\d+,1\)$", f):
            out.append(min(t, 1.0))
        elif re.match(r"=[A-Z]+\d+\*[A-Z]+\d+$", f):
            out.append(t)
        elif re.match(r"=[A-Z]+\d+$", f):
            out.append(1.0)
        else:
            raise AssertionError(f"unknown weight formula {f}")
    return out


def calendar_problems(blocks, last_reported, expected, as_of, labels, weekday=None):
    """What is wrong with a DCF's dates for a company whose own year ends are `expected`."""
    probs = []
    d = blocks["today"]["dates"]
    if d[0] <= last_reported:
        probs.append(f"{labels[0]} is dated {d[0]}, not after the last reported year end {last_reported}")
    for lab, a, b in zip(labels, [last_reported] + d, d):
        if not 350 <= (b - a).days <= 380:
            probs.append(f"{lab} ends {b}, {(b - a).days} days after the year before ({a})")
    if len(set(d)) < len(d):
        probs.append("two forecast years share a period end")
    hz = (d[-1] - as_of).days / 365.0
    if hz < 4.5:
        probs.append(f"the last forecast year ends {d[-1]}, {hz:.2f} years after the valuation date (rule 0.16: 4.5)")
    if weekday is not None:
        off = [f"{lab} {x} is a {WEEKDAY[x.weekday()]}" for lab, x in zip(labels, d) if x.weekday() != weekday]
        if off:
            probs.append(f"the company's years end on a {WEEKDAY[weekday]}: " + ", ".join(off[:3]))
    for name, when in (("value today", as_of), ("12-month target", as_of + dt.timedelta(days=365))):
        for lab, true_end, got in zip(labels, expected, counted(blocks[name == "value today" and "today" or "12m"],
                                                               when)):
            want = min(max((true_end - when).days / 365.0, 0.0), 1.0)
            if abs(got - want) > 0.02:
                probs.append(f"{name} ({when}): {got:.3f} of {lab}'s cash flow is counted, {want:.3f} of that "
                             f"year is still to come (it ends {true_end})")
    return probs


def calendar_workbook(S, name, ends, labels, sec_fye, valued, n=6):
    """The GD example model on another company's fiscal calendar, built by this version. Only the calendar fields
    change: what this version's draft would write for those reported year ends."""
    import yaml
    import build_workbook as B
    import rules
    with open(os.path.join(S.skill, "references", "examples", "GD.model.yaml"), encoding="utf-8") as fh:
        gd = yaml.safe_load(fh)
    ends = sorted(ends)
    c = gd["company"]
    c.update(fiscal_year_end=sec_fye, history_years=list(labels)[-5:], valuation_date=valued,
             forecast_years=[f"{labels[-1] + i}E" for i in range(1, n + 1)])
    if hasattr(rules, "project_period_ends"):              # v1.21: the draft writes the forecast year ends
        pe, basis = rules.project_period_ends(ends, n)
        c.update(last_actual_period_end=ends[-1], forecast_period_ends=pe, forecast_period_ends_basis=basis)
    out = os.path.join(S.tmp, f"calendar_{name}.xlsx")
    B.Builder(gd).build(out)
    return read_dcf(out), c["forecast_years"]


def _calendar_case(S, key):
    cal = fixture("fiscal_calendars.json")[key]
    ends = sorted(cal["labels"])
    labels = [cal["labels"][e] for e in ends]
    as_of = dt.date.fromisoformat(cal["valued"])
    blocks, fy = calendar_workbook(S, key, ends, labels, cal["sec_fiscal_year_end"], cal["valued"])
    probs = calendar_problems(blocks, dt.date.fromisoformat(ends[-1]), [dt.date.fromisoformat(x) for x in cal["expected"]],
                              as_of, fy, cal.get("weekday"))
    need(not probs, "; ".join(probs))
    part = ", ".join(f"{y} {w:.3f}" for y, w in zip(fy, counted(blocks["today"], as_of)) if w < 1)
    return (f"{fy[0]}-{fy[-1]} end {blocks['today']['dates'][0]} to {blocks['today']['dates'][-1]}; part of a year "
            f"counted at {as_of}: {part or 'none'}")


@case("dates_home_depot", "1", "Home Depot's calendar (the year ended Feb 1 2026 is fiscal 2025): forecast years are "
      "dated after the last reported year, one year apart, 4.5 years out, and each counts the part still to come")
def dates_hd(S):
    return _calendar_case(S, "HD")


@case("dates_johnson_johnson", "1", "Johnson & Johnson's 52/53-week calendar: no six-day first period")
def dates_jnj(S):
    return _calendar_case(S, "JNJ")


@case("dates_deere", "1", "Deere valued after its year had ended and before the 10-K: the elapsed year counts "
      "nothing and the next year counts only the part still to come")
def dates_de(S):
    return _calendar_case(S, "DE")


@case("dates_delta", "1", "Delta's calendar year: unchanged (the review found no difference)")
def dates_dal(S):
    return _calendar_case(S, "DAL")


@case("dates_edge_cases", "1", "valuation exactly at a year end, on a leap day, and across a leap year")
def dates_edges(S):
    said = []
    cal = [f"{y}-12-31" for y in range(2020, 2026)]
    # exactly at the first forecast year end: that year counts nothing, the next one in full
    blocks, fy = calendar_workbook(S, "yearend", cal, list(range(2020, 2026)), "12-31", "2026-12-31")
    exp = [dt.date(y, 12, 31) for y in range(2026, 2032)]
    probs = calendar_problems(blocks, dt.date(2025, 12, 31), exp, dt.date(2026, 12, 31), fy)
    w = counted(blocks["today"], dt.date(2026, 12, 31))
    need(not probs and w[0] == 0.0 and w[1] == 1.0, "valued at the year end: " + "; ".join(probs) + f" weights {w[:2]}")
    said.append("at a year end the ended year counts 0 and the next 1")
    # valued on February 29: 365-day convention, target date one year of 365 days later
    cal2 = [f"{y}-12-31" for y in range(2022, 2028)]
    blocks, fy = calendar_workbook(S, "leapday", cal2, list(range(2022, 2028)), "12-31", "2028-02-29")
    exp = [dt.date(y, 12, 31) for y in range(2028, 2034)]
    probs = calendar_problems(blocks, dt.date(2027, 12, 31), exp, dt.date(2028, 2, 29), fy)
    w = counted(blocks["today"], dt.date(2028, 2, 29))
    need(not probs and abs(w[0] - 306 / 365) < 1e-9, "valued on Feb 29: " + "; ".join(probs) + f" first weight {w[0]}")
    said.append(f"valued on Feb 29 2028 the first year counts 306/365 = {w[0]:.3f}")
    return "; ".join(said)


@case("dates_rule", "1", "the rule that projects fiscal year ends: weekday kept, 52 or 53 weeks, a leap-day year "
      "end, never a date on or before the last reported year end; the weight rule at every edge")
def dates_rule(S):
    import rules
    cals = fixture("fiscal_calendars.json")
    said = []
    for key in ("HD", "JNJ", "DE", "DAL", "COST", "ADBE"):
        cal = cals[key]
        ends = sorted(cal["labels"])
        got, basis = rules.project_period_ends(ends, len(cal["expected"]))     # v2.5: seven years where listed
        need(got == cal["expected"], f"{key}: projected {got}, the company's convention gives {cal['expected']}")
        steps = [(dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days for a, b in zip([ends[-1]] + got, got)]
        if cal.get("weekday") is not None:
            need(all(s in (364, 371) for s in steps), f"{key}: steps {steps} are not 52 or 53 weeks")
            need(all(dt.date.fromisoformat(x).weekday() == cal["weekday"] for x in got), f"{key}: weekday not kept")
        else:
            need(all(s in (365, 366) for s in steps), f"{key}: steps {steps}")
        said.append(f"{key} {got[0]}")
    need(sum(1 for a, b in zip(cals["COST"]["expected"], cals["COST"]["expected"][1:])
             if (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days == 371) == 1,
         "Costco: one 53-week year expected in the next five")
    # a company whose year ends on the last day of February
    feb, _ = rules.project_period_ends(["2021-02-28", "2022-02-28", "2023-02-28", "2024-02-29", "2025-02-28",
                                        "2026-02-28"], 3)
    need(feb == ["2027-02-28", "2028-02-29", "2029-02-28"], f"February year end: {feb}")
    # the weight: nothing for a year that has ended, the remaining fraction, all of a year wholly ahead
    for end, as_of, want in (("2026-12-31", "2026-12-31", (0.0, 0.0)), ("2026-11-01", "2026-12-09", (0.0, 0.0)),
                             ("2027-10-31", "2026-12-09", (326 / 365, 326 / 365)),
                             ("2028-12-31", "2027-12-31", (366 / 365, 1.0)), ("2028-12-31", "2028-02-29", (306 / 365,) * 2)):
        got = rules.dcf_weight(end, as_of)
        need(all(abs(a - b) < 1e-12 for a, b in zip(got, want)), f"weight for a year ending {end} at {as_of}: {got}")
    return "next year ends: " + ", ".join(said) + "; February 29 and the five weight edges hold"


def _pack_dates(S, t):
    import yaml
    import build_workbook as B
    cal = fixture("fiscal_calendars.json")[t]
    m = S.model(t)
    c = m["company"]
    out = os.path.join(S.tmp, f"pack_{t}.xlsx")
    B.Builder(copy.deepcopy(m)).build(out)
    blocks = read_dcf(out)
    n = len(c["forecast_years"])
    exp = [dt.date.fromisoformat(x) for x in cal["expected"]][:n]
    probs = calendar_problems(blocks, dt.date.fromisoformat(max(cal["labels"])), exp,
                              dt.date.fromisoformat(str(c["valuation_date"])), c["forecast_years"], cal["weekday"])
    need(not probs, "; ".join(probs))
    need([x.isoformat() for x in blocks["today"]["dates"]] == cal["expected"][:n], "dates differ from the convention")
    return f"{t} draft, compile and build: {c['forecast_years'][0]} ends {blocks['today']['dates'][0]}, " \
           f"{c['forecast_years'][-1]} ends {blocks['today']['dates'][-1]}"


@case("dates_costco_pack", "1", "Costco's frozen pack through draft, compile and build: years end on Costco's own "
      "Sundays, with its 53-week year")
def dates_cost(S):
    return _pack_dates(S, "COST")


@case("dates_adobe_pack", "1", "Adobe's frozen pack, valued six days after its year ended: years end on Adobe's own "
      "Fridays, the ended year counts nothing")
def dates_adbe(S):
    return _pack_dates(S, "ADBE")


# ---------------------------------------------------------------- section 2: debt
DEBT_TRUTH = {   # total debt on each company's newest balance sheet in the saved SEC facts, $ millions
    "796343": ("Adobe", 6363, "current 1,597 + long-term 4,766 at Aug 28 2026"),
    "1373715": ("ServiceNow", 7524, "long-term 5,438 + commercial paper 2,086 (face 2,100 is the same paper)"),
    "200406": ("Johnson & Johnson", 44651, "long-term 35,799 + loans and notes payable 8,852"),
    "27904": ("Delta", 12105, "debt 9,124 + current maturities 2,981, finance leases apart"),
    "354950": ("Home Depot", 52483, "long-term 42,929 + current 3,945 + commercial paper 5,609"),
}


@case("debt_tagged_facts", "2", "total debt from five companies' real SEC facts: current maturities counted once, "
      "commercial paper counted once")
def debt_tagged(S):
    import pull_data as P
    facts = fixture("debt_facts.json")
    bad, said = [], []
    with patched(P, fetch_json=lambda url, ua=None: facts[str(int(re.search(r"CIK(\d+)", url).group(1)))]):
        for cik, (name, want, how) in DEBT_TRUTH.items():
            got = P.capital_structure(name, cik, 100.0, "2026-12-11").get("debt_musd")
            if got is None or abs(got - want) > 1:
                bad.append(f"{name}: {got if got is None else format(got, ',.0f')} (balance sheet {want:,}: {how})")
            said.append(f"{name} {want:,}")
    need(not bad, "; ".join(bad))
    return ", ".join(said)


@case("debt_adobe_ratio", "2", "Adobe's frozen pack: the debt behind the leverage ratio is the balance sheet's two "
      "debt lines, 6,363, not the long-term line alone")
def debt_adobe(S):
    m = load_yaml(os.path.join(S.demo("ADBE"), "model.draft.yaml"))
    ccs = m["cost_of_equity"]["company_capital_structure"]
    mk = fixture_market(S, "ADBE")
    cap = mk["capital_structure"]["market_cap_musd"]
    want = round(6363 / cap, 4)
    need(abs(ccs["debt_to_equity"] - want) <= 0.0002,
         f"debt-to-equity {ccs['debt_to_equity']:.4f}; 6,363 of debt over a market value of {cap:,.0f} is {want:.4f} "
         f"(4,766 alone gives {4766 / cap:.4f})")
    return f"debt-to-equity {ccs['debt_to_equity']:.4f} = 6,363 / {cap:,.0f}"


def fixture_market(S, t):
    with open(os.path.join(S.demo(t), "market.json"), encoding="utf-8") as fh:
        return json.load(fh)["companies"][t]


DE_CONCEPTS = (("short-term borrowings", "us-gaap:DebtCurrent"),
               ("short-term securitization borrowings", "us-gaap:SecuredDebt"),
               ("long-term borrowings", "de:LongTermDebtAndFinanceLeasesNoncurrent"),
               ("total assets", "us-gaap:Assets"), ("total liabilities and", "us-gaap:LiabilitiesAndStockholdersEquity"),
               ("total liabilities", "us-gaap:Liabilities"))


def deere_lines():
    """Deere's balance sheet lines as the draft emits them, from the three saved 10-K pages (FY2023 to FY2025)."""
    import pull_data as P
    import draft_model as D
    files = [("315189_000110465925122321_R4.htm", "2025-11-02"), ("315189_000155837024016169_R4.htm", "2024-10-27"),
             ("315189_000155837023019812_R4.htm", "2023-10-29")]
    st, fy = {}, {}
    for name, pe in files:
        with open(os.path.join(PAGES, name), encoding="utf-8", errors="ignore") as fh:
            page = P.parse_r_page(fh.read())
        seen = {}
        for r in page["rows"]:
            lab = r["label"].lower().replace("’", "'").strip()
            if r.get("axis"):
                r["concept"] = "us-gaap:" + re.sub(r"\W", "", r["label"]) + "Member"
            elif r["header"]:
                r["concept"] = "x:" + re.sub(r"\W", "", r["label"])[:40] + "Abstract"
            else:
                # the saved page keeps each concept's definition and loses the link from the row, so the borrowing
                # rows get the concepts the page defines (us-gaap:DebtCurrent, us-gaap:SecuredDebt and Deere's own)
                c = next((c for k, c in DE_CONCEPTS if lab == k or (k.endswith("and") and lab.startswith(k))),
                         "x:" + re.sub(r"\W", "", re.sub(r"\(.*", "", r["label"]))[:50])
                if r["member"] is None:
                    seen[c] = seen.get(c, 0) + 1
                    c += "" if seen[c] == 1 else str(seen[c])
                r["concept"] = c
        y = int(pe[:4])
        st[f"10-K FY{y}"] = {"period_end": pe, "statements": {"BS": page}}
        fy[pe] = y
        for c in page["columns"]:
            fy.setdefault(str(D.parse_date(c["date"])), y - 1)
    with open(os.path.join(PAGES, files[0][0]), encoding="utf-8", errors="ignore") as fh:
        raw = fh.read()
    for c in ("us-gaap_DebtCurrent", "us-gaap_SecuredDebt", "de_LongTermDebtAndFinanceLeasesNoncurrent"):
        need(f"defref_{c}" in raw, f"the saved page no longer defines {c}")
    years = sorted(set(fy.values()))
    BS = D.merge("BS", st, fy, years, {k: "S1" for k in st})
    D.fold_members(BS, years)
    D.reorder_contra(BS, years)
    D.find_totals(BS, years, force=True)
    D.names(BS, set())
    after_assets = [False]

    def kind_of(ln):
        return "liability" if after_assets[0] else "asset"
    lines = []
    for ln in BS:                                   # emit one line at a time so the side of the sheet is known
        out, _ = D.emit([ln], years, {}, kind_of)
        lines += out
        if ln.get("concept") == "us-gaap:Assets":
            after_assets[0] = True
    return lines, years


@case("debt_deere_page", "2", "Deere's real FY2025 balance sheet page: all three borrowing lines are debt, 63,936, "
      "not the 13,796 of short-term borrowings alone")
def debt_deere(S):
    lines, years = deere_lines()
    debt = [(d["name"], d["history"][-1]) for d in lines if d.get("debt")]
    total = sum(v for _, v in debt)
    need(abs(total - 63936) <= 1, "debt lines " + (", ".join(f"{n} {v:,.0f}" for n, v in debt) or "none")
         + f" = {total:,.0f}; the page shows 13,796 + 6,596 + 43,544 = 63,936 of borrowings")
    return ", ".join(f"{n} {v:,.0f}" for n, v in debt) + f" = {total:,.0f}"


@case("debt_checker_gaps", "2", "the checker stops a borrowing line that is not counted as debt, and a leverage "
      "ratio that does not tie to the balance sheet")
def debt_checker(S):
    m = S.model("ADBE")
    base = S.static(m)
    need(not items(base, "FAIL"), "the unchanged Adobe model already fails: "
         + "; ".join(i["check"] for i in items(base, "FAIL")))
    said = []
    # (1) a borrowing line loses its debt flag: forecast like a payable, no interest (Deere's 50 billion)
    m1 = copy.deepcopy(m)
    ln = next(x for x in m1["balance_sheet"]["lines"] if x.get("debt") and x.get("role") != "credit_line"
              and (x.get("history") or [0])[-1])
    ln.pop("debt")
    f1 = [i for i in items(S.static(m1), "FAIL") if ln["name"] in str(i["detail"])]
    need(f1, f"`{ln['name']}` ({ln['history'][-1]:,.0f}) is borrowed money with no debt flag and the checker passes it")
    said.append(f"unflagged `{ln['name']}`: {f1[0]['check']}")
    # (2) the ratio is built on part of the debt (Adobe's 4,766 of 6,363)
    m2 = copy.deepcopy(m)
    ccs = m2["cost_of_equity"]["company_capital_structure"]
    cap = ccs.get("market_cap_musd") or fixture_market(S, "ADBE")["capital_structure"]["market_cap_musd"]
    ccs.update(debt_to_equity=round(4766 / cap, 4), debt_musd=4766.0)
    f2 = [i for i in items(S.static(m2), "FAIL") if "ratio" in i["check"].lower() or "leverage" in i["check"].lower()]
    need(f2, "a leverage ratio on 4,766 of Adobe's 6,363 of debt passes the checker")
    said.append(f"ratio on part of the debt: {f2[0]['check']}")
    # (3) the same ratio with the basis stated and a source id is accepted (a judgment, said out loud)
    ccs["debt_basis_reason"] = "test: current maturities left out, as the peers' figures are (S1)"
    f3 = [i for i in items(S.static(m2), "FAIL") if "ratio" in i["check"].lower() or "leverage" in i["check"].lower()]
    need(not f3, "a stated basis with a source id is still refused: " + str(f3[:1]))
    return "; ".join(said) + "; a stated basis with a source id is accepted"


@case("debt_finance_arm", "2", "Caterpillar's frozen pack: the draft says the company has a finance arm, names the "
      "arm's borrowing lines and asks for the basis of the leverage ratio; it does not pick a split itself")
def debt_finance_arm(S):
    d = S.demo("CAT")
    m = load_yaml(os.path.join(d, "model.draft.yaml"))
    ccs = m["cost_of_equity"]["company_capital_structure"]
    need(ccs.get("finance_arm") is True, "the draft does not say Caterpillar has a finance arm")
    arm = [x["line"] for x in ccs.get("debt_lines") or [] if x.get("arm")]
    need(arm and all("Financial Products" in x for x in arm), f"finance-arm lines not named: {arm}")
    need("debt_basis_reason" in ccs and not ccs["debt_basis_reason"], "the basis is filled in by the draft")
    md = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(d, "*.draft.md")))
    need("debt (finance arm)" in md and "debt_basis_reason" in md, "no to-do asks for the basis")
    need("finance_arm_funding_reason" in md and "a second time" in md, "the to-do does not say that the arm's "
         "borrowings follow its lending, or that segment profit is already after the arm's interest")
    flagged = sum(1 for x in m["balance_sheet"]["lines"] if x.get("debt") and x.get("role") != "credit_line")
    return f"{len(arm)} Financial Products lines named of {len(ccs['debt_lines'])} borrowing lines; " \
           f"{flagged} debt lines stay consolidated; basis left for the run to state"


@case("debt_finance_arm_lending_start", "2", "a finance arm's lending starts held flat, as its borrowings do "
      "(Caterpillar's frozen pack, Deere's real balance sheet lines); trade receivables and companies with no "
      "finance arm keep their defaults")
def debt_finance_arm_start(S):
    import draft_model as D
    import rules

    def lending(lines):
        fn = getattr(rules, "finance_arm_lending", rules.financing_receivable)
        return [x for x in lines if x.get("kind") == "asset" and x.get("history") and not x.get("role")
                and "sum" not in x and "formula" not in x and fn(x.get("concept"), x.get("label") or x["name"])]

    def held(x):
        return x.get("forecast") == "{prev}"

    # (1) Caterpillar's frozen pack, drafted by this version
    bs = load_yaml(os.path.join(S.demo("CAT"), "model.draft.yaml"))["balance_sheet"]["lines"]
    lend = lending(bs)
    need(lend, "no lending line found on Caterpillar's balance sheet")
    debt = [x for x in bs if x.get("debt") and x.get("role") != "credit_line" and x.get("history")]
    need(debt and all(held(x) for x in debt), "a borrowing line does not start held flat")
    off = [x for x in lend if not held(x)]
    need(not off, "Caterpillar: every borrowing line starts held flat while the lending starts on another basis: "
         + "; ".join(f"{x['name']} = `{x.get('forecast')}`"
                     + (f" at {x['param']['base'][0]} {x['param']['label'].lower()}" if x.get("param") else "")
                     for x in off))
    need(all("borrowings" in str(x.get("reason")) and "draft default" in str(x.get("reason")) for x in lend),
         "the reason on a held lending line does not say it is held with the borrowings, as a draft default")
    trade = [x for x in bs if x.get("kind") == "asset" and x.get("history") and "receivable" in x["name"].lower()
             and x not in lend and "sum" not in x and "formula" not in x]
    need(trade and all("/ 365" in str(x.get("forecast")) for x in trade),
         "Caterpillar's trade receivables lost the days-of-revenue default")
    said = [f"Caterpillar: {', '.join(x['name'] for x in lend)} held like the {len(debt)} borrowing lines; "
            f"{', '.join(x['name'] for x in trade)} stay on days of revenue"]

    # (2) Deere's real balance sheet lines (three saved 10-K pages); revenue is a stand-in, only the methods are read
    def deere(arm):
        lines, years = deere_lines()
        m = {"company": {"history_years": years, "forecast_years": [f"{years[-1] + i}E" for i in range(1, 7)]},
             "income_statement": {"lines": [{"name": "Revenue (stand-in)", "role": "revenue",
                                             "history": [60000.0, 52000.0, 46000.0][-len(years):]}]},
             "balance_sheet": {"lines": lines},
             "cost_of_equity": {"company_capital_structure": {"finance_arm": True} if arm else {}}}
        D.draft_defaults(m)
        return lines
    de = deere(True)
    de_lend = lending(de)
    names = [x["name"] for x in de_lend]
    need(sum("Financing receivables" in n for n in names) == 2 and any("operating leases" in n.lower() for n in names),
         f"Deere's lending lines not found on the real page: {names}")
    off = [x for x in de_lend if not held(x)]
    need(not off, "Deere: the three borrowing lines start held flat while the lending starts on another basis: "
         + "; ".join(f"{x['name']} = `{x.get('forecast')}`" for x in off))
    de_trade = [x for x in de if x.get("kind") == "asset" and x.get("history") and "receivable" in x["name"].lower()
                and x not in de_lend and "sum" not in x and "formula" not in x]
    need(de_trade and all("/ 365" in str(x.get("forecast")) for x in de_trade),
         "Deere's trade and other receivables lost the days-of-revenue default: "
         + str([(x["name"], x.get("forecast")) for x in de_trade]))
    tot = sum(x["history"][-1] or 0 for x in de_lend)
    said.append(f"Deere (real page): {', '.join(names)} = {tot:,.0f} held; "
                f"{', '.join(x['name'] for x in de_trade)} stay on days of revenue")
    # (3) the same Deere lines with no finance arm flagged: nothing is held for this reason
    plain = [x for x in lending(deere(False)) if "borrowings that fund" in str(x.get("reason"))]
    need(not plain, "lending is held with the borrowings although no finance arm is flagged")
    # (4) a company with no finance arm: the draft is as before
    for t in ("KO", "ADBE"):
        m = load_yaml(os.path.join(S.demo(t), "model.draft.yaml"))
        need(not (m["cost_of_equity"]["company_capital_structure"] or {}).get("finance_arm"), f"{t} flagged")
        hit = [x["name"] for x in m["balance_sheet"]["lines"] if "borrowings that fund" in str(x.get("reason"))]
        need(not hit, f"{t} has no finance arm and {hit} is held as lending")
    said.append("no line is held this way without a finance arm (Deere unflagged, KO, ADBE)")
    return "; ".join(said)


@case("debt_finance_arm_funding", "2", "Deere's published figures: 8.0 billion of new borrowing beside flat "
      "lending is shown and asks for a reason; lending and borrowings held together pass; lending that grows beside "
      "flat borrowings is shown the other way; an industrial company gets no such check")
def debt_finance_arm_funding(S):
    import verify_model as V
    need(hasattr(V, "finance_arm_funding_check"), "this version's checker has no check on a finance arm's lending "
         "against its borrowings")
    name = "Finance arm: borrowings move with the lending they fund"
    # the published Deere workbook (examples/DE model.xlsx): the 2025 year end and the 2031E column
    lend0 = {"Financing receivables - net": 44575.0, "Financing receivables securitized - net": 6831.0,
             "Equipment on operating leases - net": 7600.0}
    debt0 = {"Short-term borrowings": 13796.0, "Short-term securitization borrowings": 6596.0,
             "Long-term borrowings": 43544.0}

    def run(lend1, debt1, arm=True, reason=None, assets=105996.0):
        vals = {k: (lend0[k], lend1[k]) for k in lend0}
        vals.update({k: (debt0[k], debt1[k]) for k in debt0})
        vals["Total Assets"] = (assets, assets)
        lines = [{"name": k, "kind": "asset", "history": [v]} for k, v in lend0.items()] \
            + [{"name": k, "kind": "liability", "debt": True, "history": [v]} for k, v in debt0.items()]
        m = {"company": {"history_years": ["2025"]},
             "balance_sheet": {"lines": lines, "total_assets_line": "Total Assets"},
             "cost_of_equity": {"company_capital_structure": {"finance_arm": True} if arm else {}},
             "dcf": {"finance_arm_funding_reason": reason} if reason else {}}
        b = types.SimpleNamespace(rows={"BS": {k: i for i, k in enumerate(vals)}}, hcols=[6], fcols=[7, 12],
                                  fcst=["2026E", "2031E"])
        stub = types.SimpleNamespace(line=lambda key, n, cols: [vals[n][0 if c == 6 else 1] for c in cols])
        rep = V.Report("model.yaml", "model.xlsx")
        V.finance_arm_funding_check(rep, b, stub, m)
        return items(rep, None, name)

    published = {"Short-term borrowings": 17115.0, "Short-term securitization borrowings": 8145.0,
                 "Long-term borrowings": 46705.0}
    got = run(lend0, published)
    need(got and got[0]["level"] == "WARN" and "8,029" in got[0]["detail"] and "59,006" in got[0]["detail"]
         and "reaches owners' cash flow" in got[0]["detail"] and "finance_arm_funding_reason" in got[0]["detail"],
         f"published Deere figures: {got and (got[0]['level'], got[0]['detail'][:300])}")
    held = run(lend0, dict(debt0, **{"Short-term borrowings": 17115.0}))
    need(held and held[0]["level"] == "PASS", f"the two finance lines held with the lending: "
         f"{held and (held[0]['level'], held[0]['detail'][:200])}")
    grown = run({k: v * 1.2 for k, v in lend0.items()}, debt0)
    need(grown and grown[0]["level"] == "WARN" and "owners' cash flow pays the difference" in grown[0]["detail"]
         and "11,801" in grown[0]["detail"], f"lending +20% beside flat borrowings: "
         f"{grown and (grown[0]['level'], grown[0]['detail'][:300])}")
    said = run(lend0, published, reason="Securitization borrowings refinance maturing equipment debt, per S3")
    need(said and said[0]["level"] == "WARN" and "your call, because: Securitization" in said[0]["detail"],
         f"with a reason: {said and said[0]['detail'][:200]}")
    blank = run(lend0, published, reason="TBD")
    need(blank and "finance_arm_funding_reason" in blank[0]["detail"], "a placeholder counts as a reason")
    small = run(lend0, published, arm=False, assets=1_000_000.0)
    need(not small, f"lending at 6% of assets and no finance arm flagged, yet: {small and small[0]['detail'][:160]}")
    by_size = run(lend0, published, arm=False)
    need(by_size and by_size[0]["level"] == "WARN", "lending at 56% of assets is not treated as a finance arm "
         "when the flag is missing (a model written before v1.21)")
    return ("published Deere figures: lending 59,006 held, borrowings +8,029, shown as borrowing with no lending "
            "behind it; held together: passes; lending +11,801 beside flat borrowings: shown the other way; a "
            "reason is quoted, a placeholder is not one; no check at 6% of assets")


# ---------------------------------------------------------------- section 3: historical cash flow
def _ko_variant(S, name, edit):
    """Coca-Cola's pack with its cash flow statement edited, drafted by this version."""
    d = S.copy(os.path.join(S.skill, "data", "demo", "KO"), name)
    for fn in ("statements.json", "facts.json"):
        with open(os.path.join(d, fn), encoding="utf-8") as fh:
            obj = json.load(fh)
        obj = edit(fn, obj) or obj
        with open(os.path.join(d, fn), "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
    run = os.path.join(os.path.dirname(d), "run")
    rc, out = S.py("pull_data.py", "KO", run, "--source", "demo")
    need(rc == 0, out[-300:])
    for fn in ("statements.json", "facts.json"):
        shutil.copyfile(os.path.join(d, fn), os.path.join(run, fn))
    rc, out = S.py("draft_model.py", run, os.path.join(run, "model.draft.yaml"))
    need(rc == 0, f"draft failed: {out[-500:]}")
    m = load_yaml(os.path.join(run, "model.draft.yaml"))
    md = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(run, "*.draft.md")))
    return m, md


def _cf_rows(obj):
    for f in obj.values():
        for r in ((f.get("statements") or {}).get("CF") or {}).get("rows") or []:
            yield r


def reported_fcfe(m):
    """Reported FCFE per history year, worked out from the model's own FCFE formula and lines."""
    lines = {ln["name"]: ln for ln in m["cash_flow_history"]["lines"]}
    f = next(ln for ln in m["cash_flow_history"]["lines"] if ln.get("role") == "fcfe")
    n = len(m["company"]["history_years"])
    out = []
    for i in range(n):
        expr = f["formula"]
        for name in sorted(lines, key=len, reverse=True):
            if "{" + name + "}" in expr:
                v = (lines[name].get("history") or lines[name].get("reported") or [None] * n)[i]
                expr = expr.replace("{" + name + "}", repr(float(v)) if v is not None else "0.0")
        out.append(round(eval(expr, {"__builtins__": {}}), 3))          # noqa: S307 - arithmetic on our own model
    return f["formula"], out


@case("cashflow_dividend_tags", "3", "reported FCFE is before dividends and buybacks whatever tag the company uses: "
      "Johnson & Johnson's us-gaap:PaymentsOfOrdinaryDividends, a tag of the company's own, PaymentsForRepurchaseOfEquity")
def cf_tags(S):
    base, _ = _ko_variant(S, "cf_base", lambda fn, o: None)
    f0, want = reported_fcfe(base)
    need("{Dividends}" in f0 and "{Purchases of stock for treasury}" in f0, f"baseline FCFE formula: {f0}")
    said = []
    for label, div_c, buy_c in (("Johnson & Johnson's tag", "us-gaap:PaymentsOfOrdinaryDividends", None),
                                ("a tag of the company's own", "ko:DividendsPaidToShareowners", None),
                                ("PaymentsForRepurchaseOfEquity", None, "us-gaap:PaymentsForRepurchaseOfEquity")):
        def edit(fn, o, div_c=div_c, buy_c=buy_c):
            if fn == "statements.json":
                for r in _cf_rows(o):
                    if div_c and r.get("concept") == "us-gaap:PaymentsOfDividends":
                        r["concept"] = div_c
                    if buy_c and r.get("concept") == "us-gaap:PaymentsForRepurchaseOfCommonStock":
                        r["concept"] = buy_c
            else:
                for old, new in (("us-gaap:PaymentsOfDividends", div_c),
                                 ("us-gaap:PaymentsForRepurchaseOfCommonStock", buy_c)):
                    if new and old in o:
                        o[new] = o.pop(old)
        m, _ = _ko_variant(S, "cf_tag", edit)
        f, got = reported_fcfe(m)
        need(got == want, f"{label}: reported FCFE {got[-3:]} with formula `{f}`; before dividends and buybacks it is "
                          f"{want[-3:]}")
        said.append(label)
    return f"reported FCFE {want[-1]:,.0f} in the last year under " + ", ".join(said)


@case("cashflow_signs_and_owners", "3", "payments printed as positive figures give the same FCFE; dividends to "
      "noncontrolling holders stay inside FCFE; no per-share figure comes from a share of sales")
def cf_signs(S):
    base, _ = _ko_variant(S, "cf_base2", lambda fn, o: None)
    _, want = reported_fcfe(base)

    def positive(fn, o):
        if fn == "statements.json":
            for r in _cf_rows(o):
                if r.get("concept") in ("us-gaap:PaymentsOfDividends", "us-gaap:PaymentsForRepurchaseOfCommonStock"):
                    r["values"] = [None if v is None else abs(v) for v in r["values"]]
    m, _ = _ko_variant(S, "cf_sign", positive)
    f, got = reported_fcfe(m)
    need(got == want, f"payments printed as positives: reported FCFE {got[-3:]} with `{f}`, should be {want[-3:]}")

    def nci(fn, o):
        if fn == "statements.json":
            for f_ in o.values():
                rows = ((f_.get("statements") or {}).get("CF") or {}).get("rows") or []
                i = next((i for i, r in enumerate(rows) if r.get("concept") == "us-gaap:PaymentsOfDividends"), None)
                if i is not None:
                    rows.insert(i + 1, {"label": "Dividends paid to noncontrolling interests",
                                        "concept": "us-gaap:PaymentsOfDividendsMinorityInterest",
                                        "values": [-50.0] * len(rows[i]["values"]), "header": False, "member": None})
    m, md = _ko_variant(S, "cf_nci", nci)
    f, got = reported_fcfe(m)
    need("noncontrolling" not in f.lower(), f"dividends to noncontrolling holders are taken out of FCFE: `{f}`")
    need(got == want, f"with a noncontrolling dividend line the reported FCFE moved: {got[-3:]} vs {want[-3:]}")
    bad = [ln["name"] for sec in ("income_statement", "schedules", "revenue") for ln in base[sec]["lines"]
           if re.search(r"per share", str(ln.get("name")), re.I) and re.search(r"\{Rev:|\{IS:Revenue|Total revenue",
                                                                              str(ln.get("forecast", "")))]
    need(not bad, f"per-share lines forecast from sales: {bad}")
    return f"reported FCFE {want[-1]:,.0f} either way; the noncontrolling dividend stays inside it"


@case("cashflow_no_payout", "3", "a company with no dividend line: confirmed as a non-payer only when the tagged "
      "facts show none; when the facts show dividends, the missing line is a to-do, not a zero")
def cf_none(S):
    def drop(keep_facts):
        def edit(fn, o):
            if fn == "statements.json":
                for f_ in o.values():
                    cf = (f_.get("statements") or {}).get("CF")
                    if cf:
                        cf["rows"] = [r for r in cf["rows"] if r.get("concept") != "us-gaap:PaymentsOfDividends"]
            elif not keep_facts:
                o.pop("us-gaap:PaymentsOfDividends", None)
        return edit
    _, md = _ko_variant(S, "cf_zero", drop(False))
    need(re.search(r"no dividend line[^\n]*confirmed", md), "a company with no dividends in statement or facts is "
         "not confirmed as a non-payer in the draft notes")
    _, md = _ko_variant(S, "cf_unmatched", drop(True))
    need(re.search(r"tagged facts show [\d,]+ of dividends paid[^\n]*no dividend line", md),
         "the facts show dividends and the statement line is missing, and the draft does not ask for it")
    return "no line and no facts: confirmed non-payer; facts without a line: a to-do with the amount"


@case("cashflow_bridge", "3", "reported FCFE is bridged to the forecast's definition (after stock compensation, "
      "before cash from stock plans), so history and forecast are compared like for like")
def cf_bridge(S):
    m = load_yaml(os.path.join(S.demo("KO"), "model.draft.yaml"))
    lines = {ln["name"]: ln for ln in m["cash_flow_history"]["lines"]}
    comp = next((ln for ln in lines.values() if ln.get("role") == "fcfe_comparable"), None)
    need(comp, "no reported FCFE on the forecast's definition: history is before stock compensation and the "
               "forecast after it")
    need("Less stock compensation" in comp["formula"] and "Less cash from stock plans" in comp["formula"],
         f"bridge formula: {comp['formula']}")
    need(lines["Less stock compensation"]["formula"] == "-{Stock-based compensation expense}"
         and lines["Less cash from stock plans"]["formula"] == "-{Issuances of stock}", "bridge lines changed")
    f = next(ln for ln in lines.values() if ln.get("role") == "fcfe")
    need(f["forecast"].startswith("{CF:FCFE}"), f"forecast side of reported FCFE: {f['forecast']}")
    return "FCFE as reported, less stock compensation, less cash from stock plans = FCFE on the forecast's definition"


# ---------------------------------------------------------------- section 4: checker and compiler gaps
def _compile(S, d):
    rc, out = S.py("compile_model.py", d)
    return rc, out


def _decisions(d):
    return load_yaml(os.path.join(d, "decisions.yaml"))


@case("gap_placeholder_reasons", "4a", "a source of TBD and an empty reason are refused by the compiler's list and "
      "by the checker")
def gap_placeholders(S):
    d = S.copy(S.decided("KO"), "gap_a")
    dec = _decisions(d)
    dec["params"]["Rev:North America"]["source"] = "TBD"
    dec["params"]["Rev:EMEA"]["reason"] = None
    dump_yaml(dec, os.path.join(d, "decisions.yaml"))
    rc, out = _compile(S, d)
    need(rc in (0, 2), f"compile exit {rc}: {out[-300:]}")
    m = load_yaml(os.path.join(d, "model.yaml"))
    fails = " ".join(str(i["detail"]) for i in items(S.static(m), "FAIL"))
    need("North America" in fails and "EMEA" in fails,
         "the checker passes a source of `TBD` and a reason of null on two revenue lines")
    need(re.search(r"STILL TO FILL|open:", out) and "North America" in out and "EMEA" in out,
         "the compiler does not list the two placeholders as still to fill")
    return "both named by the compiler (still to fill) and failed by the checker"


def _shift(d, how):
    """Move 100 of FY2025 revenue from North America to EMEA. Total revenue and every tie-out stay the same."""
    dec = _decisions(d)
    draft = load_yaml(os.path.join(d, "model.draft.yaml"))
    rev = {ln["name"]: ln for ln in draft["revenue"]["lines"]}
    if how == "replace":
        dec["lines"] = list(dec.get("lines") or [])
        for name, delta in (("North America", -100.0), ("EMEA", 100.0)):
            ln = copy.deepcopy(rev[name])
            ln["history"][-1] += delta
            dec["lines"].append({"section": "revenue", "replace": name, "line": ln})
    else:
        dec["corrections"] = [
            {"line": "Rev:North America", "year": 2025, "value": rev["North America"]["history"][-1] - 100.0,
             "reason": "test: 100 of bottler revenue reclassified, 10-K segment note", "source": "S1"},
            {"line": "Rev:EMEA", "year": 2025, "value": rev["EMEA"]["history"][-1] + 100.0,
             "reason": "test: 100 of bottler revenue reclassified, 10-K segment note", "source": "S1"}]
    dump_yaml(dec, os.path.join(d, "decisions.yaml"))
    return rev["North America"]["history"][-1], rev["EMEA"]["history"][-1]


@case("gap_revenue_shift", "4b", "100 of reported revenue moved from one segment to another through two line "
      "replacements stops the compile; every total still ties, so no tie-out could see it")
def gap_shift(S):
    d = S.copy(S.decided("KO"), "gap_b")
    na, emea = _shift(d, "replace")
    rc, out = _compile(S, d)
    need(rc != 0, f"the compile accepts North America {na:,.0f} -> {na - 100:,.0f} and EMEA {emea:,.0f} -> "
                  f"{emea + 100:,.0f} without a word")
    need("North America" in out and "EMEA" in out and "corrections" in out, f"message does not name both: {out[-400:]}")
    return "DECISION ERROR names both figures and the `corrections:` entry to write"


@case("gap_recorded_correction", "4b", "the same change written as corrections, each with a reason and a source, "
      "compiles; the model, the checker and the workbook cell show both; a correction with no reason is refused")
def gap_correction(S):
    import verify_model as V
    d = S.copy(S.decided("KO"), "gap_b2")
    na, emea = _shift(d, "corrections")
    rc, out = _compile(S, d)
    need(rc == 0, f"a recorded correction does not compile (exit {rc}): {out[-400:]}")
    m = load_yaml(os.path.join(d, "model.yaml"))
    rev = {ln["name"]: ln for ln in m["revenue"]["lines"]}
    need(rev["North America"]["history"][-1] == na - 100 and rev["EMEA"]["history"][-1] == emea + 100,
         "the corrected figures are not in the model")
    need(len(m.get("corrections") or []) == 2 and {c.get("was") for c in m["corrections"]} == {na, emea},
         "the model does not record what the filing data read")
    rep = V.Report("model.yaml", "x.xlsx")
    V.filing_extract_check(m, rep, d)
    need(not items(rep, "FAIL") and items(rep, "WARN", "corrected"), "the checker does not list the corrections")
    import build_workbook as B
    import openpyxl
    x = os.path.join(d, "t.xlsx")
    B.Builder(copy.deepcopy(m)).build(x)
    ws = openpyxl.load_workbook(x)["Revenue Model"]
    notes = [c.comment.text for row in ws.iter_rows() for c in row if c.comment and "Corrected" in c.comment.text]
    need(len(notes) == 2, f"{len(notes)} corrected cells carry a note in the workbook, expected 2")
    dec = _decisions(d)
    dec["corrections"][0]["reason"] = "TBD"
    dump_yaml(dec, os.path.join(d, "decisions.yaml"))
    rc, out = _compile(S, d)
    need(rc != 0 and "reason" in out, "a correction whose reason is TBD compiles")
    return "2 corrections recorded with what the filing read, warned by the checker, noted in the workbook cells"


@case("gap_draft_edited_by_hand", "4b", "a filing figure edited in the draft file, or in the read-only extract, "
      "stops the compile")
def gap_tamper(S):
    d = S.copy(S.decided("KO"), "gap_b3")
    p = os.path.join(d, "model.draft.yaml")
    m = load_yaml(p)
    ln = next(x for x in m["revenue"]["lines"] if x["name"] == "North America")
    ln["history"][-1] -= 100.0
    dump_yaml(m, p)
    rc, out = _compile(S, d)
    need(rc != 0 and "North America" in out, "a figure edited by hand in model.draft.yaml compiles without a word")
    d = S.copy(S.decided("KO"), "gap_b4")
    p = os.path.join(d, "filing_extract.json")
    need(os.path.exists(p), "the draft wrote no filing extract")
    os.chmod(p, 0o644)
    with open(p, encoding="utf-8") as fh:
        ex = json.load(fh)
    ex["lines"]["Rev:North America"]["history"][-1] -= 100.0
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(ex, fh)
    rc, out = _compile(S, d)
    need(rc != 0 and "EXTRACT" in out.upper(), "an edited filing extract compiles")
    return "DRAFT CHANGED and FILING EXTRACT CHANGED both stop the compile"


@case("gap_duplicate_keys", "4c", "a second `set:` block in decisions.yaml stops the compile (YAML kept the second "
      "and dropped the first)")
def gap_dup(S):
    d = S.copy(S.decided("KO"), "gap_c")
    p = os.path.join(d, "decisions.yaml")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("\nset:\n  dcf.terminal_growth: 0.03\n")
    rc, out = _compile(S, d)
    need(rc != 0 and re.search(r"DUPLICATE|twice|already given", out),
         "a second `set:` block compiles: the whole first block is dropped (exit %d)" % rc)
    need(re.search(r"line \d+", out), "the message gives no line number")
    # inside one entry too
    d = S.copy(S.decided("KO"), "gap_c2")
    p = os.path.join(d, "decisions.yaml")
    txt = open(p, encoding="utf-8").read()
    txt = txt.replace("  Rev:EMEA:\n", "  Rev:EMEA:\n    reason: first reason\n", 1)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(txt)
    rc, out = _compile(S, d)
    need(rc != 0 and "reason" in out, "two `reason` keys in one entry compile")
    return "second `set:` block and a repeated `reason` both stop the compile with line numbers"


@case("gap_misspelt_field", "4d", "a misspelt field stops the compile and names the field that was meant; a clean "
      "file still compiles")
def gap_typo(S):
    said = []
    for old, new, where in (("dcf.terminal_growth", "dcf.terminal_growht", "set"),
                            ("reason", "reson", "params")):
        d = S.copy(S.decided("KO"), "gap_d")
        dec = _decisions(d)
        if where == "set":
            dec["set"][new] = dec["set"].pop(old)
        else:
            e = dec["params"]["Rev:EMEA"]
            e[new] = e.pop(old)
        dump_yaml(dec, os.path.join(d, "decisions.yaml"))
        rc, out = _compile(S, d)
        need(rc != 0, f"`{new}` compiles (exit 0): the model keeps the draft's value and no one is told")
        need(re.search(r"Did you mean[^\n]*" + re.escape(old.split(".")[-1]), out),
             f"`{new}`: the message does not name `{old}`: {out[-300:]}")
        said.append(f"{new} -> {old}")
    d = S.copy(S.decided("KO"), "gap_d3")
    dec = _decisions(d)
    dec["set"]["dcf.my_note"] = "a key no script reads"
    dump_yaml(dec, os.path.join(d, "decisions.yaml"))
    rc, out = _compile(S, d)
    need(rc != 0 and "my_note" in out, "a key no script reads compiles")
    return "; ".join(said) + "; a key no script reads is refused"


@case("gap_field_list_current", "4d", "the list of model fields shipped with the skill matches the scripts")
def gap_fields(S):
    need(os.path.exists(os.path.join(S.scripts, "model_fields.json")), "no field list is shipped")
    res = subprocess.run([sys.executable, os.path.join(HERE, "model_fields.py"), "--check", "--skill", S.skill],
                         capture_output=True, text=True)
    need(res.returncode == 0, (res.stdout + res.stderr)[-400:])
    return res.stdout.strip().splitlines()[-1]


# ---------------------------------------------------------------- simulated pull (cache, FRED, Treasury, Yahoo)
class _Date(dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 12)

    @classmethod
    def fromtimestamp(cls, ts):          # every saved unit counts as fetched "today"
        return cls.today()


class _DateTime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 12, 9, 0, tzinfo=tz)


def _month_ends():
    out, d = [], dt.date(2021, 9, 30)
    while d < dt.date(2026, 12, 1):
        out.append(d)
        nxt = (d.replace(day=1) + dt.timedelta(days=63)).replace(day=1)
        d = nxt - dt.timedelta(days=1)
    return out + [dt.date(2026, 12, 11)]


def _series(seed, start):
    v, out = start, {}
    for i, d in enumerate(_month_ends()):
        v *= 1 + 0.012 + 0.04 * (((i * seed) % 7) - 3) / 3.0
        out[d.isoformat()] = round(v, 2)
    return out


def sim_pull(S, outdir, argv, fred=True, treasury=True, yahoo=True, tenk=True):
    """This version's pull_data.main against a simulated SEC (two filers, CIK 111 and 222), FRED, Treasury feed and
    Yahoo. The day is December 12, 2026 and the Treasury and FRED figures are the real ones of that week."""
    import http.client
    import urllib.error
    import pull_data as P
    ends = [f"{y}-12-31" for y in range(2025, 2019, -1)]
    hits = []

    def accn(cik, i):
        return f"{int(cik):010d}-{26 - i:02d}-000001"

    def submissions(cik):
        rec = {"form": [], "reportDate": [], "filingDate": [], "accessionNumber": [], "primaryDocument": [], "items": []}
        for i, e in enumerate(ends):
            for k, v in (("form", "10-K"), ("reportDate", e), ("filingDate", f"{int(e[:4]) + 1}-02-20"),
                         ("accessionNumber", accn(cik, i)), ("primaryDocument", "k.htm"), ("items", "")):
                rec[k].append(v)
        return {"name": f"Test Company {cik}", "sic": "3559", "sicDescription": "Machinery", "exchanges": ["NYSE"],
                "fiscalYearEnd": "1231", "filings": {"recent": rec, "files": []}}

    def facts(cik):
        debt = {"111": 1000e6, "222": 2000e6}[str(int(cik))]

        def rows(val, flow=False):
            return [dict({"end": e, "val": val, "accn": accn(cik, i), "fy": int(e[:4]), "fp": "FY", "form": "10-K",
                          "filed": f"{int(e[:4]) + 1}-02-20"}, **({"start": f"{e[:4]}-01-01"} if flow else {}))
                    for i, e in enumerate(ends)]
        pre = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
        return {"cik": int(cik), "entityName": f"Test Company {cik}", "facts": {
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": rows(100e6)}}},
            "us-gaap": {"LongTermDebt": {"units": {"USD": rows(debt)}},
                        "Revenues": {"units": {"USD": rows(5000e6, True)}},
                        "IncomeTaxExpenseBenefit": {"units": {"USD": rows(210e6, True)}},
                        pre: {"units": {"USD": rows(1000e6, True)}}}}}

    def fail(url):
        err = urllib.error.URLError("timed out")
        err.failed_url = url
        raise err

    def fetch(url, ua=None, tries=5):
        hits.append(url)
        if "company_tickers.json" in url:
            return json.dumps({"0": {"cik_str": 111, "ticker": "TEST", "title": "Test Company 111"}}).encode()
        mo = re.search(r"submissions/CIK(\d+)\.json", url)
        if mo:
            return json.dumps(submissions(str(int(mo.group(1))))).encode()
        mo = re.search(r"companyfacts/CIK(\d+)\.json", url)
        if mo:
            return json.dumps(facts(mo.group(1))).encode()
        if "fred.stlouisfed.org" in url:
            if not fred:
                fail(url)
            if "DGS10" in url:
                return fixture("fred_dgs10_from_20261120.csv").encode()
            return ("observation_date,SP500\n" + "\n".join(f"{d},{v}" for d, v in _series(3, 4300.0).items())).encode()
        if "home.treasury.gov" in url:
            if not treasury:
                fail(url)
            return fixture("treasury_yield_curve_202612.xml").encode()
        if "finance.yahoo.com" in url:
            if not yahoo:
                fail(url)
            ser = _series(3, 4300.0)
            ts = [int(dt.datetime(*map(int, d.split("-")), 21, 0, tzinfo=dt.timezone.utc).timestamp()) for d in ser]
            return json.dumps({"chart": {"result": [{"meta": {"gmtoffset": -18000}, "timestamp": ts,
                                                     "indicators": {"quote": [{"close": list(ser.values())}]}}]}}).encode()
        if url.endswith("/k.htm") and tenk:               # v2.1: the 10-K's main document, read for its risk sections
            return _tenk_html("items").encode()
        fail(url)

    def filing_reports(cik, accession, want_details):
        def page(kind):
            return {"title": f"TEST {kind} - USD ($) $ in Millions", "scale_to_millions": 1.0,
                    "columns": [{"group": "12 Months Ended", "date": "Dec. 31, 2025"}],
                    "rows": [{"label": "Revenues", "concept": "us-gaap:Revenues", "values": [5000.0], "header": False,
                              "member": None}], "url": f"https://www.sec.gov/Archives/{accession}/{kind}.htm",
                    "short_name": kind}
        return {"statements": {k: page(k) for k in ("IS", "BS", "CF")}, "details": [], "failed": []}

    def preflight(timeout=8):
        return []
    preflight.logo_blocked = False
    shim = types.SimpleNamespace(date=_Date, datetime=_DateTime, timedelta=dt.timedelta, time=dt.time,
                                 timezone=dt.timezone)
    buf = io.StringIO()
    with patched(P, fetch=fetch, filing_reports=filing_reports, preflight=preflight, dt=shim), \
            contextlib.redirect_stdout(buf):
        try:
            rc = P.main(["TEST", outdir] + argv)
        except SystemExit as err:
            rc, _ = (err.code if isinstance(err.code, int) else 1), print(err)
    out = {"rc": rc, "out": buf.getvalue(), "hits": hits}
    for name in ("pull.json", "market.json", "statements.json"):
        p = os.path.join(outdir, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                out[name.split(".")[0]] = json.load(fh)
    return out


def _snapshot(S, name, last):
    closes = _series(5, 60.0)
    closes["2026-12-11"] = last
    p = os.path.join(S.tmp, name)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"source": f"test snapshot {name}", "as_of": "2026-12-11", "companies": {"TEST": {"closes": closes}}},
                  fh)
    return p


@case("gap_cache_rerun", "4e", "a second pull on the same day with another filer and another price snapshot uses "
      "them (the cache kept the first filer, the first price and the ratio built on them)")
def gap_cache(S):
    out = os.path.join(S.tmp, f"pull_cache_{S.n}")
    S.n += 1
    a = sim_pull(S, out, ["--cik", "111", "--prices", _snapshot(S, "snapA.json", 100.0)])
    need(a["rc"] == 0, f"first pull failed: {a['out'][-400:]}")
    ca = a["market"]["companies"]["TEST"]
    need(str(a["pull"]["cik"]) == "111" and ca["last_close"] == 100.0, "first pull is not filer 111 at 100")
    b = sim_pull(S, out, ["--cik", "222", "--prices", _snapshot(S, "snapB.json", 150.0)])
    need(b["rc"] == 0, f"second pull failed: {b['out'][-400:]}")
    cb = b["market"]["companies"]["TEST"]
    got = (str(b["pull"]["cik"]), cb["last_close"], cb["capital_structure"]["debt_musd"],
           cb["capital_structure"]["debt_to_equity"])
    need(got == ("222", 150.0, 2000.0, round(2000 / 15000, 4)),
         f"the second pull (filer 222, price 150, debt 2,000) returned filer {got[0]}, price {got[1]:.0f}, debt "
         f"{got[2]:,.0f}, debt-to-equity {got[3]}")
    c = sim_pull(S, out, ["--cik", "222", "--prices", _snapshot(S, "snapB.json", 150.0)])
    need(c["rc"] == 0 and not [u for u in c["hits"] if "sec.gov" in u],
         "an identical third pull fetched from SEC again: " + str([u for u in c["hits"] if "sec.gov" in u][:2]))
    return "second pull: filer 222, price 150, debt 2,000, ratio 0.1333; an identical third pull fetches nothing"


@case("pull_fred_failure", "4", "FRED fails after SEC answered: the pull finishes, keeps the filings, takes the "
      "10-year yield from the Treasury's own feed, names FRED as the source that failed, and never asks for 10-Ks")
def pull_fred(S):
    out = os.path.join(S.tmp, f"pull_fred_{S.n}")
    S.n += 1
    r = sim_pull(S, out, ["--prices", _snapshot(S, "snapF.json", 100.0)], fred=False)
    txt = r["out"]
    asks = re.search(r"CANNOT REACH SEC|upload[s]? the 10-K|NETWORK ERROR", txt)
    need(r["rc"] == 0 and not asks, f"exit {r['rc']}: " + (f"the pull says `{asks.group(0)}`" if asks else txt[-300:])
         + " although every filing had been fetched; only FRED failed")
    need("statements" in r and len(r["statements"]) == 3, "the filings were not saved")
    rf = r["market"]["risk_free"]
    need(abs(rf["value"] - 0.0488) < 1e-9 and rf["date"] == "2026-12-11" and "Treasury" in str(rf.get("source")),
         f"risk-free {rf}")
    need("FRED" in txt and re.search(r"did not answer|failed", txt), "the output does not name FRED as the failure")
    need(r["market"]["companies"]["TEST"]["beta_60m"], "no beta: the index fallback did not answer")
    need(not [u for u in r["hits"] if "FilingSummary" in u], "filings were requested again")
    return f"exit 0; yield {rf['value']:.2%} on {rf['date']} from {rf['source']}; index from " \
           f"{r['market']['sp500'].get('source')}; 3 filings kept"


@case("pull_yield_sources", "4", "FRED answers: its figure is used; FRED and the Treasury both fail: the pull still "
      "finishes with the filings and reports one missing input")
def pull_sources(S):
    out = os.path.join(S.tmp, f"pull_ok_{S.n}")
    S.n += 1
    r = sim_pull(S, out, ["--prices", _snapshot(S, "snapG.json", 100.0)])
    rf = r["market"]["risk_free"]
    need(r["rc"] == 0 and abs(rf["value"] - 0.0493) < 1e-9 and rf["date"] == "2026-12-10",
         f"FRED up: exit {r['rc']}, {rf}")
    out = os.path.join(S.tmp, f"pull_none_{S.n}")
    S.n += 1
    r = sim_pull(S, out, ["--prices", _snapshot(S, "snapH.json", 100.0)], fred=False, treasury=False, yahoo=False)
    txt = r["out"]
    said = next((ln.strip() for ln in txt.splitlines() if re.search(r"CANNOT REACH|NETWORK ERROR", ln)),
                (txt.strip().splitlines() or [""])[-1].strip())
    need(r["rc"] == 0 and "statements" in r, f"FRED and the Treasury both down: exit {r['rc']}, the pull says "
         f"`{said[:160]}` although every filing had been fetched")
    need("YIELD MISSING" in txt and not re.search(r"CANNOT REACH SEC|NETWORK ERROR", txt), txt[-300:])
    need(any("Treasury" in m for m in r["pull"]["missing"]), "the missing list does not name the yield")
    return "FRED up: 4.93% on 2026-12-10 from FRED; all market sources down: exit 0, filings kept, YIELD MISSING"


# ---------------------------------------------------------------- combined stakes
@case("stakes_combined", "4", "two stakes of 1.8% and 1.5% of the market value are both surfaced for a call, shown "
      "and not added; a repeat of one disclosure and a total beside its parts count once")
def stakes(S):
    import draft_model as D
    import skeleton
    mcap = fixture_market(S, "KO")["capital_structure"]["market_cap_musd"]

    def run(values):
        d = S.copy(S.demo("KO"), "stakes")
        cands = [{"name": f"Investment {i + 1}", "value_musd": round(v * mcap, 1), "filing": "10-Q 2026-10-02",
                  "quote": f"test: Investment {i + 1}", "url": ""} for i, v in enumerate(values)]
        buf = io.StringIO()
        with patched(skeleton, stake_candidates=lambda notes, ta, top=8: cands), contextlib.redirect_stdout(buf):
            rc = D.main([d, os.path.join(d, "model.draft.yaml")])
        need(not rc, f"draft failed: {buf.getvalue()[-300:]}")
        m = load_yaml(os.path.join(d, "model.draft.yaml"))
        return [x for x in m["dcf"].get("non_operating_assets") or []]
    two = run([0.018, 0.015])
    need(len(two) == 2, f"stakes of 1.8% and 1.5% of market value: {len(two)} surfaced for a call (3.3% together)")
    need(all(x.get("include") is None for x in two), "a stake was added by the draft; adding stays the run's call")
    need(len(run([0.018])) == 0, "one stake of 1.8% alone was surfaced")
    need(len(run([0.018, 0.018])) == 0, "the same 1.8% disclosure twice was counted as two stakes")
    parts = run([0.033, 0.018, 0.015])
    need(sorted(round(x["value_musd"] / mcap, 3) for x in parts) == [0.015, 0.018],
         f"a total beside its parts: surfaced {[round(x['value_musd'] / mcap, 3) for x in parts]}")
    big = run([0.073, 0.003])
    need(len(big) == 1, "a 7.3% stake and a 0.3% one: the small one was pulled in")
    return "1.8% + 1.5% both surfaced, not added; one alone, a repeat, a total beside its parts and a stray 0.3% handled"


# ---------------------------------------------------------------- drafts and the UNVERIFIED label
@case("drafts_five_demo_packs", "6", "all five frozen packs draft with this version (drafts, not verified "
      "workbooks); the three with test decisions compile")
def drafts(S):
    said = []
    for t in ("KO", "COST", "ADBE", "CAT", "DAL"):
        m = load_yaml(os.path.join(S.demo(t), "model.draft.yaml"))
        said.append(f"{t} {len(m['company']['forecast_years'])} forecast years")
    for t in ("KO", "COST", "ADBE"):
        S.decided(t)
    return ", ".join(said) + "; KO, COST, ADBE compile"


@case("earlier_real_page_cases", "5", "the real-page cases of earlier builds still pass: McDonald's balance sheet "
      "and revenue layout (the open filing test), P&G and Deere balance sheets, Deere and Exxon segments, Exxon's "
      "filer")
def earlier_cases(S):
    env = dict(os.environ, SKILL_SCRIPTS=os.path.join(S.skill, "scripts"), PYTHONDONTWRITEBYTECODE="1")
    live = os.path.join(HERE, "live_cases")
    work = os.path.join(S.tmp, "mcd_rev")
    os.makedirs(work, exist_ok=True)
    runs = (("mcd_bs.py", ["check"]), ("pg_de_bs.py", ["check"]), ("seg_real.py", []), ("xom_filer.py", []),
            ("mcd_rev.py", [os.path.join(S.skill, "scripts"), work]))
    said = []
    for name, args in runs:
        res = subprocess.run([sys.executable, os.path.join(live, name)] + args, capture_output=True, text=True,
                             env=env, timeout=300)
        out = (res.stdout + res.stderr).strip()
        need(res.returncode == 0 and out.splitlines() and out.splitlines()[-1].strip().endswith("OK"),
             f"{name}: exit {res.returncode}: {out[-400:]}")
        said.append(name[:-3])
    return ", ".join(said) + ": OK"


@case("evidence_bundle", "5", "a run writes an evidence bundle: the data as pulled, the draft, the decisions, the "
      "compiled model and the build version, each file with its SHA-256; a contact email given on the command line "
      "is not in it")
def evidence_bundle(S):
    import hashlib
    import zipfile
    d = S.copy(S.decided("KO"), "evidence")
    with open(os.path.join(d, "run_log.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"script": "pull_data.py", "args": ["KO", d, "--user-agent", "Jane Doe jane@example.com"],
                             "start": "2026-12-13T08:00:00", "seconds": 1.0, "exit": 0}) + "\n")
    rc, out = S.py("runlog.py", d, "--evidence")
    zips = glob.glob(os.path.join(d, "*.evidence.zip"))
    need(rc == 0 and len(zips) == 1, f"no bundle (exit {rc}): {out[-300:]}")
    z = zipfile.ZipFile(zips[0])
    man = json.loads(z.read("MANIFEST.json"))
    want = ("decisions.yaml", "model.yaml", "model.draft.yaml", "filing_extract.json", "statements.json",
            "facts.json", "market.json", "run_log.jsonl")
    need(all(f in man["files"] for f in want), f"missing from the bundle: {[f for f in want if f not in man['files']]}")
    bad = [f for f, v in man["files"].items() if hashlib.sha256(z.read(f)).hexdigest() != v["sha256"]]
    need(not bad, f"digests do not match: {bad}")
    need(man.get("skill_version") and man.get("valuation_date"), f"no build version or valuation date: {man}")
    everything = b"".join(z.read(n) for n in z.namelist())
    need(b"jane@example.com" not in everything and b"Jane Doe" not in everything,
         "the contact given as --user-agent is in the bundle")
    empty = os.path.join(S.tmp, "evidence_empty")
    os.makedirs(empty, exist_ok=True)
    rc2, out2 = S.py("runlog.py", empty, "--evidence")
    need(rc2 == 1 and "compile the model first" in out2, f"an empty folder: exit {rc2}: {out2[-200:]}")
    return (f"{len(man['files'])} files with digests, build {man['skill_version']}, valued "
            f"{man['valuation_date']}; contact removed from the run log copy; nothing written for an empty folder")


@case("unverified_without_libreoffice", "6", "with no LibreOffice the checker says UNVERIFIED, marks the workbook "
      "and exits 4; it never reports PASSED")
def unverified(S):
    import verify_model as V
    d = S.copy(S.decided("KO"), "unverified")
    buf = io.StringIO()
    with patched(V, can_recalc=lambda: False), contextlib.redirect_stdout(buf):
        rc = V.main([os.path.join(d, "model.yaml"), os.path.join(d, "KO model.xlsx"), "--no-scenarios"])
    with open(os.path.join(d, "KO model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    import openpyxl
    cover = openpyxl.load_workbook(os.path.join(d, "KO model.xlsx"))["Cover"]
    need(rc == 4 and rep["status"].startswith("UNVERIFIED"), f"exit {rc}, status {rep['status']}")
    need("UNVERIFIED" in str(cover.cell(10, 4).value), "the workbook's cover does not say UNVERIFIED")
    return f"exit 4; {rep['status'][:60]}"


# ================================================================ v1.23: two draft faults from the live runs
@case("draft_shares_tagged_in_millions", "7", "McDonald's real XBRL facts (weighted average shares tagged in "
      "millions beside a cover count in single shares) draft a year-end count of 710.4 million, not 0.001; a demo "
      "pack re-tagged the same way drafts the share inputs it drafted before")
def draft_share_scale(S):
    env = dict(os.environ, SKILL_SCRIPTS=os.path.join(S.skill, "scripts"), PYTHONDONTWRITEBYTECODE="1")
    res = subprocess.run([sys.executable, os.path.join(HERE, "live_cases", "mcd_shares.py")], capture_output=True,
                         text=True, env=env, timeout=120)
    out = (res.stdout + res.stderr).strip()
    need(res.returncode == 0 and out.endswith("OK"), f"McDonald's real facts: {out[-300:]}")
    plain = S.demo("KO")
    d = S.copy(plain, "retagged")
    with open(os.path.join(d, "facts.json"), encoding="utf-8") as fh:
        facts = json.load(fh)
    for c in ("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
              "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"):
        for r in facts[c].values():
            r["val"] = r["val"] / 1e6                    # 4,313,000,000 becomes 4313.0, as McDonald's tags it
    with open(os.path.join(d, "facts.json"), "w", encoding="utf-8") as fh:
        json.dump(facts, fh)
    rc, o = S.py("draft_model.py", d, os.path.join(d, "model.draft.yaml"))
    need(rc == 0, f"draft of the re-tagged pack failed: {o[-400:]}")
    a, b = (load_yaml(os.path.join(x, "model.draft.yaml"))["equity"] for x in (plain, d))
    diff = [f"{k}: {a.get(k)!r} became {b.get(k)!r}" for k in ("last_share_count", "current_share_count",
                                                                "last_buyback_price", "shares_issued")
            if a.get(k) != b.get(k)]
    need(not diff, "Coca-Cola with its weighted averages tagged in millions: " + "; ".join(diff)[:500])
    return (out.splitlines()[-1][:-4] + f"; Coca-Cola's pack re-tagged in millions still drafts "
            f"{b['last_share_count']:,.1f}M shares")


@case("draft_line_moved_into_members", "7", "Deere's balance sheet from the three 10-K pages a live pull reads "
      "(2025, 2023, 2021), each row with its true tag: both financing receivables lines are complete for every "
      "year and the totals foot")
def draft_deere_members(S):
    env = dict(os.environ, SKILL_SCRIPTS=os.path.join(S.skill, "scripts"), PYTHONDONTWRITEBYTECODE="1")
    res = subprocess.run([sys.executable, os.path.join(HERE, "live_cases", "de_bs3.py"), "check"],
                         capture_output=True, text=True, env=env, timeout=120)
    out = (res.stdout + res.stderr).strip()
    need(res.returncode == 0 and out.endswith("OK"), out[-400:])
    return out.splitlines()[-1]


# ================================================================ v1.23: charts
def chart_files(xlsx):
    import zipfile
    with zipfile.ZipFile(xlsx) as z:
        return sorted(n for n in z.namelist() if re.match(r"xl/charts/chart\d+\.xml$", n))


def chart_refs(xlsx):
    """Every cell range a chart in the saved workbook reads: [(chart file, sheet, first row, first col, last row,
    last col)], straight from the chart parts (not through openpyxl's chart reader)."""
    import zipfile
    from openpyxl.utils import range_boundaries
    out = []
    with zipfile.ZipFile(xlsx) as z:
        for n in chart_files(xlsx):
            for f in re.findall(r"<(?:c:)?f>([^<]+)</(?:c:)?f>", z.read(n).decode("utf-8")):
                sheet, _, rng = f.replace("&apos;", "'").rpartition("!")
                c1, r1, c2, r2 = range_boundaries(rng.replace("$", ""))
                out.append((n, sheet.strip("'"), r1, c1, r2, c2))
    return out


BLANK_BY_DESIGN = ("Bull case", "Bear case", "Reported", "Forecast")   # rows drawn over part of the years only


def chart_problems(xlsx, values=False):
    """Chart ranges that point at an empty cell (or, with values, at an error). Four rows are empty on purpose in
    the years they do not cover (a bull or bear case has no history; reported FCFE has no forecast): a line or
    column chart leaves a gap there, which is what is wanted."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, data_only=values)
    bad = []
    for n, sheet, r1, c1, r2, c2 in chart_refs(xlsx):
        if sheet not in wb.sheetnames:
            bad.append(f"{n}: no sheet {sheet!r}")
            continue
        ws = wb[sheet]
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                v = ws.cell(r, c).value
                if v is None and sheet == "Charts" and ws.cell(r, 23).value in BLANK_BY_DESIGN:
                    continue
                if v is None or (values and isinstance(v, str) and (v.startswith("#") or v.startswith("Err:"))):
                    bad.append(f"{n}: {sheet}!{ws.cell(r, c).coordinate} is {v!r}")
    if "Charts" in wb.sheetnames:
        # the printed pages: every row one fixed height and no wrapped cell (a row that grows to fit its text moves
        # the charts under it off the page breaks), each break on the row before a row of charts
        import charts as C
        ws = wb["Charts"]
        last = max(ws.max_row, 5)
        loose = [r for r in range(2, last + 1) if ws.row_dimensions[r].height != C.ROW_PT]
        if loose:
            bad.append(f"Charts: rows without the fixed height, from row {loose[0]} ({len(loose)} rows)")
        wrapped = [c.coordinate for row in ws.iter_rows(min_row=2) for c in row if c.alignment.wrap_text]
        if wrapped:
            bad.append(f"Charts: wrapped cells {wrapped[:3]}")
        tops = sorted({ch.anchor._from.row + 1 for ch in ws._charts})
        for brk in ws.row_breaks.brk:
            if brk.id + 2 not in tops:
                bad.append(f"Charts: page break after row {brk.id}, but no row of charts starts at row {brk.id + 2}")
        # v2.4: two rows of charts a page, three on the last when it would otherwise hold one chart alone
        want = len(C.page_breaks(len(ws._charts))[0]) if hasattr(C, "page_breaks") else (len(tops) - 1) // 2
        if len(tops) > 2 and len(ws.row_breaks.brk) != want:
            bad.append(f"Charts: {len(tops)} rows of charts and {len(ws.row_breaks.brk)} page breaks")
    return bad


def _gd_model(S):
    m = load_yaml(os.path.join(S.skill, "references", "examples", "GD.model.yaml"))
    m["company"]["valuation_date"] = "2026-12-05"
    return m


def _gd_plain(S):
    """The GD example without its risk section (v2.1 added one to the example)."""
    m = _gd_model(S)
    m.pop("risk", None)
    return m


def _switched(m):
    return [ln for k in ("revenue", "income_statement", "balance_sheet", "schedules") for ln in m[k]["lines"]
            if (ln.get("param") or {}).get("switch")]


@case("charts_every_layout", "8", "the Charts sheet, the Cover chart and the grid shading are built for every "
      "shape of model: many switches, one, none, more than seven revenue lines, a total written as a sum formula, "
      "no forward beta, no reported cash flow sheet, four years of history, non-operating assets; every range a "
      "chart reads holds a cell; the printed pages break between the rows of charts; "
      "the stop-1 workbook has no Charts sheet")
def charts_layouts(S):
    import openpyxl
    import build_workbook as B
    out_dir = os.path.join(S.tmp, "charts_layouts")
    os.makedirs(out_dir, exist_ok=True)

    def unswitch(ln):
        for k in ("switch", "bull", "bear", "switch_basis"):
            ln["param"].pop(k, None)

    def none(m):
        for ln in _switched(m):
            unswitch(ln)

    def one(m):
        keep = _switched(m)[0]["param"]["switch"]
        for ln in _switched(m):
            if ln["param"]["switch"] != keep:
                unswitch(ln)

    def many_lines(m):
        lines = {ln["name"]: ln for ln in m["revenue"]["lines"]}
        total = next(ln for ln in m["revenue"]["lines"] if ln.get("role") == "total_revenue")
        total["sum"] = [leaf for seg in total["sum"] for leaf in lines[seg]["sum"]]

    def no_forward(m):
        m["cost_of_equity"]["forward_beta"] = {"available": False, "reason": "no consensus estimate could be cited"}

    def no_rcf(m):
        m.pop("cash_flow_history", None)

    def four_years(m):                       # one year less history: every reported row loses its first figure
        n = len(m["company"]["history_years"])

        def trim(o):
            if isinstance(o, dict):
                for k, v in list(o.items()):
                    if isinstance(v, list) and len(v) == n and k in ("history_years", "history", "reported") \
                            and not any(isinstance(x, (dict, list)) for x in v):
                        o[k] = v[1:]
                    else:
                        trim(v)
            elif isinstance(o, list):
                for x in o:
                    trim(x)
        trim(m)
        need(len(m["company"]["history_years"]) == n - 1, "the test model kept all its history years")

    said = []
    models = [(name, edit, _gd_model(S)) for name, edit in (
        ("as shipped", None), ("no switches", none), ("one switch", one), ("ten revenue lines", many_lines),
        ("no forward beta", no_forward), ("no reported cash flow sheet", no_rcf),
        ("four years of history", four_years), ("scenario values given", None))]
    models.append(("Coca-Cola (total as a formula, non-operating assets)", None, S.model("KO")))
    for name, edit, m in models:
        if edit:
            edit(m)
        b = B.Builder(m)
        if name == "scenario values given":
            labels = list(dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)))
            b.scenarios = {"asof": "2026-12-05", "base": {"value": 100.0, "target": 105.0},
                           "all": {"bull": {"value": 120.0, "target": 126.0}, "bear": {"value": 80.0, "target": 84.0}},
                           "switches": [{"label": s_, "bull": 101.0 + i, "bear": 99.0 - i}
                                        for i, s_ in enumerate(labels)]}
        out = os.path.join(out_dir, re.sub(r"\W+", "_", name) + ".xlsx")
        b.build(out)
        want, have = 1 + 7 + len(b.switches), len(chart_files(out))
        need(have == want == b.chart_count, f"{name}: {have} charts in the file, {want} expected "
             f"(the Cover chart, seven fixed charts, one per switched driver: {len(b.switches)})")
        bad = chart_problems(out)
        need(not bad, f"{name}: " + "; ".join(bad[:5]))
        wb = openpyxl.load_workbook(out)
        names = [t for t in wb.sheetnames if t not in RISK_SHEETS + ANALYSIS_SHEETS]  # these follow Charts
        need(names[0] == "Cover" and names[-2:] == ["Charts", "Sources"]
             and wb.sheetnames.index("Charts") == len(names) - 2,
             f"{name}: Charts belongs after the model sheets, with only the analysis sheets, the risk sheets and "
             f"Sources behind it (v1.24, v2.1, v2.2); sheets are {wb.sheetnames}")
        rules = [r for rng in wb["DCF"].conditional_formatting for r in rng.rules]
        need(len(rules) == 10, f"{name}: {len(rules)} shading rules on the DCF sheet, 10 expected (5 a grid)")
        text = " | ".join(str(c.value) for row in wb["Charts"].iter_rows(min_col=23, max_col=23) for c in row
                          if c.value)
        if b.scenarios:
            need("Scenario values as of build (2026-12-05)" in text and "All switches bull" in text
                 and "Today: bear to bull (as of build)" in text, f"{name}: scenario table not written")
        else:
            need("Scenario values: not written yet" in text, f"{name}: no note that scenario values are missing")
        if name == "ten revenue lines":
            need("six largest and the rest" in text and "Other" in text, "ten revenue lines: no six-plus-Other table")
        if name.startswith("Coca-Cola"):
            need("North America" in text and "Non-operating assets added" in text,
                 "Coca-Cola: revenue lines not read from the total's sum formula, or non-operating assets missing")
        said.append(f"{name} {have}")
    model = os.path.join(out_dir, "gd.yaml")
    dump_yaml(_gd_model(S), model)
    stop1 = os.path.join(out_dir, "stop1.xlsx")
    rc, o = S.py("build_workbook.py", model, stop1, "--stop1")
    need(rc == 0 and "Charts" not in openpyxl.load_workbook(stop1).sheetnames, f"stop-1 workbook: exit {rc} {o[-200:]}")
    return "charts per workbook: " + ", ".join(said) + "; the stop-1 workbook has no Charts sheet"


@case("charts_kept_when_unverified", "8", "with no LibreOffice the UNVERIFIED workbook still has its charts and "
      "its Cover note, and the checker no longer reopens and saves the file to write that note")
def charts_unverified(S):
    import openpyxl
    import verify_model as V
    d = S.copy(S.decided("KO"), "charts_unverified")
    out = os.path.join(d, "KO model.xlsx")
    buf = io.StringIO()
    with patched(V, can_recalc=lambda: False), contextlib.redirect_stdout(buf):
        rc = V.main([os.path.join(d, "model.yaml"), out, "--no-scenarios"])
    with open(os.path.join(d, "KO model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    charts = len(chart_files(out))
    need(rc == 4 and charts >= 8, f"exit {rc}; {charts} charts in the UNVERIFIED workbook")
    need(items(rep, "PASS", "Charts are in the workbook"), "no passed `Charts are in the workbook` line")
    wb = openpyxl.load_workbook(out)
    need("UNVERIFIED" in str(wb["Cover"].cell(10, 4).value) and wb.calculation.fullCalcOnLoad,
         "no UNVERIFIED note on the Cover, or Excel is not asked to calculate on opening")
    need(not hasattr(V, "mark_unverified"), "verify_model still has mark_unverified, which reopened the saved file")
    need(not chart_problems(out), "; ".join(chart_problems(out)[:4]))
    return f"exit 4, {rep['status'][:40]}; {charts} charts, Cover note written by the builder"


# ================================================================ section 9: the risk profile (v2.1)
RISK_TITLES = ["Risk Summary", "Risk Register", "Credit and Liquidity", "Market Risk", "Stress Tests"]
SHEET_ORDER_21 = ["Cover", "DCF", "Ke", "Revenue Model", "Income Statement", "Balance Sheet", "Schedules",
                  "Changes in Equity", "Derived Cash Flow", "Reported Cash Flow", "Beta Data", "Charts"] \
    + RISK_TITLES + ["Sources"]
ANALYSIS_TITLES = ["Scenarios", "Price Implied", "Returns", "Earnings Quality"]          # v2.2, after Charts
SHEET_ORDER_22 = SHEET_ORDER_21[:12] + ANALYSIS_TITLES + RISK_TITLES + ["Sources"]
AS_OF_BUILD = ("Charts", "Scenarios", "Risk Summary", "Risk Register", "Stress Tests")
# v2.3 (Sravan, December 14 2026: "there are too many sheets to go through"; he chose fewer sheets plus a guide): the
# 22 parts above sit on 19 sheets. A part written below another keeps its own title row, and part(wb, name) reads only
# its rows, at the sheet's own row numbers.
PART_OF = {"Price Implied": "Scenarios", "Returns": "Returns and Quality", "Earnings Quality": "Returns and Quality",
           "Credit and Liquidity": "Credit and Market", "Market Risk": "Credit and Market"}
LOWER_PART = {"Price Implied": "PRICE IMPLIED:", "Earnings Quality": "EARNINGS QUALITY:", "Market Risk": "MARKET RISK:"}


def sheets_of(parts):
    return list(dict.fromkeys(PART_OF.get(t, t) for t in parts))


RISK_SHEETS = sheets_of(RISK_TITLES)              # Risk Summary, Risk Register, Credit and Market, Stress Tests
ANALYSIS_SHEETS = sheets_of(ANALYSIS_TITLES)      # Scenarios, Returns and Quality
SHEET_ORDER_23 = SHEET_ORDER_21[:12] + ANALYSIS_SHEETS + RISK_SHEETS + ["Sources"]


class Part:
    """Rows first..last of a worksheet: cell() takes the sheet's own row numbers; max_row and iter_rows stay inside
    the part; anything else (print area, page setup) is the sheet's."""

    def __init__(self, ws, first, last, name):
        self.ws, self.first, self.last, self.name = ws, first, last, name

    def __getattr__(self, k):
        return getattr(self.ws, k)

    @property
    def max_row(self):
        return self.last

    def cell(self, r, c):
        return self.ws.cell(r, c)

    def iter_rows(self, min_row=None, max_row=None, **kw):
        return self.ws.iter_rows(min_row=max(self.first, min_row or self.first),
                                 max_row=min(self.last, max_row or self.last), **kw)


def part(wb, name):
    ws = wb[PART_OF.get(name, name)]
    starts = {lab: r for r in range(1, ws.max_row + 1) for lab in LOWER_PART.values()
              if str(ws.cell(r, 1).value or "").startswith(lab)}
    if name in LOWER_PART:
        need(LOWER_PART[name] in starts, f"{ws.title}: no part {name} on the sheet")
        return Part(ws, starts[LOWER_PART[name]], ws.max_row, name)
    return Part(ws, 1, min(starts.values()) - 1 if starts else ws.max_row, name)
REAL_10K = (            # (file under live_cases/pages, company, captions, what Item 7A and Item 3 must bring)
    ("40533_000004053326000006_10k.htm.gz", "General Dynamics", 14, None, "M. COMMITMENTS AND CONTINGENCIES"),
    ("320193_000032019326000026_10k.htm.gz", "Apple", 28, None, None),
    ("34088_000003408826000045_10k.htm.gz", "Exxon Mobil", 23, "MARKET RISKS", "Note 7. Litigation"),
    ("63908_000006390826000035_10k.htm.gz", "McDonald's", 25, "FINANCING AND MARKET RISK", "LEGAL PROCEEDINGS"),
    ("315189_000110465925122321_10k.htm.gz", "Deere", 28, "FINANCIAL INSTRUMENT MARKET RISK INFORMATION", None))


def _test_risk(m, drivers=True):
    """A stand-in `risk:` block for the tests. Its ten risks are test entries, not read from a filing; they name
    this model's own switches so every way of measuring an impact is exercised."""
    labels = list(dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)))
    src = str(m["sources"][0]["id"])
    areas = ("strategic", "operational", "financial", "market", "legal")
    if labels and drivers:
        picks = [labels[0], labels[-1], labels[:2] if len(labels) > 1 else labels[0], "all_bear", "cost_of_equity",
                 "terminal_growth", "none", "none", labels[len(labels) // 2], "cost_of_equity"]
    else:
        picks = ["cost_of_equity", "terminal_growth", "none", "none", "none", "cost_of_equity", "none",
                 "terminal_growth", "none", "none"]
    reg = []
    for i, d in enumerate(picks, start=1):
        like = 1 + (i * 2) % 5
        x = {"area": areas[i % 5], "risk": f"Test risk {i}", "detail": f"Test entry {i}: what could happen.",
             "source": src, "where": f"Item 1A, risk {i}", "likelihood": like,
             "likelihood_reason": f"{like}: test reason", "driver": d, "mitigant": "Test mitigant",
             "warning_sign": "Test warning sign"}
        if d == "none":
            x.update(impact=1 + i % 5, impact_reason=f"{1 + i % 5}: test reason")
        reg.append(x)
    y0 = int(str(m["company"]["forecast_years"][0])[:4])
    # v2.5: the ladder is checked against the balance sheet's debt when no 10-K tags give a total, so the stand-in
    # ladder adds up to this model's own debt: a tenth in each of the next five years, the rest after
    debt = round(sum(abs(ln["history"][-1]) for ln in (m.get("balance_sheet") or {}).get("lines") or []
                     if ln.get("debt") and isinstance(ln.get("history"), list) and ln["history"]
                     and isinstance(ln["history"][-1], (int, float)))) or 4250
    years = {str(y0 + k): round(debt * 0.1) for k in range(5)}
    years["thereafter"] = debt - sum(years.values())
    return {"register": reg,
            "credit_ratings": [{"agency": "S&P", "rating": "A", "outlook": "Stable", "as_of": "2026-10",
                                "source": src}],
            "debt_maturities": {"source": src, "as_of": f"{y0 - 1}-12-31", "basis": "principal", "total": debt,
                                "years": years},
            "undrawn_credit": {"amount": 2000, "source": src, "note": "test entry"},
            "market_exposures": [{"exposure": "Interest rates", "what": "Test entry: a one-point rise costs 10.",
                                  "source": src, "where": "Item 7A"}]}


def _formula_sheets(f):
    """The sheet names a formula refers to."""
    quoted = set(re.findall(r"'([^']+)'!", f))
    bare = set(re.findall(r"(?<![A-Za-z0-9_'])([A-Za-z][A-Za-z0-9_]*)!", re.sub(r"'[^']+'!", "", f)))
    return quoted | bare


def _cells(ws):
    return {c.coordinate: c.value for row in ws.iter_rows() for c in row if c.value is not None}


def _guide_cells(ws):
    """v2.3: the Cover's Start here guide and its link at the top: the rows that name the report sheets' rows."""
    first = next((r for r in range(1, ws.max_row + 1)
                  if str(ws.cell(r, 4).value or "").startswith("Start here: what each sheet answers")), None)
    out = {"H7"}
    if first:
        out |= {c.coordinate for row in ws.iter_rows(min_row=first) for c in row}
    return out


def _tab(ws):
    c = ws.sheet_properties.tabColor
    return str(c.rgb)[-6:].upper() if c is not None and c.rgb else None


@case("sheet_order_and_tab_colours", "9", "the sheets come in the order set on December 14 2026 (Schedules after "
      "the Balance Sheet; Charts, the four analysis sheets, the five risk sheets, then Sources) and the tabs carry "
      "three fixed colours (model; Charts and analysis; risk), none of them red, amber or green; v2.4: the brand "
      "colour is on the Cover tab only, whatever the brand; the stop-1 workbook has no chart, analysis or risk sheet")
def sheet_order(S):
    import openpyxl
    import build_workbook as B
    import house_style as H
    d = os.path.join(S.tmp, "sheet_order")
    os.makedirs(d, exist_ok=True)
    said = []
    rag = ("C0392B", "D35400", "1E8449", "B7950B", "00B050", "FF0000", "FFC000")
    for name, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        out = os.path.join(d, f"{name}.xlsx")
        B.Builder(m).build(out)
        wb = openpyxl.load_workbook(out)
        need(wb.sheetnames == SHEET_ORDER_23, f"{name}: sheets are {wb.sheetnames}")
        tabs = {ws.title: _tab(ws) for ws in wb}
        model = {tabs[t] for t in SHEET_ORDER_23[1:11] + ["Sources"]}
        green = {tabs[t] for t in ["Charts"] + ANALYSIS_SHEETS}
        risks = {tabs[t] for t in RISK_SHEETS}
        need(len(model) == 1 and len(risks) == 1 and len(green) == 1 and None not in model | risks | green,
             f"{name}: tab colours are not one per group: {tabs}")
        three = [next(iter(model)), tabs["Charts"], next(iter(risks))]
        need(three == [H.HOUSE_TABS["model"], H.HOUSE_TABS["analysis"], H.HOUSE_TABS["risk"]],
             f"{name}: the groups are not the fixed house colours: {three}")
        brand = H.Palette(m.get("brand")).primary
        need(tabs["Cover"] == brand, f"{name}: Cover tab {tabs['Cover']}, brand {brand}")
        said.append(f"{name} Cover {tabs['Cover']}, {'/'.join(three)}")
    for brand in ("F40009", "367C2B", "0033A0", "002F6C", "FFC72C", "000000", "FF6600", "4B0082"):
        got = H.tab_colours(types.SimpleNamespace(primary=brand))
        cols = [got["model"], got["analysis"], got["risk"]]
        need(got["cover"] == brand and cols == list(H.HOUSE_TABS.values()) and not set(cols) & set(rag)
             and len(set(cols)) == 3, f"brand {brand}: {got}")
    model = os.path.join(d, "gd.yaml")
    dump_yaml(_gd_model(S), model)
    stop1 = os.path.join(d, "stop1.xlsx")
    rc, o = S.py("build_workbook.py", model, stop1, "--stop1")
    names = openpyxl.load_workbook(stop1).sheetnames if rc == 0 else []
    need(rc == 0 and not set(names) & set(["Charts"] + ANALYSIS_SHEETS + RISK_SHEETS),
         f"stop-1 workbook: exit {rc}, sheets {names}")
    return "19 sheets in the order set; tabs (model/charts and analysis/risk): " + ", ".join(said) + "; eight " \
        "brands change only the Cover tab; the stop-1 workbook has no chart, analysis or risk sheet"


@case("risk_sheets_every_layout", "9", "the five risk sheets are built for every shape of model (no risk section, "
      "a register that measures impact each way, no switches, one switch, no forward beta, no price history, four "
      "years of history, scenario values given, Coca-Cola); every formula on them points at a sheet that exists; "
      "no formula and no chart outside them reads a risk sheet; and writing a risk section changes no cell of any "
      "other sheet")
def risk_layouts(S):
    import openpyxl
    import build_workbook as B
    out_dir = os.path.join(S.tmp, "risk_layouts")
    os.makedirs(out_dir, exist_ok=True)

    def unswitch(ln):
        for k in ("switch", "bull", "bear", "switch_basis"):
            ln["param"].pop(k, None)

    def none(m):
        for ln in _switched(m):
            unswitch(ln)

    def one(m):
        keep = _switched(m)[0]["param"]["switch"]
        for ln in _switched(m):
            if ln["param"]["switch"] != keep:
                unswitch(ln)

    def no_forward(m):
        m["cost_of_equity"]["forward_beta"] = {"available": False, "reason": "no consensus estimate could be cited"}

    def no_prices(m):
        m["cost_of_equity"].pop("beta_data", None)

    def four_years(m):
        n = len(m["company"]["history_years"])

        def trim(o):
            if isinstance(o, dict):
                for k, v in list(o.items()):
                    if isinstance(v, list) and len(v) == n and k in ("history_years", "history", "reported") \
                            and not any(isinstance(x, (dict, list)) for x in v):
                        o[k] = v[1:]
                    else:
                        trim(v)
            elif isinstance(o, list):
                for x in o:
                    trim(x)
        trim(m)

    def build(name, m, scenarios=False):
        b = B.Builder(m)
        if scenarios:
            labels = list(dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)))
            facts = {"nd_ebitda": 1.0, "cover": 9.0, "min_cash": 800.0}
            b.scenarios = {"asof": "2026-12-05", "base": {"value": 100.0, "target": 105.0},
                           "all": {"bull": {"value": 120.0, "target": 126.0}, "bear": {"value": 80.0, "target": 84.0}},
                           "switches": [{"label": s_, "bull": 101.0 + i, "bear": 99.0 - i, "bear_target": 104.0 - i}
                                        for i, s_ in enumerate(labels)],
                           "stress": {"groups": [{"key": "revenue", "label": "Revenue drivers at bear", "what": "x",
                                                  "value": 90.0, "target": 94.5, "facts": facts},
                                                 {"key": "other", "label": "Other drivers at bear", "what": "y",
                                                  "value": 88.0, "target": 92.4, "facts": facts}],
                                      "severe": {"value": 60.0, "target": 63.0},
                                      "facts": {"base": facts, "all bear": facts}}}
        out = os.path.join(out_dir, re.sub(r"\W+", "_", name) + ".xlsx")
        b.build(out)
        return b, out

    said = []
    variants = (("no risk section", None, False, False), ("register", None, True, False),
                ("register, no switches", none, True, False), ("register, one switch", one, True, False),
                ("register, no forward beta", no_forward, True, False),
                ("register, no price history", no_prices, True, False),
                ("register, four years of history", four_years, True, False),
                ("register, scenario values given", None, True, True))
    models = [(name, edit, _gd_model(S), reg, sc) for name, edit, reg, sc in variants]
    models.append(("Coca-Cola with a register", None, S.model("KO"), True, False))
    for name, edit, m, reg, sc in models:
        if edit:
            edit(m)
        if reg:
            m["risk"] = _test_risk(m)
        else:
            m.pop("risk", None)
        b, out = build(name, m, sc)
        wb = openpyxl.load_workbook(out)
        want = [t for t in SHEET_ORDER_23 if t != "Beta Data" or "beta_data" in m["cost_of_equity"]]
        need(wb.sheetnames == want, f"{name}: sheets are {wb.sheetnames}")
        formulas = 0
        for ws in wb:
            for c, v in _cells(ws).items():
                if not (isinstance(v, str) and v.startswith("=")):
                    continue
                refs = _formula_sheets(v)
                if ws.title in RISK_SHEETS:
                    formulas += 1
                    gone = refs - set(wb.sheetnames)
                    need(not gone, f"{name}: {ws.title}!{c} reads a sheet that does not exist: {sorted(gone)}")
                else:
                    need(not refs & set(RISK_SHEETS), f"{name}: {ws.title}!{c} reads a risk sheet ({v[:80]}); the "
                         "risk sheets are report only")
        read = sorted({sheet for _, sheet, *_ in chart_refs(out)} & set(RISK_SHEETS))
        need(not read, f"{name}: a chart reads {read}")
        rows = getattr(b, "register_rows", None) or {}
        need(rows.get("n", 0) == (10 if reg else 0), f"{name}: {rows.get('n')} register rows, "
             f"{10 if reg else 0} expected")
        text = " | ".join(str(v) for t in RISK_SHEETS for v in _cells(wb[t]).values() if isinstance(v, str))
        need("How the ratings are set" in text, f"{name}: the Risk Summary does not explain its ratings")
        need(("This model has no risk register" in text) == (not reg), f"{name}: wrong note about the register")
        if sc:
            need("as of build" in text and "Revenue drivers at bear" in text, f"{name}: stress runs not written")
        else:
            need("written by the full check" in text, f"{name}: no note that the bear cases are not written yet")
        for t in RISK_SHEETS:
            need(wb[t].print_area, f"{name}: {t} has no print area")
        rg = wb["Risk Register"]                     # printed two pages wide, the risk's name on both
        need(rg.print_title_cols == "$A:$C" and rg.print_title_rows == "$4:$4" and rg.page_setup.scale
             and [k.id for k in rg.col_breaks.brk] == [8], f"{name}: the Risk Register's print setup: columns "
             f"{rg.print_title_cols}, rows {rg.print_title_rows}, scale {rg.page_setup.scale}, breaks "
             f"{[k.id for k in rg.col_breaks.brk]}")
        said.append(f"{name} ({formulas} formulas)")
    # report only: a risk section changes nothing outside the five risk sheets
    plain, _ = build("plain", _gd_plain(S))[1], None
    m = _gd_model(S)
    m["risk"] = _test_risk(m)
    with_risk = build("with risk", m)[1]
    a, c = openpyxl.load_workbook(plain), openpyxl.load_workbook(with_risk)
    moved = [f"{t}!{k}" for t in a.sheetnames if t not in RISK_SHEETS
             for k in set(_cells(a[t])) | set(_cells(c[t])) if _cells(a[t]).get(k) != _cells(c[t]).get(k)]
    need(not moved, f"writing a risk section changed cells outside the risk sheets: {moved[:6]}")
    return "; ".join(said) + "; a risk section changes no cell of the other 15 sheets"


@case("risk_block_checked", "9", "the risk section is checked before it reaches the workbook: a complete block "
      "passes; a misspelt field, an unknown area or driver, a likelihood outside 1 to 5, an impact typed beside a "
      "model driver and an unknown source stop the compile, each named; what is still missing is listed; and the "
      "names of the block's fields are fields nowhere else in the model")
def risk_block(S):
    import risk as R
    import rules
    m = S.model("KO")
    good = _test_risk(m)
    m["risk"] = copy.deepcopy(good)
    hard, soft = R.problems(m)
    need(not hard and not soft, f"a complete block is reported: {hard[:3]} {soft[:3]}")

    def broken(edit):
        mm = copy.deepcopy(m)
        edit(mm["risk"])
        return R.problems(mm)

    def expect(what, edit, where, text, kind):
        hard, soft = broken(edit)
        got = hard if kind == "hard" else soft
        need(any(where in g and text in g for g in got), f"{what}: no {kind} problem naming {where!r} with "
             f"{text!r}; got {hard[:2]} {soft[:2]}")
        if kind == "soft":
            need(not hard, f"{what}: reported as a format error: {hard[:2]}")

    expect("unknown area", lambda r: r["register"][0].update(area="reputation"), "register[1]", "area", "hard")
    expect("likelihood 6", lambda r: r["register"][1].update(likelihood=6), "register[2]", "likelihood", "hard")
    expect("likelihood as text", lambda r: r["register"][1].update(likelihood="high"), "register[2]", "likelihood",
           "hard")
    expect("unknown driver", lambda r: r["register"][0].update(driver="Not a switch"), "register[1]", "driver",
           "hard")
    expect("impact beside a driver", lambda r: r["register"][0].update(impact=4), "register[1]", "impact", "hard")
    expect("no impact without a driver", lambda r: r["register"][6].pop("impact"), "register[7]", "impact", "hard")
    expect("unknown source", lambda r: r["register"][2].update(source="S999"), "register[3]", "S999", "hard")
    expect("21 risks", lambda r: r["register"].extend(copy.deepcopy(r["register"]) + [copy.deepcopy(r["register"][0])]),
           "risk.register", "21 risks", "hard")
    expect("five risks", lambda r: r.update(register=r["register"][:5]), "risk.register", "at least 8", "soft")
    expect("three areas", lambda r: [x.update(area="market") for x in r["register"][:9]], "risk.register",
           "area(s)", "soft")
    expect("no mitigant", lambda r: r["register"][3].pop("mitigant"), "register[4]", "mitigant", "soft")
    expect("no reason for the likelihood", lambda r: r["register"][3].update(likelihood_reason=""), "register[4]",
           "likelihood_reason", "soft")
    expect("no ratings and no note", lambda r: r.pop("credit_ratings"), "credit_ratings", "credit_ratings_note",
           "soft")
    expect("no maturities and no note", lambda r: r.pop("debt_maturities"), "debt_maturities", "note", "soft")
    expect("no exposures and no note", lambda r: r.pop("market_exposures"), "market_exposures", "note", "soft")
    hard, soft = broken(lambda r: (r.pop("credit_ratings"), r.update(credit_ratings_note="10-K and the investor "
                                                                     "site: no rating published")))
    need(not hard and not soft, f"a note in place of the ratings is not accepted: {hard} {soft}")
    # through the compiler, from decisions.yaml
    d = S.copy(S.decided("KO"), "risk_block")
    dec = os.path.join(d, "decisions.yaml")
    with open(dec, encoding="utf-8") as fh:
        base = fh.read()

    def compile_with(block):
        import yaml
        with open(dec, "w", encoding="utf-8") as fh:
            fh.write(base.rstrip() + "\n" + yaml.safe_dump({"risk": block}, sort_keys=False, width=140))
        return S.py("compile_model.py", d)

    rc, out = compile_with(good)
    need(rc == 0, f"a complete risk block does not compile (exit {rc}): {out[-500:]}")
    got = load_yaml(os.path.join(d, "model.yaml")).get("risk") or {}
    need(len(got.get("register") or []) == 10 and set(got["debt_maturities"]["years"]) ==
         set(good["debt_maturities"]["years"]), "the compiled model does not carry the risk block as written")
    bad = copy.deepcopy(good)
    bad["register"][0]["likelyhood"] = bad["register"][0].pop("likelihood")
    bad["register"][1]["area"] = "reputation"
    bad["register"][2]["driver"] = "Not a switch"
    bad["registr"] = []
    rc, out = compile_with(bad)
    need(rc != 0, "a malformed risk block compiled")
    for text in ("likelyhood", "Did you mean", "reputation", "Not a switch", "registr"):
        need(text in out, f"the compile error does not name {text!r}: {out[-900:]}")
    with open(dec, "w", encoding="utf-8") as fh:
        fh.write(base)
    with open(os.path.join(d, "risk_10-K_FY2025.md"), "w", encoding="utf-8") as fh:
        fh.write("# test risk text\n")
    rc, out = S.py("compile_model.py", d)
    need(rc == 0 and "STILL TO FILL" in out and "risk:" in out and "risk_10-K_FY2025.md" in out,
         f"with the 10-K's risk text saved and no risk block, the compile does not ask for one: {out[-500:]}")
    for path, key in (("cover", "rating"), ("dcf", "impact"), ("dcf", "risk"), ("equity", "years"),
                      ("cost_of_equity", "driver")):
        need(rules.unknown_field(path, key), f"`{path}.{key}` is accepted as a field of the model")
    need(rules.unknown_field("", "risk") is None and rules.unknown_field("risk", "register") is None
         and "Did you mean" in str(rules.unknown_field("risk.register[]", "likelyhood")),
         "the risk block's own fields are not known to the compiler")
    return "a complete block passes; 15 faults are each named (8 stop the compile, 7 are listed as still to give); " \
        "the compiler names a misspelt field, a bad area and an unknown driver; risk field names are not accepted " \
        "elsewhere in the model"


@case("risk_register_gate", "9", "the checker asks for the risk register exactly when the pull saved the 10-K's "
      "risk text: no text and no section passes with a note, text without a section fails the full check and only "
      "warns before it, an incomplete section fails, a complete one passes, and a register that mostly names no "
      "driver draws a warning")
def risk_gate(S):
    import verify_model as V
    m = S.model("KO")
    d = os.path.join(S.tmp, f"risk_gate_{S.n}")
    S.n += 1
    os.makedirs(os.path.join(d, "data"))

    def run(model, full=True):
        rep = V.Report("model.yaml", "model.xlsx")
        V.risk_section_check(model, rep, d, full=full)
        return {(i["check"], i["level"]) for i in rep.items}, rep

    got, _ = run(m)
    need(got == {("Risk register", "PASS")}, f"no risk text, no section: {got}")
    with open(os.path.join(d, "data", "risk_10-K_FY2025.md"), "w", encoding="utf-8") as fh:
        fh.write("# test\n")
    got, _ = run(m)
    need(("Risk register", "FAIL") in got, f"risk text saved, no section, full check: {got}")
    got, _ = run(m, full=False)
    need(("Risk register", "WARN") in got and not [g for g in got if g[1] == "FAIL"],
         f"risk text saved, no section, first check: {got}")
    mm = copy.deepcopy(m)
    mm["risk"] = _test_risk(mm)
    got, _ = run(mm)
    need(got == {("Risk register", "PASS"), ("Register risks are measured by the model", "PASS"),
                 ("Debt maturity ladder is complete", "PASS"),
                 ("Register risks cite the filing they were read in", "PASS")}, f"complete section: {got}")
    short = copy.deepcopy(mm)
    short["risk"]["register"] = short["risk"]["register"][:4]
    got, rep = run(short, full=False)
    need(("Risk register", "FAIL") in got, f"four risks, first check: {got}")
    loose = copy.deepcopy(m)
    loose["risk"] = _test_risk(loose, drivers=False)
    got, _ = run(loose)
    need(("Register risks are measured by the model", "WARN") in got and ("Risk register", "PASS") in got,
         f"a register that names few drivers: {got}")
    key = V.scenario_key(mm) if hasattr(V, "scenario_key") else None
    edited = copy.deepcopy(mm)
    edited["risk"]["register"][0]["likelihood"] = 5
    moved = copy.deepcopy(mm)
    moved["dcf"]["terminal_growth"] = float(moved["dcf"]["terminal_growth"]) + 0.001
    need(key and V.scenario_key(edited) == key and V.scenario_key(moved) != key,
         "editing the register should keep the finished scenario runs, and changing an assumption should not")
    return "no text: passes with a note; text without a section: FAIL at the full check, WARN before; four risks: " \
        "FAIL; complete: PASS; mostly typed impacts: WARN; a register edit keeps the finished scenario runs"


@case("example_risk_register", "9", "the bundled GD example carries a complete risk register of its own: the "
      "checker's risk section check passes it, every source it cites is on the model's source list, each driver "
      "it names is one of the model's switches or the cost of equity or terminal growth, and the debt ladder adds "
      "up to the total the 10-K gives")
def example_register(S):
    import risk as R
    import verify_model as V
    m = _gd_model(S)
    need(isinstance(m.get("risk"), dict), "the GD example has no risk section")
    d = os.path.join(S.tmp, f"example_register_{S.n}")
    S.n += 1
    os.makedirs(d)
    rep = V.Report("model.yaml", "model.xlsx")
    V.risk_section_check(m, rep, d, full=True)
    got = {(i["check"], i["level"]) for i in rep.items}
    need(got == {("Risk register", "PASS"), ("Register risks are measured by the model", "PASS"),
                 ("Debt maturity ladder is complete", "PASS"),
                 ("Register risks cite the filing they were read in", "PASS")}, f"{got}")
    reg = R.register(m)
    ids = {str(x["id"]) for x in m["sources"]}
    cited = {t.strip() for x in reg for t in str(x.get("source", "")).split(",")}
    rk = m["risk"]
    cited |= {t.strip() for k in ("debt_maturities", "undrawn_credit") for t in str(rk[k].get("source", "")).split(",")}
    cited |= {t.strip() for k in ("credit_ratings", "market_exposures") for x in rk[k]
              for t in str(x.get("source", "")).split(",")}
    need(cited and cited <= ids, f"sources cited that the model does not list: {sorted(cited - ids)}")
    labels = set(R.switch_labels(m))
    named = [d_ for x in reg for d_ in (R.drivers_of(x) if isinstance(R.drivers_of(x), list) else [R.drivers_of(x)])]
    odd = [d_ for d_ in named if d_ not in labels and d_ not in ("cost_of_equity", "terminal_growth", "none", "all_bear")]
    need(not odd, f"drivers that are not switches of the model: {odd}")
    years = rk["debt_maturities"]["years"]
    need(sum(years.values()) == 8074, f"the ladder adds up to {sum(years.values())}, the 10-K's total is 8,074")
    areas = sorted({str(x["area"]) for x in reg})
    return (f"{len(reg)} risks over {len(areas)} areas ({', '.join(areas)}); {len(set(named) & labels)} of the "
            f"model's {len(labels)} switches named; sources {', '.join(sorted(cited, key=lambda t: int(t[1:])))}; "
            f"ladder 8,074")


def _tenk_html(style="items"):
    """A small 10-K main document for the tests (a made-up company). `items`: captions as bold paragraphs under
    group headings, a paragraph cut by a page break, a page footer on every page, and Items 7A and 3 that point
    elsewhere. `index`: an annual report filed as the 10-K, where Item 1A only gives a page, the risks sit under a
    RISK FACTORS heading and each opens with a short italic caption."""
    filler = ("Demand for our machines depends on our customers' capital budgets, which move with the economy, "
              "with interest rates and with the price of the materials our customers process. ")
    foot = "<p>Test Company | 2025 Form 10-K | %d</p>"
    if style == "index":
        risks = "".join(f"<p><i>{cap}.</i> {filler * 5}</p>" for cap in
                        ("Customer concentration", "Supply", "Competition", "Cybersecurity", "Currency", "Tax"))
        return ("<html><head><title>Test Company annual report</title></head><body>"
                "<p><b>RISK FACTORS</b></p><p>Our results are subject to the risks below.</p>"
                "<p><b>OPERATIONS</b></p>" + risks +
                "<p><b>CYBERSECURITY</b></p><p>We run a security program.</p>"
                "<p><b>FINANCING AND MARKET RISK</b></p><p>" + filler * 3 + "</p>"
                "<p><b>LEGAL PROCEEDINGS</b></p><p>" + filler * 3 + "</p>"
                "<p><b>FORM 10-K CROSS-REFERENCE INDEX</b></p>"
                "<p><b>Item 1</b> Business</p><p>Page 3</p><p><b>Item 1A</b> Risk Factors</p><p>Page 12</p>"
                "<p><b>Item 1B</b> Unresolved Staff Comments</p><p>None</p>"
                "<p><b>Item 3</b> Legal Proceedings</p><p>Page 20</p>"
                "<p><b>Item 7A</b> Quantitative and Qualitative Disclosures About Market Risk</p><p>Page 18</p>"
                "<p><b>Item 8</b> Financial Statements and Supplementary Data</p><p>Page 30</p></body></html>")
    caps = (("Risks Related to Our Business",
             ("Our revenue depends on a small number of customers, and the loss of one would reduce our sales.",
              "We rely on single suppliers for key components, and a disruption could halt production.",
              "Our fixed-price contracts expose us to cost overruns.")),
            ("Legal and Financial Risks",
             ("Changes in trade rules could raise our costs or close markets to us.",
              "Our debt agreements limit our flexibility and a breach could accelerate repayment.",
              "A failure of our information systems could disrupt operations and expose data.")))
    body, page = "", 9
    for group, items in caps:
        body += f"<p><b>{group}</b></p>"
        for i, cap in enumerate(items):
            body += f"<p><b><i>{cap}</i></b></p>"
            if i == 1:                                    # a paragraph cut in two by a page break
                body += f"<p>{filler * 2}Our customers may also delay orders when</p>" + foot % page + \
                        f"<p>their own financing becomes more expensive. {filler}</p>"
            else:
                body += f"<p>{filler * 2}</p>" + foot % page
            page += 1
    return ("<html><head><title>Test Company 10-K</title></head><body>"
            "<p>Table of Contents</p><p>Item 1. Business</p><p>3</p><p>Item 1A. Risk Factors</p><p>9</p>"
            "<p>Item 3. Legal Proceedings</p><p>15</p>"
            "<p>Item 7A. Quantitative and Qualitative Disclosures About Market Risk</p><p>30</p>"
            "<p><b>PART I</b></p><p><b>Item 1. Business</b></p><p>Test Company makes machines.</p>"
            "<p><b>Item 1A. Risk Factors</b></p><p>An investment in our stock involves the risks below.</p>"
            + body +
            "<p><b>Item 1B. Unresolved Staff Comments</b></p><p>None.</p>"
            "<p><b>Item 3. Legal Proceedings</b></p><p>See Note 9 to the consolidated financial statements.</p>"
            "<p><b>Item 4. Mine Safety Disclosures</b></p><p>Not applicable.</p>"
            "<p><b>PART II</b></p><p><b>Item 7. Management's Discussion and Analysis</b></p><p>" + filler + "</p>"
            "<p><b>Market Risk</b></p><p>We are exposed to changes in interest rates and exchange rates. "
            + filler * 2 + "A one-point rise in rates would raise annual interest expense by $4 million.</p>"
            "<p><b>Item 7A. Quantitative and Qualitative Disclosures About Market Risk</b></p>"
            "<p>See Market Risk in Item 7.</p>"
            "<p><b>Item 8. Financial Statements and Supplementary Data</b></p>"
            "<p><b>Note 8. Debt</b></p><p>" + filler + "</p>"
            "<p><b>Note 9. Commitments and Contingencies</b></p><p>We are a defendant in a patent lawsuit. "
            + filler * 3 + "</p><p><b>Note 10. Segments</b></p><p>We report two segments, which this sentence "
            "names so that the test can tell where the note on contingencies ends.</p></body></html>")


@case("risk_text_from_10k", "9", "the 10-K's risk sections are read from the main document whatever its layout: "
      "two made-up layouts (captions as bold paragraphs; an annual report whose Item 1A only gives a page) and the "
      "real FY2025 10-Ks of General Dynamics, Apple, Exxon Mobil, McDonald's and Deere; every risk is numbered, "
      "Items 7A and 3 follow a pointer to the part they name, and page headers are left out")
def risk_text_layouts(S):
    import gzip
    import risk_text as T
    said = []
    sec = T.sections(_tenk_html("items"))
    text, facts = T.markdown(sec, "Test Company", 2025, "https://example.test/k.htm")
    need(facts["captions"] == 6 and facts["items"] == ["1A", "7A", "3"], f"made-up 10-K: {facts}")
    need("### Risks Related to Our Business" in text and "### Legal and Financial Risks" in text
         and "6. A failure of our information systems" in text, "made-up 10-K: captions or groups missing")
    need("Elsewhere in the filing: Market Risk" in text and "annual interest expense by $4 million" in text,
         "made-up 10-K: Item 7A did not follow its pointer to Market Risk")
    need("Elsewhere in the filing: Note 9. Commitments and Contingencies" in text and "patent lawsuit" in text
         and "We report two segments" not in text, "made-up 10-K: Item 3 did not bring Note 9, or ran into Note 10")
    need("Form 10-K |" not in text, "made-up 10-K: page footers are in the text")
    need("delay orders when their own financing" in text, "made-up 10-K: a paragraph cut by a page break stays cut")
    need("**Risk 6.**" in text and text.index("## Item 1A in full") > text.index("## Item 3."),
         "made-up 10-K: the full text does not follow the captions and Items 7A and 3")
    said.append("made-up 10-K 6 risks")
    sec = T.sections(_tenk_html("index"))
    text, facts = T.markdown(sec, "Test Company", 2025, "")
    need(facts["captions"] == 6 and any("only gives a page" in n for n in sec["notes"]),
         f"made-up annual report: {facts} {sec['notes']}")
    need("1. Customer concentration. Demand for our machines" in text and "We run a security program" not in text,
         "made-up annual report: short captions are not listed with their first sentence, or the section ran on")
    need("Elsewhere in the filing: FINANCING AND MARKET RISK" in text
         and "Elsewhere in the filing: LEGAL PROCEEDINGS" in text, "made-up annual report: Items 7A and 3 not found")
    said.append("made-up annual report 6 risks")
    empty = T.markdown(T.sections("<html><body><p>Nothing here.</p></body></html>"), "X", 2025, "")
    need(empty[1]["captions"] == 0 and empty[1]["items"] == [] and "Not found in this document" in empty[0],
         "a document with no items is not reported as such")
    for name, company, captions, market, legal in REAL_10K:
        with gzip.open(os.path.join(PAGES, name), "rt", encoding="utf-8") as fh:
            html = fh.read()
        t0 = time.monotonic()
        sec = T.sections(html)
        text, facts = T.markdown(sec, company, 2025, "")
        took = time.monotonic() - t0
        need(facts["items"] == ["1A", "7A", "3"], f"{company}: items found {facts['items']}")
        need(facts["captions"] == captions == facts["numbered"], f"{company}: {facts['captions']} risk captions "
             f"({facts['numbered']} numbered in the full text), {captions} expected")
        for item, want in (("7a", market), ("3", legal)):
            got = (sec[item].get("elsewhere") or [""])[0]
            need(got.startswith(want) if want else not got, f"{company}: Item {item.upper()} brings "
                 f"{got[:60]!r}, expected {want!r}")
        lines = text.splitlines()
        heads = [ln for ln in lines if re.fullmatch(r"(Financial )?Table of Contents", ln)
                 or re.search(r"\| 20\d\d Form 10-K \| \d+$", ln) or re.fullmatch(r".* 20\d\d Annual Report \d+", ln)]
        need(not heads, f"{company}: page headers in the text: {heads[:3]}")
        need(facts["top_lines"] <= 130 and len(text) < 120000 and took < 10,
             f"{company}: {facts['top_lines']} lines before the full text, {len(text):,} characters, {took:.1f}s")
        said.append(f"{company} {captions}")
    return "risks by caption: " + ", ".join(said)


@case("ingest_saves_risk_text", "9", "the uploaded-10-K path (no SEC access) reads a real 10-K that was written "
      "back out by a browser, with its XBRL tag names in lower case: it finds the three statements, and saves the "
      "risk sections as risk_10-K_FY<year>.md and names the file in pull.json and the pull report, as a live pull does")
def ingest_risk(S):
    import gzip
    d = os.path.join(S.tmp, f"ingest_risk_{S.n}")
    S.n += 1
    os.makedirs(os.path.join(d, "upload"))
    page = os.path.join(d, "upload", "gd-20251231.htm")
    with gzip.open(os.path.join(PAGES, REAL_10K[0][0]), "rb") as src, open(page, "wb") as fh:
        shutil.copyfileobj(src, fh)
    with open(page, encoding="utf-8", errors="ignore") as fh:
        need("<xbrli:startdate>" in fh.read(), "this copy of the filing no longer has lower-case tag names")
    out = os.path.join(d, "data")
    rc, o = S.py("ingest_10k.py", out, page, "--ticker", "GD")
    need(rc == 0 and "DONE" in o, f"exit {rc}: {o[-400:]}")
    with open(os.path.join(out, "pull.json"), encoding="utf-8") as fh:
        pull = json.load(fh)
    with open(os.path.join(out, "statements.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    rf = pull.get("risk_file") or {}
    need(rf.get("file") == "risk_10-K_FY2025.md" and rf.get("captions") == REAL_10K[0][2]
         and rf.get("items") == ["1A", "7A", "3"], f"risk file entry: {rf}")
    need(os.path.exists(os.path.join(out, rf["file"])), "the risk file was not written")
    with open(os.path.join(out, "pull_report.md"), encoding="utf-8") as fh:
        need("## Risk sections" in fh.read(), "the pull report does not name the risk file")
    kinds = sorted({k for k in ("IS", "BS", "CF") if k in json.dumps(st)})
    need(kinds == ["BS", "CF", "IS"], f"statements found: {kinds}")
    return (f"General Dynamics FY2025 from a browser copy: three statements, {rf['captions']} risks by caption, "
            f"Items {', '.join(rf['items'])} in {rf['file']}")


@case("pull_saves_risk_text", "9", "a live pull saves the latest 10-K's risk sections as risk_10-K_FY<year>.md, "
      "records the file in pull.json and the pull report, and fetches the document once; when the document cannot "
      "be read the pull still finishes and says what to read instead")
def pull_risk_text(S):
    out = os.path.join(S.tmp, f"pull_risk_{S.n}")
    S.n += 1
    a = sim_pull(S, out, ["--cik", "111", "--prices", _snapshot(S, "snapR.json", 100.0)])
    need(a["rc"] == 0, f"pull failed: {a['out'][-400:]}")
    p = os.path.join(out, "risk_10-K_FY2025.md")
    need(os.path.exists(p), f"no risk file written: {sorted(os.listdir(out))}")
    with open(p, encoding="utf-8") as fh:
        text = fh.read()
    rf = a["pull"].get("risk_file") or {}
    need(rf.get("file") == "risk_10-K_FY2025.md" and rf.get("captions") == 6 and rf.get("items") == ["1A", "7A", "3"],
         f"pull.json records {rf}")
    need("6. A failure of our information systems" in text and "k.htm" in text, "the risk file lacks the captions "
         "or the filing's address")
    with open(os.path.join(out, "pull_report.md"), encoding="utf-8") as fh:
        report = fh.read()
    need("## Risk sections" in report and "risk_10-K_FY2025.md" in report, "the pull report does not name the file")
    docs = [u for u in a["hits"] if u.endswith("/k.htm")]
    need(len(docs) == 1, f"the 10-K document was fetched {len(docs)} times")
    out2 = os.path.join(S.tmp, f"pull_risk_{S.n}")
    S.n += 1
    b = sim_pull(S, out2, ["--cik", "111", "--prices", _snapshot(S, "snapR.json", 100.0)], tenk=False)
    need(b["rc"] == 0 and not os.path.exists(os.path.join(out2, "risk_10-K_FY2025.md")),
         f"a pull whose 10-K document cannot be read: exit {b['rc']} {b['out'][-300:]}")
    missing = " ".join(str(x) for x in b["pull"].get("missing") or [])
    need("risk sections could not be read" in missing and "k.htm" in missing and not b["pull"].get("risk_file"),
         f"the pull does not say the risk sections are missing: {missing[-300:]}")
    return "risk_10-K_FY2025.md with 6 risks, Items 7A and 3; one fetch of the document; an unreadable document " \
        "is listed as missing and the pull still finishes"


# ================================================================ recalculation suite (needs LibreOffice)
def _facts_row(rep):
    f = rep["facts"]

    def n(k):
        mo = re.search(r"-?[\d,]+\.?\d*", str(f.get(k, "")))
        return float(mo.group().replace(",", "")) if mo else None
    return {"value": n("Value per share"), "target": n("12-month target"), "ke": n("Cost of equity"),
            "rating": f.get("Rating"), "status": rep["status"], "bull_bear": f.get("All bull / all bear value"),
            "today": f.get("At today's market premium"), "terminal": f.get("Terminal FCFE"),
            "reverse": f.get("Reverse DCF (what the price implies)"), "switches": f.get("Switch spreads (bull - bear)")}


def sheet_numbers(xlsx):
    """Read the recalculated DCF and Ke sheets by their labels: what a rebuild of the value needs."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    ws = next(w for w in wb.worksheets if w.title.strip().upper().startswith("DCF"))
    lab = {}
    for r in range(1, ws.max_row + 1):
        a = str(ws.cell(r, 1).value or "").strip()
        if a:
            lab.setdefault(a, []).append(r)

    def one(prefix, i=0, col=2):
        rows = [r for k, v in lab.items() if k.startswith(prefix) for r in v]
        return ws.cell(sorted(rows)[i], col).value if len(rows) > i else None

    def f_(v):
        return float(v) if v not in (None, "") else 0.0

    def d_(v):
        return v.date() if isinstance(v, dt.datetime) else v
    out = {"ke": f_(one("Cost of Equity")), "g": f_(one("Terminal Growth Rate")), "date": d_(one("Valuation Date")),
           "shares": f_(one("Number of Shares")), "shares12": f_(one("Shares, one year out")),
           "tfcfe": f_(one("Terminal-year FCFE")), "noa": f_(one("Non-operating assets added")), "blocks": []}
    if "Derived Cash Flow" in wb.sheetnames:       # v2.5: the terminal year is the Derived Cash Flow's last column
        cf = wb["Derived Cash Flow"]
        tcol = next((c for c in range(2, cf.max_column + 1) if cf.cell(2, c).value == "Terminal year"), None)
        frow = next((r for r in range(3, cf.max_row + 1) if cf.cell(r, 1).value == "FCFE"), None)
        if tcol and frow:
            out["tfcfe"] = f_(cf.cell(frow, tcol).value)
    for i, r in enumerate(sorted(lab["Fiscal year end"])):
        cols = [c for c in range(3, 16) if ws.cell(r, c).value not in (None, "")]
        vps_row = sorted(lab["Valuation per Share ($)"])[i]
        grid = None
        for rr in range(vps_row + 1, vps_row + 12):                     # the sensitivity table under the block
            if ws.cell(rr, 2).value is not None and ws.cell(rr, 3).value is not None \
                    and isinstance(ws.cell(rr, 3).value, (int, float)) and ws.cell(rr, 1).value is None \
                    and abs(f_(ws.cell(rr, 3).value)) < 0.2:
                heads = {round(f_(ws.cell(rr, c).value), 6): c for c in range(3, 12) if ws.cell(rr, c).value is not None}
                for r2 in range(rr + 1, rr + 10):
                    if ws.cell(r2, 2).value is not None and abs(f_(ws.cell(r2, 2).value) - out["ke"]) < 1e-9:
                        c2 = heads.get(round(out["g"], 6))
                        grid = f_(ws.cell(r2, c2).value) if c2 else None
                break
        out["blocks"].append({"ends": [d_(ws.cell(r, c).value) for c in cols],
                              "fcfe": [f_(ws.cell(r + 2, c).value) for c in cols],
                              "pv": [f_(ws.cell(r + 4, c).value) for c in cols],
                              "value": f_(ws.cell(vps_row, 2).value), "centre": grid})
    k = wb["Ke"]
    for r in range(1, k.max_row + 1):
        c = str(k.cell(r, 3).value or "")
        if c.startswith("Cost of equity at today's premium"):
            out["ke_today"] = f_(k.cell(r, 4).value)
        elif c.startswith("Value per share at today's premium"):
            out["vps_today"] = f_(k.cell(r, 4).value)
        elif c.startswith("12-month value per share at today's premium"):
            out["tgt_today"] = f_(k.cell(r, 4).value)
    return out


def rebuild(n, ke, block, date, shares):
    ts = [max((e - date).days / 365.0, 0.0) for e in block["ends"]]
    pv = sum(f * min(t, 1.0) / (1 + ke) ** t for f, t in zip(block["fcfe"], ts))
    return (pv + n["tfcfe"] / (ke - n["g"]) / (1 + ke) ** ts[-1] + n["noa"]) / shares


@case("recalc_gd_baseline", "6", "the bundled GD example at valuation date 2026-12-05 rebuilds to the approved "
      "382.57 / 400.79 / 7.43% and the checker passes", recalc=True)
def recalc_gd(S):
    res = subprocess.run([sys.executable, os.path.join(HERE, "run_regression.py"), "--skill", S.skill],
                         capture_output=True, text=True)
    out = (res.stdout + res.stderr).strip()
    need(res.returncode == 0, out[-600:])
    return " | ".join(out.splitlines()[-4:])


@case("terminal_year_in_derived_cash_flow", "6", "v2.5 (Sravan, Dec 15: \"i want it to be part of derived cash flow "
      "calculation ,not a separate table to calculate\"): the terminal year is the last column of the Derived Cash "
      "Flow, built from its own lines (net income and every balance grown at g, capital expenditure set so equity "
      "reinvestment is g / return on new equity), and the DCF's terminal value reads its FCFE; no bridge is left on "
      "the DCF sheet; GD's value is unchanged and the checker confirms the column follows rule 0.15a; Coca-Cola, "
      "whose PP&E carries no capex split, puts the reinvestment on its PP&E line; checked by recalculating",
      recalc=True)
def terminal_year_in_derived_cash_flow(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    said = []
    for name, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        b = B.Builder(m)
        out = os.path.join(S.tmp, f"terminal_{name}.xlsx")
        b.build(out)
        wf = openpyxl.load_workbook(out)
        cff, dcff = wf["Derived Cash Flow"], wf["DCF"]
        tc, last = b.cf_terminal_col, b.fcols[-1]
        need(tc == last + 1 and cff.cell(2, tc).value == "Terminal year",
             f"{name}: the column after {b.fcst[-1]} is {cff.cell(2, tc).value!r}")
        labels = [str(dcff.cell(r, 1).value or "") for r in range(1, dcff.max_row + 1)]
        need(not any("bridge" in x.lower() or x.startswith("Terminal-year FCFE") for x in labels),
             f"{name}: the DCF sheet still has bridge rows")
        R = b.rows["CF"]
        tv_f = [str(dcff.cell(r, 2).value) for r in range(1, dcff.max_row + 1)
                if str(dcff.cell(r, 1).value or "").startswith("Terminal Value in")]
        need(len(tv_f) == 2 and all(f"'Derived Cash Flow'!$" in f for f in tv_f),
             f"{name}: terminal value formulas {tv_f}")
        plug, owner = b.terminal_plug()
        V.recalc(out)
        wv = openpyxl.load_workbook(out, data_only=True)
        cf, dcf, inc = wv["Derived Cash Flow"], wv["DCF"], wv["Income Statement"]
        D = b.rows["DCF"]
        g, roe, ke = (dcf.cell(D[k], 2).value for k in ("Terminal growth rate", "Return on new equity",
                                                        "Cost of equity"))
        ni = inc.cell(b.rows["IS"][m["income_statement"]["net_income_line"]], last).value
        fcfe_t, ni_t = cf.cell(R["FCFE"], tc).value, cf.cell(R["Net income"], tc).value
        need(abs(ni_t - ni * (1 + g)) < 1e-6, f"{name}: terminal net income {ni_t} vs {ni} x (1+g)")
        want = ni * (1 + g) * (1 - g / roe)
        need(abs(fcfe_t - want) < 1e-6, f"{name}: terminal FCFE {fcfe_t:,.2f} vs rule {want:,.2f}")
        errs = [c.coordinate for row in cf.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("#")]
        need(not errs, f"{name}: error values on the Derived Cash Flow {errs[:5]}")
        tv = [dcf.cell(r, 2).value for r in range(1, dcf.max_row + 1)
              if str(dcf.cell(r, 1).value or "").startswith("Terminal Value in")]
        need(all(abs(x - fcfe_t / (ke - g)) < 1e-6 for x in tv), f"{name}: terminal value {tv} vs FCFE / (Ke - g)")
        reinv = ni_t - fcfe_t
        if name == "GD":
            vps = dcf.cell(D["Value per share"], 2).value
            need(abs(vps - 382.57) < 0.005, f"GD value {vps:.2f}, approved 382.57")
            need(isinstance(plug, tuple) and "Capital expenditures" in plug[1], f"GD: the reinvestment sits on {plug}")
        else:
            need(plug == owner and re.search(r"propert", plug, re.I), f"KO: the reinvestment sits on {plug}")
        said.append(f"{name}: {b.fcst[-1]} net income {ni:,.0f} -> terminal {ni_t:,.0f}, reinvestment {reinv:,.0f} "
                    f"({reinv / ni_t:.1%} = g {g:.2%} / {roe:.1%}), FCFE {fcfe_t:,.0f} on "
                    f"{plug[1].strip() if isinstance(plug, tuple) else plug}")
    return "; ".join(said) + "; GD value 382.57 unchanged"


@case("recalc_parity", "6", "the GD example taken apart into a draft and a decisions file compiles back to the "
      "same model and the same value", recalc=True)
def recalc_parity(S):
    res = subprocess.run([sys.executable, os.path.join(HERE, "parity_test.py"), "--skill", S.skill],
                         capture_output=True, text=True)
    out = (res.stdout + res.stderr).strip()
    need(res.returncode == 0 and "PARITY OK" in out, out[-600:])
    return out.splitlines()[-1]


def _built_case(S, t):
    b = S.built(t)
    need(b["rep"] is not None, f"{t}: no checker report (exit {b['rc']}): {b['out'][-600:]}")
    row = _facts_row(b["rep"])
    need(b["rc"] == 0 and row["status"].startswith("PASSED"),
         f"{t}: checker exit {b['rc']}, {row['status']}: "
         + "; ".join(f"{i['check']}: {str(i['detail'])[:160]}" for i in items(b["rep"], "FAIL")[:4]))
    n = sheet_numbers(b["xlsx"])
    today, tm = n["blocks"]
    checks = [("value today", rebuild(n, n["ke"], today, n["date"], n["shares"]), today["value"]),
              ("12-month target", rebuild(n, n["ke"], tm, n["date"] + dt.timedelta(days=365), n["shares12"]), tm["value"])]
    if "ke_today" in n:
        checks += [("value at today's premium", rebuild(n, n["ke_today"], today, n["date"], n["shares"]), n["vps_today"]),
                   ("target at today's premium", rebuild(n, n["ke_today"], tm, n["date"] + dt.timedelta(days=365),
                                                         n["shares12"]), n["tgt_today"])]
    bad = [f"{name}: sheet {got:.2f}, rebuilt from dates and raw FCFE {mine:.2f}" for name, mine, got in checks
           if abs(mine - got) > 0.005]
    for name, blk in (("value", today), ("target", tm)):
        if blk["centre"] is None or abs(blk["centre"] - blk["value"]) > 0.005:
            bad.append(f"centre of the {name} sensitivity table {blk['centre']} is not the {name} {blk['value']:.2f}")
    need(not bad, f"{t}: " + "; ".join(bad))
    # the reverse DCF reads the same dated cash flows: at the cost of equity it says the price implies (growth
    # held), the independent rebuild gives the price back (the report shows the rate to 0.01 of a point)
    rev = re.search(r"at ([\d,]+\.\d+):.*?or Ke ([\d.]+)% with g held", str(row["reverse"] or ""))
    if rev:
        price, ke_rev = float(rev.group(1).replace(",", "")), float(rev.group(2)) / 100
        back = rebuild(n, ke_rev, today, n["date"], n["shares"])
        need(abs(back / price - 1) < 0.006, f"{t}: the reverse DCF says the price {price:,.2f} implies Ke "
             f"{ke_rev:.2%}, but the dated cash flows at that rate give {back:,.2f}")
    for name in ("DCF timing rebuilt", "Forecast years are dated"):
        need(items(b["rep"], None, name), f"{t}: the workbook's own figures tie, but this version's checker has no "
             f"check that rebuilds them: no `{name}...` item in its report")
        need(items(b["rep"], "PASS", name), f"{t}: the checker's `{name}...` check did not pass: "
             + "; ".join(str(i["detail"])[:200] for i in items(b["rep"], None, name)))
    return (f"{row['status']}; value {row['value']:.2f}, target {row['target']:.2f}, Ke {row['ke']:.2f}%, "
            f"{row['rating']}; all bull / all bear {row['bull_bear']}; value, target, both premiums and both "
            f"sensitivity centres rebuilt from dates and raw FCFE to the cent"
            + (f"; the reverse DCF's Ke {ke_rev:.2%} gives the price back ({back:,.2f} vs {price:,.2f})" if rev else "")
            + f" ({b['seconds']:.0f}s)")


@case("recalc_coca_cola", "6", "Coca-Cola's frozen pack: full checker with every scenario switch; value, target, "
      "both premiums and the sensitivity centres rebuilt independently", recalc=True)
def recalc_ko(S):
    return _built_case(S, "KO")


@case("recalc_costco", "6", "Costco's frozen pack (52/53-week year): the same", recalc=True)
def recalc_cost(S):
    return _built_case(S, "COST")


@case("recalc_adobe", "6", "Adobe's frozen pack (valued after its year end; debt 6,363): the same", recalc=True)
def recalc_adbe(S):
    return _built_case(S, "ADBE")


@case("recalc_range_wording", "4f", "a cost of equity below the analysts' range is never called inside it; the 50 "
      "basis point allowance is said apart", recalc=True)
def recalc_wording(S):
    b = S.built("KO")
    it = items(b["rep"], None, "Cost of equity beside the analyst range")
    need(it, "no analyst-range line in the report")
    txt = str(it[0]["detail"])
    mo = re.search(r"analysts ([\d.]+)%\s*-\s*([\d.]+)%", txt)
    ke = _facts_row(b["rep"])["ke"]
    need(mo and ke is not None, f"cannot read the range from: {txt[:200]}")
    lo, hi = float(mo.group(1)), float(mo.group(2))
    need(ke < lo, f"test set-up: Ke {ke}% is not below the range {lo}-{hi}%")
    said_inside = re.search(r"main Ke[^;]*\binside\b", txt) or (re.search(r"\binside\b", txt) and "below" not in txt)
    need(not said_inside, f"Ke {ke:.2f}% against {lo:.2f}%-{hi:.2f}% is described as inside: {txt[:230]}")
    need(re.search(r"basis points? below the range", txt) and "allowance" in txt, f"wording: {txt[:230]}")
    return txt[txt.find("main Ke"):][:170]


@case("recalc_final_year_capex", "4g", "the final-year capex and depreciation figures are shown under the default "
      "terminal method too, with the terminal-year FCFE both ways; the steady-state warning stays with the "
      "cash-flow terminal (rule 0.15a)", recalc=True)
def recalc_capex(S):
    b = S.built("KO")
    f = b["rep"]["facts"].get("Final-year reinvestment", "")
    need(re.search(r"capex / depreciation [\d.]+x", f) and "return on new equity" in f and "cash-flow bridge" in f,
         "the report of a model on the default terminal method shows no final-year capex / depreciation figure")
    need(items(b["rep"], None, "Final-year capex covers depreciation"), "the capex check did not run")
    need(not [i for i in items(b["rep"], "WARN") if "steady" in i["check"].lower()],
         "the steady-state warning fired under the return-on-new-equity terminal")
    return f[:200]


@case("recalc_label_invariance", "2", "changing only a debt line's cash flow section label leaves FCFE and the "
      "value unchanged", recalc=True)
def recalc_label(S):
    base = S.built("KO")
    d = S.copy(S.decided("KO"), "label")
    dec = _decisions(d)
    m = load_yaml(os.path.join(d, "model.yaml"))
    ln = next(x for x in m["balance_sheet"]["lines"] if x.get("debt") and x.get("role") != "credit_line")
    was = ln.get("cf_section")
    new = "operating" if was != "operating" else "investing"
    dec["params"].setdefault(f"BS:{ln['name']}", {})["cf_section"] = new
    dump_yaml(dec, os.path.join(d, "decisions.yaml"))
    rc, out = S.py("compile_model.py", d, "--check")
    need(os.path.exists(os.path.join(d, "KO model.checks.json")), f"no report (exit {rc}): {out[-500:]}")
    m2 = load_yaml(os.path.join(d, "model.yaml"))
    ln2 = next(x for x in m2["balance_sheet"]["lines"] if x["name"] == ln["name"])
    need(ln2.get("cf_section") == new, f"the label did not change ({ln2.get('cf_section')})")
    a, b = sheet_numbers(base["xlsx"]), sheet_numbers(os.path.join(d, "KO model.xlsx"))
    need(all(abs(x - y) < 1e-6 for x, y in zip(a["blocks"][0]["fcfe"], b["blocks"][0]["fcfe"])),
         f"FCFE moved: {a['blocks'][0]['fcfe'][:2]} -> {b['blocks'][0]['fcfe'][:2]}")
    need(abs(a["blocks"][0]["value"] - b["blocks"][0]["value"]) < 1e-6, "the value moved")
    return f"`{ln['name']}` moved from {was or 'financing'} to {new}: FCFE and the value {b['blocks'][0]['value']:.2f} " \
           f"unchanged"


@case("recalc_stakes_checker", "4", "the checker asks for a call on two stakes of 1.8% and 1.5% of value that the "
      "model does not list", recalc=True)
def recalc_stakes(S):
    base = S.built("KO")
    n = sheet_numbers(base["xlsx"])
    val = n["blocks"][0]["value"] * n["shares"]
    d = S.copy(S.decided("KO"), "stakes_chk")
    m = load_yaml(os.path.join(d, "model.yaml"))
    m["dcf"]["stake_candidates"] = list(m["dcf"].get("stake_candidates") or []) + [
        {"name": "Investment A", "value_musd": round(0.018 * val, 1), "filing": "10-Q", "quote": "test", "source": "S1"},
        {"name": "Investment B", "value_musd": round(0.015 * val, 1), "filing": "10-Q", "quote": "test", "source": "S1"}]
    dump_yaml(m, os.path.join(d, "model.yaml"))
    rc, out = S.py("verify_model.py", os.path.join(d, "model.yaml"), os.path.join(d, "KO model.xlsx"), "--no-scenarios")
    with open(os.path.join(d, "KO model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    f = [i for i in items(rep, "FAIL") if "Investment A" in str(i["detail"]) and "Investment B" in str(i["detail"])]
    need(f, "two unlisted stakes of 1.8% and 1.5% of value (3.3% together) pass the checker: "
         + str([i["detail"][:120] for i in items(rep, None, "Stakes in the filing")]))
    need(items(rep, None, "Non-operating assets pass the three tests"), "the three tests no longer run")
    return f[0]["check"] + ": " + str(f[0]["detail"])[:150]


@case("recalc_evidence_rebuild", "5", "a workbook is rebuilt from its evidence bundle alone, in a new folder, to "
      "the same value, target, cost of equity, rating and checker status", recalc=True)
def recalc_evidence(S):
    import zipfile
    base = S.built("KO")
    src = os.path.dirname(base["xlsx"])
    rc, out = S.py("runlog.py", src, "--evidence")
    zips = glob.glob(os.path.join(src, "*.evidence.zip"))
    need(rc == 0 and zips, f"no bundle (exit {rc}): {out[-300:]}")
    new = os.path.join(S.tmp, "rebuilt_from_evidence", "KO")
    os.makedirs(new)
    zipfile.ZipFile(zips[0]).extractall(new)
    for f in glob.glob(os.path.join(new, "KO model.*")) + [os.path.join(new, "MANIFEST.json")]:
        os.remove(f)                                  # the workbook, its reports and the scenario cache: all rebuilt
    rc, out = S.py("compile_model.py", new, "--full")
    need(os.path.exists(os.path.join(new, "KO model.checks.json")), f"no report (exit {rc}): {out[-500:]}")
    with open(os.path.join(new, "KO model.checks.json"), encoding="utf-8") as fh:
        a, b = _facts_row(base["rep"]), _facts_row(json.load(fh))
    diff = [k for k in ("value", "target", "ke", "rating", "status", "bull_bear", "today", "terminal", "reverse")
            if a[k] != b[k]]
    need(not diff, "rebuilt from the bundle, these differ: " + "; ".join(f"{k}: {a[k]} -> {b[k]}" for k in diff))
    return (f"rebuilt in a new folder from the bundle: value {b['value']:.2f}, target {b['target']:.2f}, Ke "
            f"{b['ke']:.2f}%, {b['rating']}, {b['status']}: all the same")


@case("recalc_finance_arm_funding", "2", "the full checker runs the finance arm check on a recalculated workbook "
      "when the model says the company has a finance arm, and not otherwise", recalc=True)
def recalc_finance_arm(S):
    name = "Finance arm: borrowings move with the lending they fund"
    d = S.copy(S.decided("KO"), "arm")
    path = os.path.join(d, "model.yaml")
    m0 = load_yaml(path)
    line = next(x for x in m0["balance_sheet"]["lines"] if x.get("kind") == "asset" and x.get("history")
                and "receivable" in x["name"].lower())

    def run(arm):
        m = copy.deepcopy(m0)
        for x in m["balance_sheet"]["lines"]:
            if x["name"] == line["name"]:
                x["label"] = "Financing receivables - net"       # in the model only: the name and figures stay
        ccs = m["cost_of_equity"]["company_capital_structure"]
        ccs.pop("finance_arm", None)
        if arm:
            ccs["finance_arm"] = True
        dump_yaml(m, path)
        S.py("verify_model.py", path, os.path.join(d, "KO model.xlsx"), "--no-scenarios")
        with open(os.path.join(d, "KO model.checks.json"), encoding="utf-8") as fh:
            return items(json.load(fh), None, name)

    got = run(True)
    need(got, "this version's checker has no check on a finance arm's lending against its borrowings")
    need(re.search(r"lending \(.*\) goes from [\d,]+ in \d{4} to [\d,]+ in \d{4}E .*borrowings from [\d,]+ to [\d,]+",
                   got[0]["detail"]), f"the two changes are not shown: {got[0]['detail'][:200]}")
    none = run(False)
    need(not none, f"a company with no finance arm got the check: {none and none[0]['detail'][:160]}")
    return f"{got[0]['level']}: {got[0]['detail'][:170]}; no such item without a finance arm"


@case("recalc_finance_arm_start", "2", "Caterpillar's frozen pack built end to end with test decisions: the "
      "lending and the borrowings both start held, so the arm's funding moves no cash to or from owners by default",
      recalc=True)
def recalc_finance_arm_start(S):
    b = S.built("CAT")
    need(b["rep"], f"Caterpillar did not build (exit {b['rc']}): {b['out'][-500:]}")
    row = _facts_row(b["rep"])
    it = items(b["rep"], None, "Finance arm: borrowings move with the lending they fund")
    need(it, "this version's checker has no check on a finance arm's lending against its borrowings")
    mo = re.search(r"lending \((.*?)\) goes from ([\d,]+) in \d{4} to ([\d,]+) in \d{4}E.*?borrowings from "
                   r"([\d,]+) to ([\d,]+)", it[0]["detail"])
    need(mo, f"the two changes are not shown: {it[0]['detail'][:200]}")
    l0, l1, d0, d1 = (float(x.replace(",", "")) for x in mo.groups()[1:])
    need(abs(l1 - l0) < 0.5 and abs(d1 - d0) < 0.5,
         f"with the draft's starting methods, lending ({mo.group(1)}) goes from {l0:,.0f} to {l1:,.0f} "
         f"({l1 - l0:+,.0f}) while borrowings go from {d0:,.0f} to {d1:,.0f} ({d1 - d0:+,.0f}): the two do not "
         f"start on one basis, and owners' cash flow carries the {abs((l1 - l0) - (d1 - d0)):,.0f} between them "
         f"(value {row['value']:.2f})")
    need(it[0]["level"] == "PASS", f"the check is {it[0]['level']}: {it[0]['detail'][:200]}")
    need(str(row["status"]).startswith("PASSED"), f"checker status {row['status']}")
    return (f"lending {l0:,.0f} to {l1:,.0f}, borrowings {d0:,.0f} to {d1:,.0f}; value {row['value']:.2f}, target "
            f"{row['target']:.2f}, Ke {row['ke']:.2f}%, {row['rating']}, {row['status']} (test decisions, with a "
            f"stand-in terminal return: not a view of the company)")


@case("recalc_charts", "8", "the full checker on the GD example delivers a workbook whose charts are all there "
      "after recalculation (through the recalculation script and through a LibreOffice re-save), whose scenario "
      "table holds the checker's own runs, whose chart ranges hold no errors, and whose live charts move when a "
      "switch is flipped", recalc=True)
def recalc_charts(S):
    import openpyxl
    import verify_model as V
    d = os.path.join(S.tmp, "recalc_charts")
    os.makedirs(d, exist_ok=True)
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    dump_yaml(_gd_model(S), model)
    t0 = time.monotonic()
    rc, o = S.py("verify_model.py", model, out, "--budget", "0")
    took = time.monotonic() - t0
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    need(rc == 0 and rep["status"].startswith("PASSED"), f"exit {rc}, {rep['status']}: {o[-300:]}")
    for name in ("Charts are in the workbook", "The delivered workbook is the one that was checked"):
        need(items(rep, "PASS", name), f"no passed `{name}` line in the report")
    have, drivers = len(chart_files(out)), len(_switched(_gd_model(S)))
    need(have == 8 + drivers, f"{have} charts after recalculation, {8 + drivers} expected")
    bad = chart_problems(out, values=True)
    need(not bad, "after recalculation: " + "; ".join(bad[:5]))
    ws = openpyxl.load_workbook(out, data_only=True)["Charts"]
    cells = {str(ws.cell(r, 23).value): r for r in range(1, ws.max_row + 1) if ws.cell(r, 23).value}
    errors = [f"{c.coordinate} {c.value}" for row in ws.iter_rows() for c in row
              if isinstance(c.value, str) and (c.value.startswith("#") or c.value.startswith("Err:"))]
    need(not errors, f"error values on the Charts sheet: {errors[:5]}")
    with open(os.path.join(d, "GD model.scenarios.json"), encoding="utf-8") as fh:
        runs = json.load(fh)["runs"]
    got = {k: ws.cell(cells[k], 24).value for k in ("Base case at build", "All switches bull", "All switches bear")}
    need(abs(got["All switches bull"] - runs["all bull"]["value"]) < 1e-9
         and abs(got["All switches bear"] - runs["all bear"]["value"]) < 1e-9
         and f"{got['Base case at build']:.2f}" == str(rep["facts"]["Value per share"]),
         f"scenario table {got} against the checker's runs {runs['all bull']['value']}, {runs['all bear']['value']} "
         f"and value {rep['facts']['Value per share']}")
    need(any(k.startswith("Current: the base value and the case inputs match") for k in cells), "the table does not say it is current")
    sums = ws.cell(cells["Value per share (the sum)"], 24).value
    need(abs(sums - got["Base case at build"]) < 0.005, f"present values per share add to {sums}, value "
         f"{got['Base case at build']}")
    # a LibreOffice re-save (what the checker does when the recalculation script is missing) keeps them too
    resave = os.path.join(d, "resaved.xlsx")
    shutil.copyfile(out, resave)
    env_was = os.environ.pop("RECALC_SCRIPT", None)
    try:
        with patched(V, RECALC_DEFAULT=os.path.join(d, "no-such-script.py")):
            V.recalc(resave)
    finally:
        if env_was is not None:
            os.environ["RECALC_SCRIPT"] = env_was
    kept = len(chart_files(resave))
    need(kept == have, f"a LibreOffice re-save kept {kept} of {have} charts")
    # the charts are live: set the first switch to bull, recalculate, and the chart tables follow the model
    b = V.Builder(_gd_model(S))
    b.layout()
    b.layout_cover()
    first = next(iter(b.switch_label_row))
    flipped = os.path.join(d, "flipped.xlsx")
    wb2 = openpyxl.load_workbook(out)
    wb2["Cover"].cell(b.switch_label_row[first], V.SW_COL).value = 1
    wb2.save(flipped)
    V.recalc(flipped)
    wf = openpyxl.load_workbook(flipped, data_only=True)
    wsf = wf["Charts"]
    cf = {str(wsf.cell(r, 23).value): r for r in range(1, wsf.max_row + 1) if wsf.cell(r, 23).value}
    dcf = wf["DCF"]
    vrow = next(r for r in range(1, dcf.max_row + 1) if dcf.cell(r, 1).value == "Model Valuation")
    new_value = dcf.cell(vrow, 2).value
    new_sum = wsf.cell(cf["Value per share (the sum)"], 24).value
    need(new_value > got["Base case at build"] + 0.5 and abs(new_sum - new_value) < 0.005,
         f"{first} set to bull: value {new_value}, chart table sums to {new_sum}")
    need(any(k.startswith("The model has changed since these scenario values were written") for k in cf),
         "after a switch was flipped the scenario table still says it is current")
    want_run = runs[f"{first} bull"]["value"]
    need(abs(new_value - want_run) < 0.005, f"{first} bull: workbook {new_value}, the checker's run {want_run}")
    return (f"PASSED in {took:.0f}s; {have} charts after recalculation and after a LibreOffice re-save; scenario "
            f"table = the checker's runs ({got['All switches bear']:.2f} / {got['Base case at build']:.2f} / "
            f"{got['All switches bull']:.2f}); {first} set to bull moves the value to {new_value:.2f}, the chart "
            f"tables follow and the table says it is out of date")


# ================================================================ section 10: the analysis sheets (v2.2)
def _stand_in_runs(m):
    """Scenario values a build can be handed without the checker: test figures, not a run of any model."""
    labels = list(dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)))

    def figures(k):
        return {"revenue": 1000.0 * k, "operating_income": 100.0 * k, "net_income": 80.0 * k, "fcfe": 300.0 * k}
    return {"asof": "2026-12-05", "base": {"value": 100.0, "target": 105.0},
            "all": {"bull": {"value": 120.0, "target": 126.0}, "bear": {"value": 80.0, "target": 84.0}},
            "switches": [{"label": s_, "bull": 101.0 + i, "bear": 99.0 - i, "bear_target": 104.0 - i}
                         for i, s_ in enumerate(labels)],
            "cases": {"bear": figures(0.9), "base": figures(1.0), "bull": figures(1.1)}}


@case("analysis_sheets_every_layout", "10", "the four analysis sheets (Scenarios, Price Implied, Returns, Earnings "
      "Quality) are built for every shape of model: the GD example, no probabilities, no switches, one switch, no "
      "forward beta, no price history, no reported cash flow sheet, four years of history, scenario values given, "
      "and the Coca-Cola, Costco, Adobe and Caterpillar test models. Every formula on them reads a model sheet "
      "that exists (never Charts or a risk sheet); no formula and no chart outside them reads one of them; the "
      "probabilities are input cells holding the model file's own; the scan shows the ten fixed thresholds; "
      "writing the sheets changes no cell of any other sheet, and changing the probabilities changes only their "
      "own row")
def analysis_layouts(S):
    import openpyxl
    import analysis as A
    import build_workbook as B
    out_dir = os.path.join(S.tmp, "analysis_layouts")
    os.makedirs(out_dir, exist_ok=True)

    def unswitch(ln):
        for k in ("switch", "bull", "bear", "switch_basis"):
            ln["param"].pop(k, None)

    def none(m):
        for ln in _switched(m):
            unswitch(ln)

    def one(m):
        keep = _switched(m)[0]["param"]["switch"]
        for ln in _switched(m):
            if ln["param"]["switch"] != keep:
                unswitch(ln)

    def no_weights(m):
        m.pop("scenarios", None)

    def no_forward(m):
        m["cost_of_equity"]["forward_beta"] = {"available": False, "reason": "no consensus estimate could be cited"}

    def no_prices(m):
        m["cost_of_equity"].pop("beta_data", None)

    def no_rcf(m):
        m.pop("cash_flow_history", None)

    def four_years(m):
        n = len(m["company"]["history_years"])

        def trim(o):
            if isinstance(o, dict):
                for k, v in list(o.items()):
                    if isinstance(v, list) and len(v) == n and k in ("history_years", "history", "reported") \
                            and not any(isinstance(x, (dict, list)) for x in v):
                        o[k] = v[1:]
                    else:
                        trim(v)
            elif isinstance(o, list):
                for x in o:
                    trim(x)
        trim(m)

    def build(name, m, runs=False):
        b = B.Builder(m)
        if runs:
            b.scenarios = _stand_in_runs(m)
        out = os.path.join(out_dir, re.sub(r"\W+", "_", name) + ".xlsx")
        b.build(out)
        return b, out

    variants = [(name, edit, _gd_model(S), runs) for name, edit, runs in (
        ("GD example", None, False), ("no probabilities", no_weights, False), ("no switches", none, False),
        ("one switch", one, False), ("no forward beta", no_forward, False), ("no price history", no_prices, False),
        ("no reported cash flow sheet", no_rcf, False), ("four years of history", four_years, False),
        ("scenario values given", None, True))]
    variants += [(f"{t} test model", None, S.model(t), False) for t in ("KO", "COST", "ADBE", "CAT")]
    model_sheets = set(SHEET_ORDER_23[:11])
    least = {"Scenarios": 12, "Price Implied": 150, "Returns": 150, "Earnings Quality": 120}
    said = []
    for name, edit, m, runs in variants:
        if edit:
            edit(m)
        b, out = build(name, m, runs)
        wb = openpyxl.load_workbook(out)
        want = [t for t in SHEET_ORDER_23 if (t != "Beta Data" or "beta_data" in m["cost_of_equity"])
                and (t != "Reported Cash Flow" or m.get("cash_flow_history"))]
        need(wb.sheetnames == want, f"{name}: sheets are {wb.sheetnames}")
        parts = {t: part(wb, t) for t in ANALYSIS_TITLES}
        count = {t: sum(1 for v in _cells(pt).values() if isinstance(v, str) and v.startswith("="))
                 for t, pt in parts.items()}
        for ws in wb:
            for c, v in _cells(ws).items():
                if not (isinstance(v, str) and v.startswith("=")):
                    continue
                refs = _formula_sheets(v)
                if ws.title in ANALYSIS_SHEETS:
                    odd = refs - (model_sheets & set(wb.sheetnames)) - {ws.title}
                    need(not odd, f"{name}: {ws.title}!{c} reads {sorted(odd)}; an analysis sheet reads the model's "
                         f"own sheets only ({v[:80]})")
                else:
                    need(not refs & set(ANALYSIS_SHEETS), f"{name}: {ws.title}!{c} reads an analysis sheet "
                         f"({v[:80]}); the analysis sheets are report only")
        read = sorted({sheet for _, sheet, *_ in chart_refs(out)} & set(ANALYSIS_SHEETS))
        need(not read, f"{name}: a chart reads {read}")
        for t in ANALYSIS_TITLES:
            need(parts[t].print_area, f"{name}: {t} has no print area")
            need(count[t] >= least[t], f"{name}: {t} holds {count[t]} formulas, at least {least[t]} expected")
            words = [v for v in _cells(parts[t]).values() if isinstance(v, str) and not v.startswith("=")]
            need(any("Report only" in v for v in words), f"{name}: {t} does not say that it is report only")
        # Scenarios: the probabilities are the model file's own, in input cells; the case values say where they are from
        sc = parts["Scenarios"]
        text = " | ".join(str(v) for v in _cells(sc).values() if isinstance(v, str))
        w, given = A.weights(m)
        got = [sc.cell(b.scen["p"], c).value for c in (2, 3, 4)]
        need(got == [w["bear"], w["base"], w["bull"]], f"{name}: probabilities on the sheet {got}, the model's {w}")
        need(all(sc.cell(b.scen["p"], c).fill.fill_type == "solid" for c in (2, 3, 4)),
             f"{name}: the probabilities are not marked as input cells")
        need(("Starting point, not a judgment" in text) == (not given), f"{name}: wrong note beside the "
             f"probabilities (given: {given})")
        values = [sc.cell(b.scen["v"], c).value for c in (2, 3, 4)]
        if runs:
            need(values == [80.0, 100.0, 120.0] and "As of build (2026-12-05)" in text
                 and "What each case looks like" in text and "Each switched driver on its own" in text
                 and "Current: the base value and the case inputs match the build" in text, f"{name}: the checker's runs are not "
                 f"written ({values})")
        elif _switched(m):
            need(values[0] == values[2] == "after the full check" and str(values[1]).startswith("=DCF!")
                 and "written by the full check" in text, f"{name}: no note that bear and bull are not written yet")
        else:
            need(values[0] == values[2] == "no switched driver" and "no bear or bull case to weight" in text,
                 f"{name}: a model with no switches should say that it has no bear or bull case")
        # Price Implied: two solves of STEPS halvings each, worked beside the printed columns
        pi = parts["Price Implied"]
        steps = [pi.cell(r, 7).value for r in range(pi.first, pi.max_row + 1)]
        need(steps.count(A.STEPS) == 2 and steps.count("answer") == 2 and steps.count(1) == 2,
             f"{name}: the two solves are not {A.STEPS} steps each")
        last_col = re.search(r"\$([A-Z]+)\$\d+$", pi.print_area.replace("'", "")).group(1)
        need(last_col in ("E", "F"), f"{name}: the working columns (G on) are inside the printed page "
             f"({pi.print_area})")
        need(pi.first > 1 and [k.id for k in pi.ws.row_breaks.brk] == [pi.first - 1]
             and pi.ws.page_setup.scale and not pi.ws.sheet_properties.pageSetUpPr.fitToPage,
             f"{name}: Price Implied does not start a printed page of its own (breaks "
             f"{[k.id for k in pi.ws.row_breaks.brk]}, part from row {pi.first})")
        for key in ("price", "value", "tie", "g", "ke", "uplift"):
            v = pi.cell(b.implied[key], 2).value
            need(isinstance(v, str) and v.startswith("="), f"{name}: Price Implied `{key}` is not a formula: {v!r}")
        # Earnings Quality: ten tests, each with the thresholds fixed in the skill
        eq, q = parts["Earnings Quality"], b.eq_scan
        need(q["n"] == len(A.SCAN) == 10 and list(q["rows"]) == [s[0] for s in A.SCAN], f"{name}: scan rows {q}")
        measured = 0
        for key, worse_high, clear, flag in A.SCAN:
            r = q["rows"][key]
            cuts = [eq.cell(r, c).value for c in (3, 4, 5)]
            need(cuts == list(A._cuts_text(key, worse_high, clear, flag)), f"{name}: scan row {key} shows {cuts}")
            word, fig = str(eq.cell(r, 6).value), eq.cell(r, 2).value
            need(str(clear) in word and str(flag) in word and all(x in word for x in A.VERDICTS),
                 f"{name}: scan row {key} does not rate on {clear} and {flag}: {word[:90]}")
            if fig == "n/a":
                need(str(eq.cell(r, 7).value).startswith("Not measured"), f"{name}: scan row {key} has no figure "
                     f"and does not say why")
            else:
                measured += 1
        need(measured >= 7, f"{name}: only {measured} of the ten tests are measured")
        rt = parts["Returns"]
        yr = next(r for r in range(eq.first, eq.max_row + 1) if eq.cell(r, 1).value == "Year by year")
        # v2.3: one sheet, so one row of print titles: Returns' years (the same columns as Earnings Quality's)
        need(rt.print_title_rows == "$3:$3" and yr > q["first"] + q["n"] and eq.first > rt.max_row
             and eq.first - 1 in [k.id for k in eq.ws.row_breaks.brk],
             f"{name}: the years do not head every printed page of Returns and Quality ({rt.print_title_rows}), or "
             f"Earnings Quality (from row {eq.first}) does not start a page")
        cut = [f"{ws_.title}!A{r}" for ws_ in (rt, eq) for r in range(1, ws_.max_row + 1)
               if isinstance(ws_.cell(r, 1).value, str) and len(ws_.cell(r, 1).value) > A.LABEL_FITS
               and ws_.cell(r, 2).value is not None and not ws_.cell(r, 1).alignment.wrap_text]
        need(not cut, f"{name}: labels too long for their column are not wrapped, so the first year's figure "
             f"cuts them off: {cut[:5]}")
        labels = [str(rt.cell(r, 1).value) for r in range(1, rt.max_row + 1)]
        for lab in ("Return on equity (net income / shareholders' equity)", "Net margin",
                    "The return the terminal value assumes, against the record"):
            need(lab in labels, f"{name}: Returns has no row `{lab}`")
        said.append(f"{name} ({sum(count.values())} formulas, {measured}/10 tests measured)")
    # report only, at the level of the file: the sheets write nothing anywhere else
    _, full = build("with the analysis", _gd_model(S))
    with patched(B.analysis, add=lambda b_: None):
        _, bare = build("without the analysis", _gd_model(S))
    a, c = openpyxl.load_workbook(full), openpyxl.load_workbook(bare)
    moved = [f"{t}!{k}" for t in a.sheetnames if t not in ANALYSIS_SHEETS
             for k in set(_cells(a[t])) | set(_cells(c[t])) if _cells(a[t]).get(k) != _cells(c[t]).get(k)
             and not (t == "Cover" and k in _guide_cells(a[t]))]
    need(not moved, f"writing the analysis sheets changed cells outside them: {moved[:6]}")
    need(not _cells(c["Returns and Quality"]), "the comparison build still wrote the Returns sheet")
    m2 = _gd_model(S)
    m2["scenarios"] = {"probabilities": {"bull": 0.1, "base": 0.6, "bear": 0.3}, "reason": "test weights"}
    b2, other = build("other probabilities", m2)
    c2 = openpyxl.load_workbook(other)
    moved = sorted(f"{t}!{k}" for t in a.sheetnames
                   for k in set(_cells(a[t])) | set(_cells(c2[t])) if _cells(a[t]).get(k) != _cells(c2[t]).get(k))
    row = b2.scen["p"]
    need(moved == [f"Scenarios!{x}{row}" for x in "BCDF"], f"changing the probabilities changed {moved[:8]}")
    return "; ".join(said) + "; the four parts change no cell of the other 17 sheets (the Cover guide aside, " \
        "which links to them); other probabilities change only their own row"


# ================================================================ section 11: v2.3 (fewer sheets, three fixes)
@case("start_here_guide", "11", "v2.3 (Sravan, December 14: \"Fewer sheets plus a guide\"): the Cover ends with a "
      "Start here guide that names every sheet of the workbook once, each a link to its own sheet, and every part "
      "written below another a link to the row where that part starts; a link at the top of the Cover leads to it; "
      "the printed Cover stops above the guide")
def start_here_guide(S):
    import openpyxl
    import build_workbook as B
    d = os.path.join(S.tmp, "guide")
    os.makedirs(d, exist_ok=True)
    said = []
    for name, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        out = os.path.join(d, f"{name}.xlsx")
        b = B.Builder(m)
        b.build(out)
        wb = openpyxl.load_workbook(out)
        cv = wb["Cover"]
        links = {}
        for row in cv.iter_rows(min_col=4, max_col=4):
            for c in row:
                if c.hyperlink is not None and c.row > 8:
                    links[str(c.value)] = c.hyperlink.location
        sheets = {loc.split("!")[0].strip("'") for loc in links.values()}
        need(sheets == set(wb.sheetnames), f"{name}: the guide links to {sorted(sheets)}, the workbook has "
             f"{wb.sheetnames}")
        for part_name, key in (("Price Implied", "Implied"), ("Earnings Quality", "EQ"), ("Market Risk", "MRisk")):
            loc = links.get(f"{part_name}, below")
            want = f"'{wb[PART_OF[part_name]].title}'!A{b.risk_layout[key].r0 + 1}"
            need(loc == want, f"{name}: {part_name} links to {loc}, its part starts at {want}")
            r = int(loc.split("!A")[1])
            need(str(wb[PART_OF[part_name]].cell(r, 1).value).startswith(LOWER_PART[part_name]),
                 f"{name}: {loc} is not the title of {part_name}")
        for t in wb.sheetnames:
            need(any(loc == f"'{t}'!A1" for loc in links.values()), f"{name}: no link to the top of {t}")
        top = cv["H7"]
        need(top.hyperlink is not None and top.hyperlink.location == f"'Cover'!D{b.guide_rows[0]}"
             and f"{len(wb.sheetnames)} sheets" in str(top.value), f"{name}: the way in at H7 reads {top.value!r}, "
             f"links to {top.hyperlink.location if top.hyperlink else None}")
        need(top.font.u == "single" and cv.cell(b.guide_rows[0] + 4, 4).font.u == "single",
             f"{name}: the links are not underlined after styling")
        last = int(re.search(r"(\d+)$", cv.print_area.replace("$", "")).group(1))
        need(last < b.guide_rows[0], f"{name}: the Cover prints down to row {last}, the guide starts at row "
             f"{b.guide_rows[0]}")
        said.append(f"{name} {len(links)} links over {len(wb.sheetnames)} sheets")
    return "; ".join(said) + "; each part below another links to its own title row; the printed Cover stops above"


@case("credit_without_operating_income", "11", "v2.3 (Deere live, December 14): an income statement with no "
      "operating income line still has its credit measured: the credit part takes pretax income plus the interest "
      "expense, says so in its label, and rates leverage and cover instead of leaving them unmeasured")
def credit_without_operating_income(S):
    import openpyxl
    from openpyxl.utils import get_column_letter as L
    import build_workbook as B
    d = os.path.join(S.tmp, "credit_no_oi")
    os.makedirs(d, exist_ok=True)
    m = _gd_model(S)
    gone = [ln.pop("role") for ln in m["income_statement"]["lines"] if ln.get("role") == "operating_income"]
    need(gone, "the GD example has no operating income line to take away")
    b = B.Builder(m)
    out = os.path.join(d, "GD.xlsx")
    b.build(out)
    cr = part(openpyxl.load_workbook(out), "Credit and Liquidity")
    rows = {str(cr.cell(r, 1).value): r for r in range(cr.first, cr.max_row + 1) if cr.cell(r, 1).value}
    lab = next((k for k in rows if k.startswith("Operating income: pretax income plus interest expense")), None)
    need(lab, f"no fallback operating income row: {list(rows)[:12]}")
    pre = next(ln["name"] for ln in m["income_statement"]["lines"] if ln.get("role") == "pretax_income")
    col = L(b.hcols[-1])
    f = str(cr.cell(rows[lab], b.hcols[-1]).value)
    need(f.startswith(f"='Income Statement'!{col}{b.rows['IS'][pre]}+ABS(N("), f"fallback formula {f}")
    for want in ("Net debt / EBITDA", "Interest cover (operating income / interest expense)",
                 "Credit risk band (the worse of the two)"):
        need(want in rows, f"no `{want}` row once operating income is derived")
    return f"no operating income line: `{lab[:60]}...` = {f[:60]}; leverage, cover and the band are measured"


@case("property_depreciation_drafted", "11", "v2.3 (Adobe and Deere live, December 14): the draft records property "
      "depreciation beside a depreciation line that also holds acquired-intangible amortization or the depreciation "
      "of equipment leased to customers, from the 10-K tags; Returns and the earnings quality scan then set capital "
      "spending against it; a company whose filings split nothing out keeps the depreciation line")
def property_depreciation_drafted(S):
    import openpyxl
    import build_workbook as B
    said = []
    for t, want in (("ADBE", True), ("CAT", True), ("KO", False), ("COST", False)):
        dr = load_yaml(os.path.join(S.demo(t), "model.draft.yaml"))
        dep = next(ln for ln in dr["schedules"]["lines"] if ln.get("role") == "depreciation")
        pd_ = dep.get("property_depreciation")
        need(bool(pd_) == want, f"{t}: property depreciation {'missing' if want else 'written'}: {pd_}")
        if not pd_:
            said.append(f"{t} none")
            continue
        hist = [abs(v) for v in dep["history"]]
        need(pd_["of"] == hist and len(pd_["history"]) == len(hist) and pd_.get("source")
             and "amortization of acquired intangibles" in pd_["basis"], f"{t}: {pd_}")
        need(all(0 < p_ < h for p_, h in zip(pd_["history"][-3:], hist[-3:])), f"{t}: property depreciation "
             f"{pd_['history']} is not below the line {hist}")
        b = B.Builder(S.model(t))
        out = os.path.join(S.tmp, f"pdep_{t}.xlsx")
        b.build(out)
        wb = openpyxl.load_workbook(out)
        rt, eq = part(wb, "Returns"), part(wb, "Earnings Quality")
        rl = [str(rt.cell(r, 1).value) for r in range(rt.first, rt.max_row + 1)]
        el = [str(eq.cell(r, 1).value) for r in range(eq.first, eq.max_row + 1)]
        need(any(x.startswith("Capital spending / property depreciation") for x in rl), f"{t}: Returns still sets "
             "capital spending against all depreciation")
        need(any(x.startswith("Property depreciation (history: ") for x in el)
             and any(x.startswith("Capital spending / property depreciation") for x in el), f"{t}: Earnings Quality "
             "does not show property depreciation")
        scan = str(eq.cell(b.eq_scan["rows"]["capdep"], 1).value)
        need("property depreciation" in scan, f"{t}: scan row reads {scan!r}")
        said.append(f"{t} {pd_['history'][-1]:,.0f} of {hist[-1]:,.0f}")
    m = S.model("ADBE")                                       # a run that retypes the history makes it stale
    dep = next(ln for ln in m["schedules"]["lines"] if ln.get("role") == "depreciation")
    dep["history"] = [v * 1.01 if isinstance(v, (int, float)) else v for v in dep["history"]]
    b = B.Builder(m)
    out = os.path.join(S.tmp, "pdep_stale.xlsx")
    b.build(out)
    scan = str(part(openpyxl.load_workbook(out), "Earnings Quality").cell(b.eq_scan["rows"]["capdep"], 1).value)
    need("property" not in scan, f"a stale property depreciation is still read: {scan!r}")
    return "; ".join(said) + "; a retyped depreciation history drops it"


@case("thin_equity_reads_na", "11", "v2.3 (McDonald's live, December 14: return on equity of 2,900%): return on "
      "equity and the leverage in its split read n/a when equity is negative at either end of the year or assets "
      "are more than ten times equity, and a ratio otherwise; checked by recalculating the formulas", recalc=True)
def thin_equity_reads_na(S):
    import openpyxl
    import analysis as A
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "thin_equity")
    os.makedirs(d, exist_ok=True)
    b = B.Builder(_gd_model(S))
    out = os.path.join(d, "GD.xlsx")
    b.build(out)
    wb = openpyxl.load_workbook(out)
    rt = part(wb, "Returns")
    R = b.rows["Returns"]
    eq_row, roe, lev, assets_row, ni_row = R["equity"], R["roe"], R["dp_lev"], R["assets"], R["ni"]
    cols = b.fcols
    typed = [-500.0, 200.0, 300.0, 30000.0, 32000.0, 34000.0][:len(cols)]
    for c, v in zip(cols, typed):
        rt.cell(eq_row, c).value = v
    wb.save(out)
    V.recalc(out)
    wv = openpyxl.load_workbook(out, data_only=True)
    rv = part(wv, "Returns")
    said = []
    for i, c in enumerate(cols):
        e1, e0 = rv.cell(eq_row, c).value, rv.cell(eq_row, c - 1).value
        a1, a0 = rv.cell(assets_row, c).value, rv.cell(assets_row, c - 1).value
        ae, aa = (e1 + e0) / 2, (a1 + a0) / 2
        ok = e1 > 0 and e0 > 0 and aa <= A.LEV_MAX * ae
        got, got_l = rv.cell(roe, c).value, rv.cell(lev, c).value
        if ok:
            need(isinstance(got, float) and abs(got - rv.cell(ni_row, c).value / ae) < 1e-9
                 and abs(got_l - aa / ae) < 1e-9, f"year {i + 1}: equity {e0} to {e1}, assets {aa:.0f}: return on "
                 f"equity {got}, leverage {got_l}")
        else:
            need(got == "n/a" and got_l == "n/a", f"year {i + 1}: equity {e0} to {e1}, average assets {aa:.0f}: "
                 f"return on equity {got!r} and leverage {got_l!r}, n/a expected")
        said.append("n/a" if not ok else f"{got:.1%}")
    need(said[:3] == ["n/a"] * 3 and "n/a" not in said[3:], f"the typed years were meant to give three n/a: {said}")
    return "return on equity by forecast year with equity typed thin or negative: " + ", ".join(said)


def _gd_contra_treasury(S):
    """The GD example with treasury stock shown as Philip Morris shows it: a positive line subtracted inside the
    equity total (the draft marks such a line contra, so it reaches the model as kind asset)."""
    m = _gd_model(S)
    bs = m["balance_sheet"]["lines"]
    tr = next(ln for ln in bs if ln.get("role") == "treasury_stock")
    tr.update(kind="asset", name="Less: cost of repurchased stock",
              history=[abs(v) for v in tr["history"]])
    tot = next(ln for ln in bs if "Treasury stock" in (ln.get("sum") or []))
    tot["formula"] = " + ".join("{%s}" % n for n in tot.pop("sum") if n != "Treasury stock") + \
        " - {Less: cost of repurchased stock}"
    return m


@case("treasury_shown_positive", "12", "v2.4 (Philip Morris live, December 14: return on equity of 46% on negative "
      "book equity): a company that shows treasury stock as a positive line subtracted inside its equity total keeps "
      "it that way (Sravan: \"do as the company did in previous years\"): buybacks add to the line, the balance sheet, "
      "the value and the equity total equal those of the same company with a negative treasury line, and Returns "
      "reads the company's own equity total; checked by recalculating both workbooks", recalc=True)
def treasury_shown_positive(S):
    import openpyxl
    from openpyxl.utils import get_column_letter as L_
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "treasury_positive")
    os.makedirs(d, exist_ok=True)
    vals = {}
    for tag, m in (("plain", _gd_model(S)), ("contra", _gd_contra_treasury(S))):
        b = B.Builder(m)
        out = os.path.join(d, f"GD_{tag}.xlsx")
        b.build(out)
        if tag == "contra":
            f = str(b.ws["Eq"].cell(b.rows["Eq"]["Treasury stock"], b.fcols[0]).value)
            need(f"+{L_(b.fcols[0])}{b.rows['Eq']['Repurchase value']}" in f,
                 f"buybacks do not add to a positive treasury line: {f}")
            need(str(b.ws["Eq"].cell(b.rows["Eq"]["Treasury stock"], 1).value).startswith("Treasury stock (shown "
                 "positive"), "the Changes in Equity label does not say the line is shown positive")
        V.recalc(out)
        wv = openpyxl.load_workbook(out, data_only=True)
        tot = b.rows["BS"]["Total shareholders' equity"]
        rt = part(wv, "Returns")
        cols = b.hcols[-1:] + b.fcols
        vals[tag] = {"equity": [wv[B.TITLES["BS"]].cell(tot, c).value for c in cols],
                     "returns": [rt.cell(b.rows["Returns"]["equity"], c).value for c in cols],
                     "roe": [rt.cell(b.rows["Returns"]["roe"], c).value for c in b.fcols],
                     "vps": wv["DCF"].cell(b.rows["DCF"]["Value per share"], 2).value,
                     "tle": [wv[B.TITLES["BS"]].cell(b.rows["BS"]["Total liabilities and shareholders' equity"], c).value
                             for c in cols],
                     "ta": [wv[B.TITLES["BS"]].cell(b.rows["BS"]["Total assets"], c).value for c in cols]}
    p, c_ = vals["plain"], vals["contra"]
    need(all(abs(a - t) < 0.5 for a, t in zip(c_["ta"], c_["tle"])), f"the balance sheet does not balance: "
         f"{c_['ta']} vs {c_['tle']}")
    need(all(abs(a - b_) < 0.01 for a, b_ in zip(p["equity"], c_["equity"])), f"equity totals differ: {p['equity']} "
         f"vs {c_['equity']}")
    need(abs(p["vps"] - c_["vps"]) < 1e-6, f"value per share {p['vps']} vs {c_['vps']}")
    need(all(abs(a - b_) < 0.01 for a, b_ in zip(c_["returns"], c_["equity"])), f"Returns equity {c_['returns']} is "
         f"not the balance sheet total {c_['equity']}")
    need(all(abs(a - b_) < 1e-9 for a, b_ in zip(p["roe"], c_["roe"])), f"return on equity {p['roe']} vs {c_['roe']}")
    return (f"equity {c_['equity'][0]:,.0f} to {c_['equity'][-1]:,.0f} in both layouts; value per share "
            f"{c_['vps']:,.2f} in both; return on equity {c_['roe'][0]:.1%} in both; the balance sheet balances")


@case("ebitda_from_reported_cash_flow", "12", "v2.4 (outside review of the v2.3 runs; Sravan: \"do as the company "
      "did in previous 10ks\"): EBITDA in the reported years adds the depreciation and amortization of the 10-K's own "
      "cash flow statement; the forecast adds the model's depreciation lines and says how much of the reported "
      "add-back they cover; a model with no depreciation line shows a forecast EBITDA of n/a, never operating income "
      "under the EBITDA name, and its leverage band still reads the reported year")
def ebitda_from_reported_cash_flow(S):
    import openpyxl
    from openpyxl.utils import get_column_letter as L_
    import build_workbook as B
    import risk
    d = os.path.join(S.tmp, "ebitda_reported")
    os.makedirs(d, exist_ok=True)
    said = []
    for tag in ("model lines", "no model line"):
        b = B.Builder(_gd_model(S))
        out = os.path.join(d, f"GD_{tag.replace(' ', '_')}.xlsx")
        if tag == "no model line":
            with patched(risk, da_rows=lambda b_: ([], [])):
                b.build(out)
        else:
            b.build(out)
        cr = part(openpyxl.load_workbook(out), "Credit and Liquidity")
        R = b.rows["Credit"]
        need("da" in R and "ebitda" in R, f"{tag}: no D&A or EBITDA row: {list(R)}")
        h, f0 = str(cr.cell(R["da"], b.last_h).value), str(cr.cell(R["da"], b.fcols[0]).value)
        rows = [b.rows["RCF"][n] for n in ("Depreciation of PP&E", "Amortization of intangibles and finance lease "
                                                                    "assets")]
        need(all(f"'Reported Cash Flow'!{L_(b.last_h)}{r_}" in h for r_ in rows), f"{tag}: reported-year D&A {h}")
        e = str(cr.cell(R["ebitda"], b.fcols[0]).value)
        need("EBITDA" in str(cr.cell(R["ebitda"], 1).value) and "operating income is shown" not in
             str(cr.cell(R["ebitda"], 1).value), f"{tag}: label {cr.cell(R['ebitda'], 1).value}")
        if tag == "model lines":
            need(f0.startswith("='Schedules'!"), f"forecast D&A {f0}")
            need("da_cover" in R, "no row saying how much of the reported add-back the model's lines cover")
            said.append(f"reported years from {len(rows)} cash flow lines, forecast from Schedules")
        else:
            need(f0 == "n/a" and str(cr.cell(R["da"], 1).value).count("forecast: n/a"), f"forecast D&A {f0}")
            band = str(cr.cell(R["lev_band"], b.last_h).value)
            need(f"NOT(ISNUMBER({L_(b.last_h)}{R['ebitda']}))" in band, f"band {band}")
            said.append("no model line: forecast EBITDA n/a, the reported year still rated")
        need(e.startswith("=IF(ISNUMBER("), f"{tag}: forecast EBITDA {e}")
    return "; ".join(said)


@case("credit_ratios_without_depreciation", "12", "v2.4.1 (Stryker and Philip Morris live, December 15: with no "
      "depreciation line on Schedules the forecast EBITDA reads n/a, and EBITDA / interest expense showed #VALUE! on "
      "the Credit sheet, so the checker blocked both runs until they built a PP&E schedule): every credit ratio reads "
      "n/a where either side is not a number; the reported years keep their figures; checked by recalculating",
      recalc=True)
def credit_ratios_without_depreciation(S):
    import openpyxl
    import build_workbook as B
    import risk
    import verify_model as V
    d = os.path.join(S.tmp, "credit_no_da")
    os.makedirs(d, exist_ok=True)
    b = B.Builder(_gd_model(S))
    out = os.path.join(d, "GD.xlsx")
    with patched(risk, da_rows=lambda b_: ([], [])):
        b.build(out)
    V.recalc(out)
    wv = openpyxl.load_workbook(out, data_only=True)
    cr = part(wv, "Credit and Liquidity")
    R = b.rows["Credit"]
    errs = [c.coordinate for row in cr.iter_rows() for c in row
            if isinstance(c.value, str) and re.fullmatch(r"#[A-Z/0!?]+[!?]?", c.value)]
    need(not errs, f"error values on the credit part: {errs[:8]}")
    need(all(cr.cell(R["ebitda"], c).value == "n/a" for c in b.fcols), "forecast EBITDA should read n/a")
    for key in ("debt_ebitda", "nd_ebitda", "ebitda_cover"):
        f_ = [cr.cell(R[key], c).value for c in b.fcols]
        need(all(v == "n/a" for v in f_), f"{key} forecast {f_}")
    # the reported years keep EBITDA from the 10-K's own add-back, so the leverage ratios stay measured there
    # (GD's history carries interest net, so its EBITDA / interest reads n/a in those years by design)
    for key in ("debt_ebitda", "nd_ebitda"):
        h_ = cr.cell(R[key], b.last_h).value
        need(isinstance(h_, (int, float)), f"{key} in {b.hist[-1]} {h_!r}: the reported year has EBITDA")
    return f"no error value; forecast EBITDA ratios n/a; {b.hist[-1]} net debt / EBITDA " \
           f"{cr.cell(R['nd_ebitda'], b.last_h).value:.2f}x"


@case("cover_dividend_every_payer", "12", "v2.4 (Stryker live, December 14: a dividend payer's Cover showed no "
      "dividend and no yield) and v2.5.1 (Stryker, December 15: three runs passed with $3.52 or $3.60 a year when "
      "$0.92 a quarter had been declared a week before): with no dividend given the Cover shows the last reported "
      "year's dividend per share and a live yield, and the checker stops the model until the newest declaration is "
      "given; the example's declaration passes and fills the Cover by itself; a market data page, a year-old "
      "declaration and an indicated dividend that is not the declaration times the payments each stop it; a "
      "company that pays nothing is asked for nothing")
def cover_dividend_every_payer(S):
    import openpyxl
    from openpyxl.utils import get_column_letter as L_
    import build_workbook as B
    name = "Cover dividend is the latest declaration"
    d = os.path.join(S.tmp, "cover_dividend")
    os.makedirs(d, exist_ok=True)

    def cover(m, tag):
        b = B.Builder(m)
        out = os.path.join(d, f"GD_{tag}.xlsx")
        b.build(out)
        cv = openpyxl.load_workbook(out)["Cover"]
        rows = {str(cv.cell(r, B.COVER_LABEL).value): r for r in range(1, 60) if cv.cell(r, B.COVER_LABEL).value}
        return b, cv.cell(rows["Indicated Annual Dividend"], B.COVER_VALUE).value, \
            str(cv.cell(rows["Dividend Yield"], B.COVER_VALUE).value), rows

    def check(m):
        got = [i for i in items(S.static(m)) if i["check"] == name]
        need(len(got) == 1, f"one '{name}' line expected: {got}")
        return got[0]

    m = _gd_model(S)
    for k in ("indicated_annual_dividend", "dividend_source", "dividend_declaration"):
        m["cover"].pop(k, None)
    b, dv, yv, rows = cover(m, "none")
    want = f"='Changes in Equity'!{L_(b.last_h)}{b.rows['Eq']['Dividend per share']}"
    need(str(dv) == want, f"Cover dividend {dv}, expected {want}")
    need(yv.startswith("=") and str(rows["Indicated Annual Dividend"]) in yv, f"yield is not live: {yv}")
    need(b.cover_dividend == "last reported", b.cover_dividend)
    it = check(m)
    need(it["level"] == "FAIL" and "no complete dividend declaration" in it["detail"], f"no stop: {it}")
    ok = check(_gd_model(S))
    need(ok["level"] == "PASS" and "1.59 x 4 = 6.36" in ok["detail"], f"the example's declaration: {ok}")
    m1 = _gd_model(S)
    m1["cover"].pop("indicated_annual_dividend")
    m1["cover"].pop("dividend_source")
    b1, dv1, _, _ = cover(m1, "declared")
    need(dv1 == 6.36 and b1.cover_dividend == "given", f"the declaration alone fills the Cover: {dv1}")
    need(check(m1)["level"] == "PASS", f"declaration alone: {check(m1)}")
    faults = []
    for what, edit, text in (
            ("market data page", lambda x: x["sources"].append({"id": "S99", "title": "quote page", "date": "2026-12-02",
                                                                "url": "https://finance.yahoo.com/quote/GD/"})
             or x["cover"]["dividend_declaration"].update(source="S99"), "is not a primary source"),
            ("year-old declaration", lambda x: x["cover"]["dividend_declaration"].update(declared="2025-12-03"),
             "days before the valuation date"),
            ("indicated not 4 x the declaration", lambda x: x["cover"].update(indicated_annual_dividend=6.00),
             "is not 1.59 x 4"),
            ("declared after the valuation date", lambda x: x["cover"]["dividend_declaration"].update(
                declared="2026-12-20"), "after the valuation date")):
        mm = _gd_model(S)
        edit(mm)
        it = check(mm)
        need(it["level"] == "FAIL" and text in it["detail"], f"{what}: {it}")
        faults.append(what)
    # the company's own site, a newswire and the SEC are primary; data pages are not
    import rules
    for url, nm, tk, want_ in (("https://investors.stryker.com/press-releases/x", "Stryker Corporation", "SYK", True),
                               ("https://www.pmi.com/investor-relations/x", "Philip Morris International Inc.", "PM",
                                True),
                               ("https://www.businesswire.com/news/home/x", "Stryker Corporation", "SYK", True),
                               ("https://www.sec.gov/Archives/edgar/data/x", "Stryker Corporation", "SYK", True),
                               ("https://finviz.com/news/x", "Stryker Corporation", "SYK", False),
                               ("https://www.investors.com/news/x", "Stryker Corporation", "SYK", False),
                               ("https://www.nasdaq.com/press-release/x", "General Dynamics Corporation", "GD", False)):
        need(rules.primary_host(url, nm, tk) == want_, f"primary_host({url}) should be {want_}")
    m3 = _gd_model(S)
    for k in ("indicated_annual_dividend", "dividend_declaration"):
        m3["cover"].pop(k)
    m3["equity"]["last_dividend_per_share"] = 0.0
    it = check(m3)
    need(it["level"] == "PASS" and "not a dividend payer" in it["detail"], f"a company that pays nothing: {it}")
    return (f"no dividend: Cover shows {str(dv)[1:]} with a live yield and the checker stops the model; the example's "
            f"$1.59 declaration passes and fills the Cover alone; stopped: {', '.join(faults)}; 7 hosts sorted "
            f"primary or not; a non-payer is asked for nothing")


@case("debt_ladder_complete", "12", "v2.4 (outside review of the v2.3 runs: a ladder without its 2031-35 and "
      "2036-40 buckets): the typed maturity ladder is checked: a skipped year, buckets that miss the note's own total, "
      "a ladder far from the balance sheet's debt and a missing principal-or-carrying basis each draw a warning; the "
      "example's ladder passes; the Credit sheet sets the ladder against the note's total and says its basis; "
      "`total` and `basis` are checked for format")
def debt_ladder_complete(S):
    import openpyxl
    import build_workbook as B
    import risk
    m = _gd_model(S)
    probs, said = risk.ladder_problems(m)
    need(not probs and "no year skipped" in said and "basis principal" in said, f"the example: {probs} / {said}")
    dm = m["risk"]["debt_maturities"]
    out = []
    for what, edit, want in (
            ("a skipped year", lambda d: d["years"].pop("2028"), "skips 2028"),
            ("a short total", lambda d: d.update(total=sum(d["years"].values()) + 2000), "note's total is"),
            ("far from the balance sheet", lambda d: d["years"].pop("thereafter"), "of the balance sheet's debt"),
            ("no basis", lambda d: d.pop("basis"), "principal or carrying")):
        m2 = copy.deepcopy(m)
        edit(m2["risk"]["debt_maturities"])
        p2, _ = risk.ladder_problems(m2)
        need(any(want in x for x in p2), f"{what}: {p2}")
        rep = S.static(m2)
        import verify_model as V
        V.risk_section_check(m2, rep, S.tmp, full=False)
        w = [i for i in items(rep, "WARN") if i["check"] == "Debt maturity ladder is complete"]
        need(w and want in w[0]["detail"], f"{what}: the checker says {w}")
        out.append(what)
    m3 = copy.deepcopy(m)
    m3["risk"]["debt_maturities"].update(total="8,074", basis="face")
    hard, _ = risk.problems(m3)
    need(sum("debt_maturities.total" in h or "debt_maturities.basis" in h for h in hard) == 2, f"format: {hard}")
    m4 = copy.deepcopy(m)
    m4["risk"]["debt_maturities"]["total"] = sum(dm["years"].values())
    b = B.Builder(m4)
    f = os.path.join(S.tmp, "ladder.xlsx")
    b.build(f)
    cr = part(openpyxl.load_workbook(f), "Credit and Liquidity")
    text = [str(cr.cell(r, 1).value) for r in range(cr.first, cr.max_row + 1)]
    need(any(t.startswith("Ladder total / the debt note's own total") for t in text), "no row against the note total")
    need(any("The ladder is principal as the note gives it" in t for t in text), "the basis is not said")
    return "the example passes; warned: " + ", ".join(out) + "; format faults stop the compile; the sheet shows the " \
        "note's total and the basis"


@case("ladder_against_tagged_maturities", "13", "v2.5 (outside review of the v2.4 runs: Philip Morris's ladder added "
      "up to 45,793 against the 10-K's 49,005 and passed, because it was compared with a total the run typed): when "
      "the pull's facts carry the 10-K's tagged maturities, the ladder is checked against them, year by year for the "
      "next five years and in total; a missing bucket warns even when the run's own total agrees with its ladder; "
      "without tags the ladder is still set against the balance sheet's debt, also when the run gives a total; "
      "Costco's real tags read 6,175")
def ladder_against_tagged_maturities(S):
    import risk
    import verify_model as V
    with open(os.path.join(S.skill, "data", "demo", "COST", "facts.json"), encoding="utf-8") as fh:
        tags = risk.tagged_maturities(json.load(fh), "2026")
    need(tags and tags["total"] == 6175 and tags["years"]["2027"] == 2250,
         f"Costco's tagged maturities: {tags}")
    m = _gd_model(S)
    dm = m["risk"]["debt_maturities"]
    yrs = dict(dm["years"])
    after = yrs.pop("thereafter")
    facts = {t: {"2025": {"val": v * 1e6}} for t, v in zip(risk.MATURITY_TAGS, yrs.values())}
    facts[risk.MATURITY_AFTER] = {"2025": {"val": after * 1e6}}
    d = os.path.join(S.tmp, "tagged")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "facts.json"), "w", encoding="utf-8") as fh:
        json.dump(facts, fh)
    said = []
    for what, edit, want in (
            ("the example as tagged", lambda x: None, None),
            ("a missing bucket, with the run's own total agreeing", lambda x: (x["years"].pop("thereafter"),
                                                                             x.update(total=sum(x["years"].values()))),
             "tagged maturities add up to"),
            ("a year typed wrong", lambda x: x["years"].update({"2027": 1500}), "2027: ladder 1,500, tagged 1,257")):
        m2 = copy.deepcopy(m)
        edit(m2["risk"]["debt_maturities"])
        rep = S.static(m2)
        V.risk_section_check(m2, rep, d, full=False)
        it = [i for i in items(rep) if i["check"] == "Debt maturity ladder is complete"]
        need(it, f"{what}: no ladder item")
        if want is None:
            need(it[0]["level"] == "PASS" and "tagged maturities 8,074" in it[0]["detail"], f"{what}: {it[0]}")
        else:
            need(it[0]["level"] == "WARN" and want in it[0]["detail"], f"{what}: {it[0]}")
        said.append(f"{what}: {it[0]['level']}")
    m3 = copy.deepcopy(m)                        # no tags: the balance sheet is checked even beside a typed total
    m3["risk"]["debt_maturities"]["years"].pop("thereafter")
    m3["risk"]["debt_maturities"]["total"] = sum(m3["risk"]["debt_maturities"]["years"].values())
    p3, _ = risk.ladder_problems(m3)
    need(any("of the balance sheet's debt" in x for x in p3), f"no tags, own total: {p3}")
    return "; ".join(said) + "; without tags, a typed total no longer hides a ladder 47% of the balance sheet's debt"


@case("assumptions_that_move_nothing", "13", "v2.5 (outside review of the v2.4 runs: Philip Morris's capex assumption "
      "moved from 3.4% to 4.4% of revenue and the value did not move): the checker traces every cell the value per "
      "share reads; a forecast assumption it never reaches draws a warning naming it, unless the line says "
      "`reference: true`; cost lines that only split operating income built on the Revenue sheet, and diluted "
      "shares, are listed as display by design; the GD example passes")
def assumptions_that_move_nothing(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    said = []
    for what in ("example", "idle capex", "marked reference"):
        m = _gd_model(S)
        if what != "example":
            for ln in m["balance_sheet"]["lines"]:
                if ln["name"].startswith("Property"):
                    ln["forecast"] = "{prev}"
                    ln.pop("cf_split", None)
        if what == "marked reference":
            for ln in m["schedules"]["lines"]:
                if ln.get("param"):
                    ln["reference"] = True
        b = B.Builder(m)
        out = os.path.join(S.tmp, f"value_path_{what.replace(' ', '_')}.xlsx")
        b.build(out)
        rep = V.Report("model.yaml", out)
        V.value_path_check(b, openpyxl.load_workbook(out), rep)
        it = items(rep, None, "Every assumption moves the value")[0]
        if what == "idle capex":
            need(it["level"] == "WARN" and "Schedules / Capital expenditures" in it["detail"], f"{what}: {it}")
        else:
            need(it["level"] == "PASS", f"{what}: {it}")
            need("display only by design" in it["detail"], f"{what}: {it['detail']}")
        if what == "marked reference":
            need("kept for reference" in it["detail"] and "Capital expenditures" in it["detail"], it["detail"])
        said.append(f"{what}: {it['level']}")
    return "; ".join(said)


@case("rationale_matches_cover", "13", "v2.5 (outside review of the v2.4 runs: Stryker's rationale said \"the base "
      "case sits modestly above the current price\" with the price 20% above the top of the value range, and quoted "
      "costs of equity of 9.6% and 8.2% for a model at 9.12% and 7.89%): a sentence that puts the value or the "
      "target on the wrong side of the price, or a cost of equity the model does not have, blocks the run; the price's "
      "implied rate, the bull case and a figure inside the analysts' range are left alone")
def rationale_matches_cover(S):
    import verify_model as V
    syk = ("Stryker is a high-quality medtech compounder, but the base case sits modestly above the current price "
           "only if margins expand. With a cost of equity near 9.6% the stock does not clear its hurdle; at today's "
           "premium (Ke ~8.2%) it still falls short.")
    fair = ("The price of 292.94 sits 20% above the top of the value range, so the stock does not earn its 9.12% "
            "cost of equity. The bull case value is above the price only with margin expansion, and the price "
            "implies a cost of equity of 6.9%.")
    said = []
    for what, text, n_bad in (("Stryker's words", syk, 3), ("words from the Cover", fair, 0)):
        rep = V.Report("model.yaml", "model.xlsx")
        V.rationale_check(rep, {"cover": {"rating_rationale": text}}, 0.0912, 0.0789, [0.0935, 0.0874],
                          (None, None), 190.99, 197.15, 292.94)
        it = items(rep, None, "Rationale agrees with the Cover")[0]
        if n_bad:
            need(it["level"] == "FAIL" and "9.6%" in it["detail"] and "8.2%" in it["detail"]
                 and "above the price" in it["detail"], f"{what}: {it}")
        else:
            need(it["level"] == "PASS", f"{what}: {it}")
        said.append(f"{what}: {it['level']}")
    rep = V.Report("model.yaml", "model.xlsx")         # an analysts' figure inside their range is not the model's
    V.rationale_check(rep, {"cover": {"rating_rationale": "Analysts put the cost of equity near 8.2%."}}, 0.0912,
                      0.0789, [], (0.080, 0.093), 190.99, 197.15, 292.94)
    need(items(rep, "PASS", "Rationale agrees"), "an analysts' figure was blocked")
    return "; ".join(said) + "; an analysts' 8.2% inside their range passes"


@case("no_asset_below_zero", "13", "v2.5 (outside review of the v2.4 runs: Stryker's bull case ran its intangible "
      "assets to about -52 by 2031): an asset line below zero in any forecast year blocks the run, in the base case "
      "and in every scenario run; the GD example has none; checked by recalculating", recalc=True)
def no_asset_below_zero(S):
    import build_workbook as B
    import verify_model as V
    m = _gd_plain(S)
    for ln in m["balance_sheet"]["lines"]:
        if ln["name"] == "Other assets":
            ln["param"]["base"] = [0.059, 0.03, 0.0, -0.01, -0.02, -0.03]
    d = os.path.join(S.tmp, "neg_asset")
    os.makedirs(d, exist_ok=True)
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    dump_yaml(m, model)
    rc, o = S.py("verify_model.py", model, out, "--no-scenarios")
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    it = items(rep, None, "No asset below zero")
    need(it and it[0]["level"] == "FAIL" and "Other assets" in it[0]["detail"], f"the checker says {it}")
    need(rc != 0, "the run was not blocked")
    b = B.Builder(_gd_plain(S))
    base = os.path.join(d, "GD plain.xlsx")
    b.build(base)
    V.recalc(base)
    none = V.negative_assets(b, V.Values(b, base))
    need(not none, f"the GD example: {none}")
    return f"blocked: {it[0]['detail'][:120]}; the GD example has none"


@case("risk_summary_valuation_words", "12", "v2.4 (outside review of the v2.3 runs: Union Pacific's figure read 82% "
      "while its words described a 45% fall): the Risk Summary's valuation figure is price / value - 1, and the words "
      "beside it say so and give the fall (or rise) to the value, both worked out from the same cells; checked by "
      "recalculating with the price above and below the value", recalc=True)
def risk_summary_valuation_words(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "valuation_words")
    os.makedirs(d, exist_ok=True)
    said = []
    for tag, price in (("above", 600.0), ("below", 300.0)):
        m = _gd_model(S)
        m["cost_of_equity"]["current_price"] = price
        b = B.Builder(m)
        out = os.path.join(d, f"GD_{tag}.xlsx")
        b.build(out)
        V.recalc(out)
        wv = openpyxl.load_workbook(out, data_only=True)
        rs = wv[B.TITLES["RSum"]]
        r = b.risk_areas["valuation"]
        fig, words = rs.cell(r, 6).value, str(rs.cell(r, 8).value)
        vps = wv["DCF"].cell(b.rows["DCF"]["Value per share"], 2).value
        px = wv["DCF"].cell(b.rows["DCF"]["Current price"], 2).value
        need(abs(fig - (px / vps - 1)) < 1e-9, f"{tag}: figure {fig} vs {px}/{vps}-1")
        if px >= vps:
            want = f"The price is {px / vps - 1:.0%} above the model's value; it would have to fall {1 - vps / px:.0%}"
        else:
            want = f"The price is {1 - px / vps:.0%} below the model's value; it would have to rise {vps / px - 1:.0%}"
        need(words.startswith(want), f"{tag}: words {words!r}, expected to start {want!r}")
        said.append(words.split(";")[0] + ";" + words.split(";")[1].split(" to reach")[0])
    return " / ".join(said)


@case("rating_reads_cost_of_equity_used", "12", "v2.5 (Sravan, Dec 15: \"its only a buy if the 12 month price "
      "valaution or appreciation is greater than ke we used\"): the Cover rating has two labels only: BUY when the "
      "12-month appreciation plus the dividend yield reaches the cost of equity the model uses, otherwise DO NOT BUY; "
      "a stock that clears only at today's market premium reads DO NOT BUY (v1.14 called it BUY ONLY AT TODAY'S "
      "PREMIUM), and the figures at today's premium stay on the Cover for information; checked by recalculating at "
      "two prices", recalc=True)
def rating_reads_cost_of_equity_used(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "rating_rule")
    os.makedirs(d, exist_ok=True)
    said = []
    for tag, price, want in (("only today's premium clears", 392.0, "DO NOT BUY"), ("both clear", 350.0, "BUY")):
        m = _gd_model(S)
        m["cost_of_equity"]["current_price"] = price
        m["cost_of_equity"]["erp_today"] = {"value": 0.0462, "asof": "2026-12-01", "source": "S1"}
        b = B.Builder(m)
        out = os.path.join(d, f"GD_{price:.0f}.xlsx")
        b.build(out)
        V.recalc(out)
        cv = openpyxl.load_workbook(out, data_only=True)["Cover"]
        rows = {str(cv.cell(i, B.COVER_LABEL).value): i for i in range(1, 60) if cv.cell(i, B.COVER_LABEL).value}
        val = lambda lab: cv.cell(rows[lab], B.COVER_VALUE).value      # noqa: E731
        tva, ke = val("Total Valuation Appreciation"), val("Cost of Equity")
        tva_t, ke_t = val("Total Valuation Appreciation (today's premium)"), val("Cost of Equity (today's premium)")
        rating = val("Rating:")
        need(all(isinstance(x, (int, float)) for x in (tva, ke, tva_t, ke_t)), f"{tag}: Cover figures {tva, ke, tva_t, ke_t}")
        need(tva_t >= ke_t, f"{tag}: the test price should clear at today's premium ({tva_t:.2%} vs {ke_t:.2%})")
        need((tva >= ke) == (want == "BUY"), f"{tag}: the test price does not set up the case ({tva:.2%} vs {ke:.2%})")
        need(rating == want, f"{tag}: rating {rating!r}, expected {want} ({tva:.2%} vs {ke:.2%})")
        note = " ".join(str(cv.cell(i, B.COVER_LABEL).value or "") for i in range(1, 60))
        need("ONLY AT" not in note and "both ends" not in note, f"{tag}: the Cover still describes the old rule")
        said.append(f"price {price:.0f}: {tva:+.1%} vs {ke:.2%} used ({tva_t:+.1%} vs {ke_t:.2%} at today's "
                    f"premium) reads {rating}")
    return "; ".join(said)


@case("cover_price_sentence", "12", "v2.4 (outside review of the v2.3 runs: a Cover called a 286.60 price \"near\" "
      "a 205.59 high): the Investment Rationale opens with a sentence worked out from the Cover's own cells that says "
      "where the price sits: above the top of the value range, inside it or below the bottom, by how much; or against "
      "the 12-month value when there is no range; the run's own rationale follows unchanged; checked by "
      "recalculating at four prices", recalc=True)
def cover_price_sentence(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "price_sentence")
    os.makedirs(d, exist_ok=True)
    said = []
    for tag, price, ranged, want in (("above", 600.0, True, "above the top of the 12-month value range"),
                                     ("inside", 420.0, True, "is inside the 12-month value range"),
                                     ("below", 300.0, True, "below the bottom of the 12-month value range"),
                                     ("no range", 600.0, False, "above the 12-month valuation price")):
        m = _gd_model(S)
        m["cost_of_equity"]["current_price"] = price
        if ranged:
            m["cost_of_equity"]["erp_today"] = {"value": 0.0462, "asof": "2026-12-01", "source": "S1"}
        b = B.Builder(m)
        out = os.path.join(d, f"GD_{tag.replace(' ', '_')}.xlsx")
        b.build(out)
        V.recalc(out)
        wv = openpyxl.load_workbook(out, data_only=True)
        cv = wv["Cover"]
        r = b.rows["Cover"]["Where the price sits"]
        text = str(cv.cell(r, B.COVER_LABEL).value)
        need(want in text, f"{tag}: {text!r}")
        rows = {str(cv.cell(i, B.COVER_LABEL).value): i for i in range(1, 60) if cv.cell(i, B.COVER_LABEL).value}
        t12 = cv.cell(rows["12-month Valuation Price"], B.COVER_VALUE).value
        if ranged:
            th = cv.cell(rows["12-month Valuation Price (today's premium)"], B.COVER_VALUE).value
            lo, hi = min(t12, th), max(t12, th)
            gap = price / hi - 1 if price > hi else 1 - price / lo if price < lo else None
        else:
            gap = abs(price / t12 - 1)
        if gap is not None:
            need(f"{gap:.0%}" in text, f"{tag}: {text!r} does not give {gap:.0%}")
        need(cv.cell(r + 1, B.COVER_LABEL).value == m["cover"]["rating_rationale"], f"{tag}: rationale moved")
        said.append(text.replace("Where the price sits: ", ""))
    return " / ".join(said)


@case("register_cites_filings", "12", "v2.4 (outside review of the v2.3 runs: a risk cited Item 1A from a Surface "
      "Transportation Board schedule): a register risk that names a 10-K item must cite a 10-K or 10-Q among its "
      "sources; an earnings release, a rating page or a regulator's schedule draws a warning that names the risk and "
      "the source; the example's register passes")
def register_cites_filings(S):
    import risk
    import verify_model as V
    m = _gd_model(S)
    probs, n = risk.citation_problems(m)
    need(not probs and n >= 10, f"the example: {probs} ({n} checked)")
    said = [f"example: {n} risks name a 10-K item, all from filings"]
    for sid in ("S7", "S20", "S12"):          # an earnings release (exhibit), a rating page, FRED
        m2 = copy.deepcopy(m)
        m2["risk"]["register"][1]["source"] = sid
        p2, _ = risk.citation_problems(m2)
        need(len(p2) == 1 and "risk 2" in p2[0] and sid in p2[0], f"{sid}: {p2}")
        rep = S.static(m2)
        V.risk_section_check(m2, rep, S.tmp, full=False)
        w = [i for i in items(rep, "WARN") if i["check"] == "Register risks cite the filing they were read in"]
        need(w and sid in w[0]["detail"], f"{sid}: the checker says {w}")
        said.append(f"{sid} warned")
    m3 = copy.deepcopy(m)
    m3["risk"]["register"][1]["source"] = "S3, S20"            # a 10-Q beside a rating page is enough
    need(not risk.citation_problems(m3)[0], "a 10-Q among the sources was not accepted")
    return "; ".join(said) + "; a 10-Q among several sources passes"


@case("sp500_growth_one_source", "12", "v2.4 (Union Pacific, Stryker and Philip Morris live, December 14: 13% and "
      "20.2% S&P 500 growth on the same day from two publishers): every run reads S&P 500 growth from one series, "
      "the LSEG I/B/E/S long-term growth that Yardeni charts; FactSet or a bank's figure draws a warning that names "
      "the series, whatever the Ke weights; the cost of equity formula is untouched")
def sp500_growth_one_source(S):
    import verify_model as V
    said = []
    base = {"forward_pe": 22.1, "eps_growth": 0.202, "growth_basis": "lteg", "horizon": "5y",
            "growth_asof": "2026-12-11", "source": "S9"}
    for quote, ok in (("Yardeni Research: S&P 500 LTEG (LSEG I/B/E/S) 20.2%", True),
                      ("LSEG I/B/E/S long-term EPS growth for the S&P 500 is 20.2%", True),
                      ("FactSet: CY2027 S&P 500 EPS growth 13.0%", False),
                      ("Goldman Sachs expects S&P 500 EPS growth of 13%", False)):
        rep = V.Report("model.yaml", "model.xlsx")
        V.sp500_growth_source(dict(base, growth_quote=quote), rep)
        got = [i for i in rep.items if i["check"] == "S&P 500 growth comes from the one fixed source"]
        need(len(got) == 1 and (got[0]["level"] == "PASS") == ok, f"{quote!r}: {got}")
        if not ok:
            need("LTEG" in got[0]["detail"] and "Yardeni" in got[0]["detail"], f"warning does not name the series: "
                 f"{got[0]['detail']}")
        said.append(f"{quote.split(':')[0].split(' ')[0]} {'passes' if ok else 'warned'}")
    rep = V.Report("model.yaml", "model.xlsx")
    V.sp500_growth_source(dict(base, growth_quote="", growth_asof=""), rep)
    need(any(i["check"] == "S&P 500 growth is quoted and dated" and i["level"] != "PASS" for i in rep.items),
         "an undated, unquoted figure was not caught")
    m = _gd_model(S)
    k0 = copy.deepcopy(m["cost_of_equity"])
    need(not [i for i in items(S.static(m)) if "one fixed source" in i["check"]], "the GD replay (its own growth "
         "basis) is now checked against the fixed source")
    need(m["cost_of_equity"] == k0, "the cost of equity block changed")
    return "; ".join(said) + "; undated figure caught; GD replay untouched"


def _fillhex(cell):
    f = cell.fill
    return str(f.fgColor.rgb)[-6:].upper() if f is not None and f.fill_type and f.fgColor is not None \
        and isinstance(f.fgColor.rgb, str) else None


@case("brand_on_cover_only", "12", "v2.4 (look review, Sravan \"apply\": McDonald's and Adobe red matched the risk "
      "tabs, Deere's DO NOT BUY sat on its brand green): the brand colour is used on the Cover only; every other "
      "sheet's title bar and years row is the house navy, whatever the brand; the rating cell is coloured by the "
      "rating it shows (green, amber, red)")
def brand_on_cover_only(S):
    import openpyxl
    import build_workbook as B
    import house_style as H
    said = []
    for name, brand in (("red", "#E10E00"), ("green", "#367C2B")):
        m = _gd_model(S)
        m["brand"] = {"primary": brand, "secondary": "#FFDE00", "source": "test"}
        out = os.path.join(S.tmp, f"brand_{name}.xlsx")
        B.Builder(m).build(out)
        wb = openpyxl.load_workbook(out)
        navy = H.Palette(None).primary
        own = H.Palette(m["brand"]).primary
        bad = [ws.title for ws in wb.worksheets[1:] if _fillhex(ws["A1"]) != navy]
        need(not bad, f"{name} brand: title bars not navy on {bad}")
        years = [t for t in ("Income Statement", "Balance Sheet", "Revenue Model") if _fillhex(wb[t]["B3"]) != navy]
        need(not years, f"{name} brand: years row not navy on {years}")
        cover = wb["Cover"]
        brand_cells = [c.coordinate for row in cover.iter_rows() for c in row if _fillhex(c) == own]
        need(brand_cells, f"{name} brand: the Cover does not carry the brand colour")
        others = [f"{ws.title}!{c.coordinate}" for ws in wb.worksheets[1:] for row in ws.iter_rows() for c in row
                  if _fillhex(c) == own]
        need(not others, f"{name} brand: brand colour outside the Cover: {others[:5]}")
        rules_ = [r for rng in cover.conditional_formatting for r in rng.rules]
        fills = {str(r.dxf.fill.fgColor.rgb)[-6:].upper() for r in rules_ if r.dxf is not None and r.dxf.fill}
        need({B.RATING_FILL["buy"], B.RATING_FILL["sell"]} <= fills,
             f"{name} brand: rating cell colours {fills}")
        said.append(f"{name} brand on {len(brand_cells)} Cover cells only")
    return "; ".join(said) + "; title bars and years rows navy on 18 sheets; rating coloured buy/sell"


@case("panes_frozen_every_sheet", "12", "v2.4 (look review, Sravan \"apply\"): every sheet but the Cover keeps "
      "its title, years row and labels on screen while scrolling")
def panes_frozen_every_sheet(S):
    import openpyxl
    import build_workbook as B
    said = []
    for name, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        out = os.path.join(S.tmp, f"frozen_{name}.xlsx")
        B.Builder(m).build(out)
        wb = openpyxl.load_workbook(out)
        loose = [ws.title for ws in wb.worksheets if ws.title != "Cover" and not ws.freeze_panes]
        need(not loose, f"{name}: no frozen panes on {loose}")
        stat = [t for t in ("Income Statement", "Balance Sheet", "Changes in Equity") if wb[t].freeze_panes != "B4"]
        need(not stat, f"{name}: statements not frozen below the years and right of the labels: {stat}")
        said.append(f"{name} {len(wb.worksheets) - 1} sheets")
    return ", ".join(said) + " frozen"


@case("no_text_cut_off", "12", "v2.4 (look review, Sravan \"apply\": 111 to 138 cells of each live v2.2 workbook "
      "had text cut off by the cell beside it): labels and notes show in full or wrap; reasons sit in the last "
      "column and read on to the right; the checker warns, naming the cell, when any text is still cut off")
def no_text_cut_off(S):
    import openpyxl
    import build_workbook as B
    import house_style as H
    import verify_model as V
    said = []
    for name, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        out = os.path.join(S.tmp, f"fit_{name}.xlsx")
        b = B.Builder(m)
        b.build(out)
        need(b.reason_col > b.source_col, f"{name}: Reason is not the last column")
        wb = openpyxl.load_workbook(out)
        cut = [f"{ws.title}!{c.coordinate}" for ws in wb for c, n, a in H.clipped_cells(ws)]
        need(not cut, f"{name}: {len(cut)} cells cut off: {cut[:8]}")
        rep = V.Report("model.yaml", out)
        V.text_fit_check(out, rep, recalculated=False)
        need([i["level"] for i in rep.items if i["check"] == "No text is cut off"] == ["PASS"], f"{name}: "
             f"{rep.items}")
        said.append(f"{name} 0 cut off")
    wb = openpyxl.load_workbook(os.path.join(S.tmp, "fit_GD.xlsx"))      # a cell typed later, beside a full one
    ws = wb["Sources"]
    ws["B4"].alignment = openpyxl.styles.Alignment(wrap_text=False)
    ws["B4"].value = "x" * 140
    bad = os.path.join(S.tmp, "fit_bad.xlsx")
    wb.save(bad)
    rep = V.Report("model.yaml", bad)
    V.text_fit_check(bad, rep, recalculated=False)
    w = [i for i in rep.items if i["check"] == "No text is cut off"]
    need(w and w[0]["level"] == "WARN" and "Sources!B4" in w[0]["detail"], f"a cut-off cell was not named: {w}")
    return "; ".join(said) + "; a long caption typed in later is named by the checker"


@case("names_readers_know", "12", "v2.4 (look review, Sravan \"apply\": covers read STRYKER CORP and MCDONALDS "
      "CORP, statements showed \"[Abstract]\", share counts and note numbers): the draft names the company as it "
      "is known, from the 10-K cover's registrant name when there is one; the Cover shows the name as written; the "
      "statements show captions tidied while the line names that formulas use stay as they were")
def names_readers_know(S):
    import openpyxl
    import build_workbook as B
    import pull_data as P
    import rules as R
    for raw, want in (("STRYKER CORP", "Stryker"), ("McDONALD’S CORPORATION", "McDonald's"),
                      ("LOWE’S COMPANIES, INC", "Lowe's"), ("DEERE & CO", "Deere"), ("AT&T INC.", "AT&T"),
                      ("THE COCA-COLA COMPANY", "Coca-Cola"), ("COSTCO WHOLESALE CORP /NEW", "Costco Wholesale"),
                      ("AMAZON.COM, INC.", "Amazon.com"), ("General Dynamics Corporation", "General Dynamics")):
        need(R.display_name(raw) == want, f"{raw}: {R.display_name(raw)!r}, expected {want!r}")
    need(R.display_name(None, "STRYKER CORP") == "Stryker", "no registrant name: the SEC name is not used")
    page = ("<table><tr><th>Cover</th><th>12 Months Ended</th></tr><tr><td class=\"pl\">Entity Registrant Name"
            "</td><td class=\"text\">McDONALD&#8217;S CORPORATION<span></span></td></tr></table>")
    need(P.cover_registrant(page) == "McDONALD’S CORPORATION", f"cover: {P.cover_registrant(page)!r}")
    for raw, want in (("Income Statement [Abstract]", "Income Statement"), ("STOCKHOLDERS' EQUITY",
                      "Stockholders' equity"), ("Accounts receivable, less allowance of $216", "Accounts receivable, "
                      "net"), ("Common stock in treasury, 266,079,164 shares in 2025 and 264,678,912 shares in 2024, "
                      "at cost", "Common stock in treasury, at cost"), ("Commitments and contingencies (Note 20)",
                      "Commitments and contingencies"), ("Basic (in shares)", "Basic (shares)"),
                      ("Liabilities, Noncurrent", "Noncurrent liabilities")):
        need(R.tidy_label(raw) == want, f"{raw!r}: {R.tidy_label(raw)!r}")
    m = _gd_model(S)
    m["company"]["name"] = "Stryker"
    bs = m["balance_sheet"]["lines"]
    ln = next(x for x in bs if not x.get("header") and "history" in x)
    ln["label"] = f"{ln.get('label', ln['name'])} (Note 7)"
    out = os.path.join(S.tmp, "names.xlsx")
    b = B.Builder(m)
    b.build(out)
    wb = openpyxl.load_workbook(out)
    cover = [c.value for row in wb["Cover"].iter_rows(max_row=8) for c in row if c.value == "Stryker"]
    need(cover, "the Cover does not show the name as written")
    shown = wb["Balance Sheet"].cell(b.rows["BS"][ln["name"]], 1).value
    need(shown == R.tidy_label(ln["label"]) and "Note 7" not in shown, f"Balance Sheet caption {shown!r}")
    return "nine company names, seven captions, the Cover and a Balance Sheet caption read as a reader expects"


@case("number_formats_one_rule", "12", "v2.4 (Sravan: \"very big numbers, no decimal and small numbers should have "
      "decimal\"): amounts in millions show no decimals; per-share figures, ratios, multiples and percentages show "
      "them; a negative is in brackets in every format that shows one")
def number_formats_one_rule(S):
    import openpyxl
    import build_workbook as B
    out = os.path.join(S.tmp, "formats.xlsx")
    b = B.Builder(_gd_model(S))
    b.build(out)
    wb = openpyxl.load_workbook(out)
    exempt = {"General", "0", "yyyy-mm-dd", "@", "0.0000%", '"below 0.20x"'}
    minus = {}
    for ws in wb:
        for row in ws.iter_rows():
            for c in row:
                f = c.number_format
                if c.value is None or f in exempt or isinstance(c.value, str) and not c.value.startswith("="):
                    continue
                if re.search(r"0", f) and ";" not in f and f != B.FMT["num3"]:
                    minus.setdefault(f, f"{ws.title}!{c.coordinate}")
    need(not minus, f"formats that show a negative with a minus sign: {minus}")
    D, cover = b.rows["DCF"], wb["Cover"]
    need(wb["DCF"].cell(D["Value per share"], 2).number_format == B.FMT["num2"], "value per share not 2 decimals")
    amounts = [wb["Income Statement"].cell(r, b.fcols[0]).number_format for r in b.rows["IS"].values()
               if isinstance(r, int) and isinstance(wb["Income Statement"].cell(r, b.fcols[0]).value, str)]
    need(amounts and all(f in (B.FMT["num"], B.FMT["num1"], B.FMT["num2"], B.FMT["pct"], B.FMT["pct2"])
                         for f in amounts),
         f"income statement formats {set(amounts)}")
    need(B.FMT["num"].startswith("#,##0;") and ".00" in B.FMT["num2"] and ".0%" in B.FMT["pct"], B.FMT)
    return f"{sum(1 for ws in wb for row in ws.iter_rows() for c in row if c.value is not None)} cells: amounts " \
           "with no decimals, per-share and ratios with two, percentages with one or two, negatives in brackets"


@case("reading_note_on_top", "12", "v2.4 (look review, Sravan \"apply\"): Scenarios, Price Implied, Returns, "
      "Earnings Quality and Stress Tests open with a short note on how to read them, under the title and above the "
      "numbers; the longer notes stay at the foot")
def reading_note_on_top(S):
    import openpyxl
    import build_workbook as B
    out = os.path.join(S.tmp, "reading.xlsx")
    b = B.Builder(_gd_model(S))
    b.build(out)
    wb = openpyxl.load_workbook(out)
    said = []
    for key in ("Scen", "Implied", "Returns", "EQ", "Stress"):
        pg = b.risk_layout[key]
        ws = wb[b.ws[key].title]
        note = str(ws.cell(pg.r0 + 2, 1).value)
        need("\nHow to read this sheet: " in note and ws.cell(pg.r0 + 2, 1).alignment.wrap_text
             and (ws.row_dimensions[pg.r0 + 2].height or 0) > 15, f"{key}: no reading note at the top: {note[:120]!r}")
        first_table = min([r for r, *_ in pg.headers] + [pg.years_row or 10 ** 6] + list(pg.sections))
        need(pg.r0 + 2 < first_table, f"{key}: the note sits below the numbers")
        said.append(key)
    heads = [str(c.value) for ws in wb for row in ws.iter_rows(max_col=1) for c in row
             if str(c.value).endswith("reading this sheet") or c.value == "How to read this sheet"]
    need(heads and all(h == "More on reading this sheet" for h in heads), f"foot sections {heads}")
    return f"{len(said)} parts open with a reading note; {len(heads)} foot sections keep the detail"


@case("chart_fixes", "12", "v2.4 (v1.23 runs: Deere and Exxon): revenue and driver charts start at the first year "
      "with figures (Coca-Cola's segments start in 2023); the value-range bars stop at twice the larger of price "
      "and value, and the Cover says when one is cut; the last printed Charts page never holds one chart alone")
def chart_fixes(S):
    import openpyxl
    import build_workbook as B
    import charts as C
    m = S.model("KO")
    b = B.Builder(m)
    out = os.path.join(S.tmp, "charts_ko.xlsx")
    b.build(out)
    lines = m["revenue"]["lines"]
    seg = next(ln for ln in lines if ln.get("history") and ln["history"][0] is None and ln["name"] != "Total revenue")
    start = C.first_year(seg["history"])
    need(start == 2, f"KO {seg['name']} starts at year index {start}")
    years = [str(y) for y in b.hist + b.fcst]
    rev = None
    for ch in b.ws["Charts"]._charts:
        ref = ch.series[0].cat.strRef.f if ch.series and ch.series[0].cat and ch.series[0].cat.strRef else ""
        if ch.title and "Revenue by line" in str(ch.title.tx.rich.p[0].r[0].t):
            rev = (ch, ref)
    need(rev, "no revenue-by-line chart")
    ws = openpyxl.load_workbook(out)["Charts"]
    c0 = re.search(r"\$([A-Z]+)\$\d+:", rev[0].series[0].val.numRef.f).group(1)
    first_col = openpyxl.utils.column_index_from_string(c0) - (C.DATA + 1)
    need(first_col == start, f"the revenue chart starts at {years[first_col]}, the segments at {years[start]}")
    cover = openpyxl.load_workbook(out)["Cover"]
    note = str(cover.cell(*b.value_range_cut).value)
    need(note.startswith("=IF(OR(") and "twice the larger" in note, f"Cover cut note {note[:80]!r}")
    # the note sits on the Cover and reads the chart data on the Charts sheet: every reference names that sheet
    # and lands on a grid's own high or its capped high (a bare $AC$30 would read the Cover's own empty cell)
    refs = re.findall(r"(?:'([^']+)'!)?\$([A-Z]+)\$(\d+)", note.split(",\"")[0])
    need(len(refs) == 4 and all(s == "Charts" for s, _, _ in refs), f"cut note references {refs}")
    for _, col, row in refs:
        v = str(ws[f"{col}{row}"].value)
        need(v.startswith("=MAX(") or v.startswith("=MIN(MAX("), f"cut note reads Charts!{col}{row} = {v[:40]!r}")
    vr = [str(c.value) for row in ws.iter_rows(min_col=C.DATA + 2, max_col=C.DATA + 2) for c in row
          if str(c.value).startswith("=MIN(MAX(")]
    need(len(vr) == 2 and all(f"{C.CHART_CAP}*MAX(" in v for v in vr), f"grid highs not capped: {vr}")
    for n in range(2, 24):
        rows, lonely = C.page_breaks(n)
        edges = [0] + [(r - 3) // C.BAND * 2 for r in rows] + [n + (n % 2)]
        sizes = [min(e, n) - s for s, e in zip(edges, edges[1:])]
        need(sizes[-1] != 1 and all(1 <= x <= 6 for x in sizes), f"{n} charts print as {sizes}")
    return f"KO revenue chart from {years[start]}; grid bars capped at {C.CHART_CAP}x with a Cover note; 2-23 " \
           "charts never leave one alone on the last page"


@case("scan_counts_measured", "12", "v2.4 (Philip Morris live: \"Clear\" with four of ten tests unmeasured; Sravan: "
      "\"show the count only\"): the earnings quality result names how many of the ten tests it rests on")
def scan_counts_measured(S):
    import openpyxl
    import build_workbook as B
    out = os.path.join(S.tmp, "scan.xlsx")
    b = B.Builder(_gd_model(S))
    b.build(out)
    ws = openpyxl.load_workbook(out)[b.ws["EQ"].title]
    f = str(ws.cell(*b.eq_scan["overall"]).value)
    need("of 10 measured" in f and "<>n/a" in f, f"overall formula {f[:160]}")
    return "the result reads, for example, \"Clear, 6 of 10 measured\" (values checked in the recalculation suite)"


@case("cleanups_v24", "12", "v2.4 (Sravan: \"clean-ups only\"): no rule number in the workbook's text, history "
      "columns with no figure hidden, the file titled and authored, and the checker states the number of tabs for "
      "the run's summary")
def cleanups_v24(S):
    import openpyxl
    import build_workbook as B
    import verify_model as V
    out = os.path.join(S.tmp, "clean.xlsx")
    b = B.Builder(_gd_model(S))
    b.build(out)
    wb = openpyxl.load_workbook(out)
    refs = [f"{ws.title}!{c.coordinate}" for ws in wb for row in ws.iter_rows() for c in row
            if isinstance(c.value, str) and re.search(r"\brules? 0\.\d", c.value)]
    need(not refs, f"rule numbers in the workbook: {refs[:6]}")
    hid = {t: [c for c in "BCDEF" if wb[t].column_dimensions[c].hidden] for t in ("Changes in Equity",
                                                                                 "Derived Cash Flow", "Balance Sheet")}
    need(hid["Changes in Equity"] and hid["Derived Cash Flow"] and not hid["Balance Sheet"], f"hidden columns {hid}")
    need(wb.properties.creator == "equity-research skill" and "General Dynamics" in (wb.properties.title or ""),
         f"properties {wb.properties.title!r} / {wb.properties.creator!r}")
    rep = V.Report("model.yaml", out)
    V.sheet_facts(b, out, rep)
    need(rep.facts.get("Sheets", "").startswith(f"{len(wb.sheetnames)} tabs") and "Price Implied (below "
         "Scenarios)" in rep.facts["Sheets"], f"Sheets fact {rep.facts.get('Sheets')!r}")
    return f"no rule numbers; hidden {hid['Changes in Equity']} / {hid['Derived Cash Flow']}; title " \
           f"{wb.properties.title!r}; {rep.facts['Sheets']}"


@case("segment_profit_drafted_live", "12", "v2.4 (Stryker, Deere and Exxon from SEC, December 15: runs typed "
      "segment operating income by hand): the draft writes each segment's operating income from the 10-K segment "
      "note with its source, also when the income statement has no operating income line, and a payer whose "
      "dividend per share is not tagged gets an estimate from dividends paid with a to-do to confirm it")
def segment_profit_drafted_live(S):
    import tarfile
    said = []
    for t, segs in (("SYK", 2), ("DE", 4), ("XOM", 4)):
        src = glob.glob(os.path.join(HERE, "live_cases", "pulls", f"{t}_*.tar.gz"))
        need(src, f"no saved {t} pull in tests/live_cases/pulls")
        d = os.path.join(S.tmp, "live_seg", t)
        os.makedirs(d, exist_ok=True)
        with tarfile.open(sorted(src)[-1]) as tf:
            tf.extractall(d, filter="data")
        rc, out = S.py("draft_model.py", d, os.path.join(d, "model.draft.yaml"))
        need(rc == 0, f"{t}: draft failed (exit {rc}): {out[-600:]}")
        dr = load_yaml(os.path.join(d, "model.draft.yaml"))
        with open(os.path.join(d, "model.draft.draft.md"), encoding="utf-8") as fh:
            todo = fh.read()
        lines = dr["revenue"]["lines"]
        seg = [ln for ln in lines if str(ln.get("name", "")).endswith(" operating income")]
        tot = next((ln for ln in lines if ln.get("name") == "Operating income"), None)
        need(len(seg) == segs, f"{t}: {len(seg)} segment operating income lines, expected {segs}: "
             f"{[ln.get('name') for ln in seg]}")
        for ln in seg:
            hist = [v for v in ln.get("history") or [] if isinstance(v, (int, float))]
            need(len(hist) >= 3 and ln.get("history_source"), f"{t}: {ln.get('name')} has no note history "
                 f"or source: {ln.get('history')} / {ln.get('history_source')!r}")
        need(tot and tot.get("history_source") and isinstance((tot.get("history") or [None])[-1], (int, float)),
             f"{t}: the Operating income total has no history or source: {tot}")
        if t == "SYK":
            dps = dr["equity"].get("last_dividend_per_share")
            need(dps == 3.36 and "dividend per share is not tagged" in todo, f"SYK: dividend per share {dps}")
            said.append(f"SYK 2 segments, total from {tot['history_source']}, dividend 3.36 estimated")
        else:
            need("no operating income line to tie it to" in todo, f"{t}: no to-do to tie segment profit to the "
                 "income statement")
            said.append(f"{t} {segs} segments, total {tot['history'][-1]:,.0f}")
    return "; ".join(said)


@case("schedules_drafted_live", "12", "v2.5.1 (outside review of the Stryker runs: two of three passed with an "
      "empty Schedules sheet, so forecast investing cash flow was zero and forecast EBITDA blank): the draft builds "
      "the PP&E schedule when the balance sheet shows gross property less accumulated depreciation (Stryker) and "
      "when capital spending is split over several lines (Delta), and runs the intangibles off from the 10-K's "
      "expected amortization when the cash flow statement adds amortization back on its own line, as in the GD "
      "example; a single net PP&E line (Coca-Cola) drafts as before")
def schedules_drafted_live(S):
    import tarfile
    src = glob.glob(os.path.join(HERE, "live_cases", "pulls", "SYK_*.tar.gz"))
    need(src, "no saved SYK pull in tests/live_cases/pulls")
    d = os.path.join(S.tmp, "live_sched", "SYK")
    os.makedirs(d, exist_ok=True)
    with tarfile.open(sorted(src)[-1]) as tf:
        tf.extractall(d, filter="data")
    rc, out = S.py("draft_model.py", d, os.path.join(d, "model.draft.yaml"))
    need(rc == 0, f"SYK: draft failed (exit {rc}): {out[-600:]}")
    dr = load_yaml(os.path.join(d, "model.draft.yaml"))
    sch = {ln["name"]: ln for ln in dr["schedules"]["lines"]}
    bs = {ln["name"]: ln for ln in dr["balance_sheet"]["lines"]}
    need({"Net PP&E", "Capital expenditures", "Depreciation", "Amortization of intangible assets"} <= set(sch),
         f"SYK schedules: {list(sch)}")
    need(sch["Capital expenditures"].get("role") == "capex" and sch["Depreciation"].get("role") == "depreciation",
         "SYK: no capex or depreciation role")
    need(sch["Net PP&E"]["history"][-1] == 3876.0, f"SYK net PP&E {sch['Net PP&E']['history'][-1]} (1,793 + 5,744 "
         f"- 3,661 = 3,876)")
    me = bs["Machinery and equipment"]
    need(me.get("forecast") == "{prev} + {Sch:Capital expenditures}" and me.get("cf_section") == "investing"
         and me.get("cf_split") == [["Capital expenditures", "investing", "-{Sch:Capital expenditures}"]],
         f"SYK machinery and equipment: {me.get('forecast')} {me.get('cf_split')}")
    ad = bs["Less allowance for depreciation"]
    need(ad.get("forecast") == "{prev} + {Sch:Depreciation}"
         and ad.get("cf_split") == [["Depreciation", "operating", "{Sch:Depreciation}"]] and "param" not in ad,
         f"SYK accumulated depreciation: {ad.get('forecast')} {ad.get('cf_split')}")
    am = sch["Amortization of intangible assets"]
    need(am["param"]["base"][:5] == [699, 711, 631, 616, 597] and len(am["param"]["base"]) == 7
         and am["param"]["base"][5] < 597 and "{BS:Other intangibles, net@prev}" in am["forecast"],
         f"SYK amortization: {am['forecast']} {am['param']['base']}")
    it = bs["Other intangibles, net"]
    need(it["forecast"] == "{prev} - {Sch:Amortization of intangible assets}" and it.get("cf_split") == [
        ["Amortization of intangible assets", "operating", "{Sch:Amortization of intangible assets}"]],
         f"SYK intangibles: {it['forecast']} {it.get('cf_split')}")
    is_am = next(ln for ln in dr["income_statement"]["lines"] if ln["name"] == "Amortization of intangible assets")
    need(is_am.get("forecast") == "{Sch:Amortization of intangible assets}", f"SYK income statement amortization: "
         f"{is_am.get('forecast')}")
    with open(os.path.join(d, "model.draft.draft.md"), encoding="utf-8") as fh:
        todo = fh.read()
    need("no schedule drafted" not in todo and "balance sheet: Other intangibles, net\n" not in todo,
         "SYK to-do still asks for a schedule or lists the intangibles as a draft default")
    import verify_model as V
    need(V.required_schedules(dr) == [], f"SYK draft: {V.required_schedules(dr)}")
    dal = load_yaml(os.path.join(S.demo("DAL"), "model.draft.yaml"))
    dsch = {ln["name"]: ln for ln in dal["schedules"]["lines"]}
    cap = dsch.get("Capital expenditures") or {}
    need(cap.get("history", [None])[-1] == 4499.0 and "Flight equipment" in cap["param"]["reason"],
         f"DAL capex {cap.get('history')} (3,521 flight + 978 ground = 4,499)")
    ppe = next(ln for ln in dal["balance_sheet"]["lines"] if ln["name"].startswith("Property and equipment, net"))
    need(ppe.get("forecast") == "{Sch:Net PP&E}", f"DAL PP&E forecast {ppe.get('forecast')}")
    ko = load_yaml(os.path.join(S.demo("KO"), "model.draft.yaml"))
    ksch = [ln["name"] for ln in ko["schedules"]["lines"]]
    need(ksch == ["PP&E schedule", "Net PP&E", "Capital expenditures", "Depreciation"], f"KO schedules: {ksch}")
    return (f"SYK: gross PP&E rolls forward on the face (net 3,876), capex {sch['Capital expenditures']['param']['base'][0]:.1%} "
            f"of revenue, intangibles run off {am['param']['base'][0]:,} to {am['param']['base'][-1]:,}; DAL capex "
            f"= flight + ground 4,499; KO as before")


@case("required_schedules_checked", "12", "v2.5.1 (outside review: an incomplete model must not pass): the checker "
      "stops a model whose Schedules sheet lacks capital spending or depreciation when the company reports both, "
      "a capex line no balance sheet line reads, an intangibles line that ignores the amortization the cash flow "
      "statement adds back, and a main sheet with no forecast; the GD example and the Coca-Cola test model pass")
def required_schedules_checked(S):
    import verify_model as V
    name = "Required schedules are built"
    got = {}
    for nm, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        it = [i for i in items(S.static(m)) if i["check"] == name]
        need(it and it[0]["level"] == "PASS", f"{nm}: {it}")
        got[nm] = "pass"
    m = S.model("KO")
    m["schedules"]["lines"] = []
    for ln in m["balance_sheet"]["lines"]:
        if "{Sch:" in str(ln.get("forecast")):
            ln["forecast"] = "{prev}"
    it = [i for i in items(S.static(m)) if i["check"] == name]
    need(it and it[0]["level"] == "FAIL" and "role capex" in it[0]["detail"] and "EBITDA is blank" in it[0]["detail"],
         f"empty schedules: {it}")
    m2 = S.model("KO")
    for ln in m2["balance_sheet"]["lines"]:
        if "{Sch:" in str(ln.get("forecast")):
            ln["forecast"] = "{prev}"
    probs = V.required_schedules(m2)
    need(any("is not read by any balance sheet line" in x for x in probs), f"unread capex: {probs}")
    m3 = _gd_model(S)
    gi = next(ln for ln in m3["balance_sheet"]["lines"] if ln["name"] == "Intangible assets, net")
    gi["forecast"] = "{prev}"
    gi.pop("cf_split", None)
    probs = V.required_schedules(m3)
    need(any(x.startswith("amortization of intangibles") for x in probs), f"intangibles held: {probs}")
    m4 = S.model("KO")
    for ln in m4["revenue"]["lines"]:
        for k in ("forecast", "sum", "formula"):
            ln.pop(k, None)
    probs = V.required_schedules(m4)
    need(any("Revenue Model sheet has no forecast lines" in x for x in probs), f"empty revenue: {probs}")
    return "GD and KO pass; empty schedules, an unread capex line, held intangibles and an empty sheet each stop"


def _live_draft(S, t):
    """A saved live pull (tests/live_cases/pulls), drafted by this version."""
    import tarfile
    src = glob.glob(os.path.join(HERE, "live_cases", "pulls", f"{t}_*.tar.gz"))
    need(src, f"no saved {t} pull in tests/live_cases/pulls")
    d = os.path.join(S.tmp, "live_252", t)
    if not os.path.exists(os.path.join(d, "model.draft.yaml")):
        os.makedirs(d, exist_ok=True)
        with tarfile.open(sorted(src)[-1]) as tf:
            tf.extractall(d, filter="data")
        rc, out = S.py("draft_model.py", d, os.path.join(d, "model.draft.yaml"))
        need(rc == 0, f"{t}: draft failed (exit {rc}): {out[-600:]}")
    return load_yaml(os.path.join(d, "model.draft.yaml"))


@case("statements_drafted_live", "12", "v2.5.2 (outside review of the Delta, Salesforce and Home Depot runs): the "
      "draft no longer takes Home Depot's \"Depreciation and amortization, excluding amortization of intangible "
      "assets\" for the amortization line (its schedule carried 3,514 twice; the 10-K says 607); Delta's passenger, "
      "cargo and other revenue are each a share of total revenue instead of reading the whole company's 10-Q "
      "change (they came to 88.67 billion against 73.13); Salesforce's buyback already made this year keeps the "
      "144 million shares the 10-Q reports, and its cover share count (796M) stands because that buyback explains "
      "the drop from last year")
def statements_drafted_live(S):
    import verify_model as V
    hd = _live_draft(S, "HD")
    sch = {ln["name"]: ln for ln in hd["schedules"]["lines"]}
    am = sch.get("Amortization of intangible assets") or {}
    need(am.get("history", [None])[-3:] == [186.0, 425.0, 607.0], f"HD amortization history {am.get('history')}")
    need(sch["Depreciation"]["history"][-1] == 3514.0, f"HD depreciation {sch['Depreciation']['history']}")
    need(V.da_problems(hd) == [], f"HD draft: {V.da_problems(hd)}")
    dal = _live_draft(S, "DAL")
    mem = [ln for ln in dal["income_statement"]["lines"] if ln.get("member") and ln.get("history")
           and ln.get("concept") == "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"]
    need(len(mem) == 3, f"DAL member revenue lines: {[ln['name'] for ln in mem]}")
    need(all(ln["forecast"] == "{Total operating revenue} * {param}" for ln in mem),
         f"DAL member forecasts: {[ln['forecast'] for ln in mem]}")
    for i in range(7):
        tot = sum(ln["param"]["base"][i] for ln in mem)
        need(abs(tot - 1) < 0.001, f"DAL member shares add up to {tot} in forecast year {i + 1}")
    crm = _live_draft(S, "CRM")
    e = crm["equity"]
    rtd = e.get("repurchased_to_date") or {}
    need(rtd.get("value") == 27334.0 and rtd.get("shares") == 144.0 and rtd.get("period_end") == "2026-10-31",
         f"CRM repurchased_to_date {rtd}")
    need(e["current_share_count"]["value"] == 796.0, f"CRM current share count {e['current_share_count']}")
    need(V.buyback_problems(crm) == [], f"CRM draft: {V.buyback_problems(crm)}")
    crm2 = copy.deepcopy(crm)
    crm2["equity"].pop("repurchased_to_date")
    probs = V.buyback_problems(crm2)
    need(probs and "21% of market value" in probs[0], f"CRM without the completed buyback: {probs}")
    return ("HD amortization 186 / 425 / 607 beside depreciation 3,514; DAL passenger, cargo and other shares add "
            "to 100% every year; CRM 27,334 for 144.0M shares kept as reported, cover count 796M stands")


@case("maintenance_v253_checked", "12", "v2.5.3 (outside review of the v2.5.2 runs): Home Depot's EBITDA adds the "
      "607 of intangible amortization its cash flow statement shows beside \"Depreciation and amortization, excluding "
      "amortization of intangible assets\"; a maturity ladder dated 2025-12-31 that starts in 2028 shows no debt due "
      "within 12 months (Salesforce's 6,000 due in its 2028 bucket was read as due) and the ladder check asks for the "
      "years before it; Delta's 0.20 a quarter fails against the 142 its 10-Q declared in the quarter (0.216 a share) "
      "while 0.215, Salesforce's 0.44 and Home Depot's 2.33 pass")
def maintenance_v253_checked(S):
    import build_workbook as B
    import openpyxl
    import risk
    import verify_model as V
    said = []
    # ---- EBITDA: the excluding line gets the separate amortization line beside it
    hd = _live_draft(S, "HD")
    lines = hd["cash_flow_history"]["lines"]

    class Stub:
        pass
    Stub.__module__ = B.__name__
    st = Stub()
    st.m, st.ws = {"cash_flow_history": {"lines": lines}}, {"RCF": None}
    st.rows = {"RCF": {ln["name"]: 10 + i for i, ln in enumerate(lines)}}
    rows, names = risk.reported_da(st)
    need(len(names) == 2 and any("excluding" in x.lower() for x in names) and any("intangible" in x.lower()
         and "excluding" not in x.lower() for x in names), f"HD reported D&A lines {names}")
    plain = [dict(ln, name="Depreciation and amortization") if "excluding" in ln["name"].lower() else ln
             for ln in lines]
    st.m = {"cash_flow_history": {"lines": plain}}
    st.rows = {"RCF": {ln["name"]: 10 + i for i, ln in enumerate(plain)}}
    _, names2 = risk.reported_da(st)
    need(names2 == ["Depreciation and amortization"], f"a plain combined line stands alone: {names2}")
    said.append(f"HD EBITDA adds {' + '.join(names)}")
    # ---- liquidity: the first ladder year counts as due within 12 months only when it can be
    d = os.path.join(S.tmp, "maintenance_v253")
    os.makedirs(d, exist_ok=True)
    for first, want_due in ((2026, True), (2028, False)):
        m = _gd_model(S)
        rk = _test_risk(m)
        dm = rk["debt_maturities"]
        debt = dm["total"]
        dm["years"] = {str(first): round(debt * 0.2), str(first + 1): round(debt * 0.2)}
        dm["years"]["thereafter"] = debt - sum(dm["years"].values())
        m["risk"] = rk
        b = B.Builder(copy.deepcopy(m))
        out = os.path.join(d, f"GD_{first}.xlsx")
        b.build(out)
        wb = openpyxl.load_workbook(out)
        hit = [(ws.title, r) for ws in wb.worksheets for r in range(1, ws.max_row + 1)
               if str(ws.cell(r, 1).value or "").startswith("Debt due within 12 months")]
        need(len(hit) == 1, f"ladder from {first}: {len(hit)} 'Debt due within 12 months' rows")
        ws = wb[hit[0][0]]
        lab, val = str(ws.cell(hit[0][1], 1).value), ws.cell(hit[0][1], 2).value
        probs, _ = risk.ladder_problems(m)
        if want_due:
            need(str(val).startswith("=B") and f"the {first} bucket" in lab, f"ladder from {first}: {lab} = {val}")
            need(not any("starts in" in x for x in probs), f"ladder from {first}: {probs}")
        else:
            need(val == 0 and "none" in lab, f"ladder from {first}: {lab} = {val}")
            need(any("starts in 2028" in x and "2026, 2027" in x for x in probs), f"ladder from 2028: {probs}")
    said.append("a ladder dated 2025-12-31 starting in 2028 shows nothing due within 12 months")
    # ---- the Cover's dividend against the latest 10-Q quarter
    for t, per, date, note, ok in (("DAL", 0.20, "2026-10-09", "", False), ("DAL", 0.215, "2026-09-24", "", True),
                                   ("DAL", 0.20, "2026-10-09", "cut to 0.20 in October (release S5)", True),
                                   ("CRM", 0.44, "2026-12-03", "", True), ("HD", 2.33, "2026-11-19", "", True)):
        m = copy.deepcopy(_live_draft(S, t))
        need((m["company"].get("year1_evidence") or {}).get("dividends_quarter"), f"{t}: no 10-Q quarter dividend")
        m.setdefault("cover", {})["dividend_declaration"] = {"per_payment": per, "payments_per_year": 4,
                                                             "declared": date, "source": "S1", "note": note}
        m["cover"]["indicated_annual_dividend"] = round(per * 4, 4)
        m["company"]["valuation_date"] = "2026-12-16"
        probs = V.dividend_problems(m)
        hit = [x for x in probs if "latest 10-Q quarter" in x]
        need(bool(hit) != ok, f"{t} {per} note {note!r}: {probs}")
    said.append("Delta 0.20 fails against its 10-Q quarter, 0.215 passes")
    return "; ".join(said)


@case("statements_hold_checked", "12", "v2.5.2 (outside review: three accounting faults passed the checker): the "
      "checker stops amortization of intangibles carrying the depreciation figure or differing from the cash flow "
      "statement's own line where it is the larger, a cost line that flips the sign it has in every reported year or outgrows revenue, a "
      "gross margin above 100% (Salesforce's 122%), member lines that stop adding up to their total (Delta's 88.67 "
      "against 73.13 billion), and a large buyback made this year with no reported share count; the GD example and "
      "the Coca-Cola test model pass")
def statements_hold_checked(S):
    import types
    import verify_model as V
    for nm, m in (("GD", _gd_model(S)), ("KO", S.model("KO"))):
        for name in ("Depreciation and amortization are counted once", "Completed buybacks keep their reported shares"):
            it = [i for i in items(S.static(m)) if i["check"] == name]
            need(it and it[0]["level"] == "PASS", f"{nm} {name}: {it}")
    hd = copy.deepcopy(_live_draft(S, "HD"))
    for ln in hd["schedules"]["lines"]:
        if ln["name"] == "Amortization of intangible assets":
            ln["history"] = [2862.0, 2975.0, 3061.0, 3336.0, 3514.0]
    probs = V.da_problems(hd)
    need(any("counted twice" in x for x in probs) and any("is more than the cash flow statement" in x for x in probs),
         f"HD with amortization = depreciation: {probs}")
    # the two value checks on a small statement: revenue 100, 100, 100 then 110, 121 (three history years, two forecast)
    lines = [{"name": "Revenue", "role": "revenue", "concept": "c:Rev", "history": [1, 1]},
             {"name": "Cost of sales", "history": [1, 1], "forecast": "x"},
             {"name": "Gross profit", "concept": "us-gaap:GrossProfit", "formula": "x"},
             {"name": "Selling", "history": [1, 1], "forecast": "x"},
             {"name": "Operating income", "role": "operating_income", "formula": "x"},
             {"name": "A: Revenue", "member": "A", "concept": "c:Rev", "history": [1, 1], "forecast": "x"},
             {"name": "B: Revenue", "member": "B", "concept": "c:Rev", "history": [1, 1], "forecast": "x"}]
    m = {"income_statement": {"lines": lines}}
    b = types.SimpleNamespace(rows={"IS": {ln["name"]: i for i, ln in enumerate(lines)}}, hcols=[0, 1, 2],
                              fcols=[3, 4], nh=3, hist=["2023", "2024", "2025"], fcst=["2026E", "2027E"])

    def vals(cos, sell, a, b_):
        rev = [100, 100, 100, 110, 121]
        v = {"Revenue": rev, "Cost of sales": cos, "Selling": sell, "A: Revenue": a, "B: Revenue": b_,
             "Gross profit": [r - c for r, c in zip(rev, cos)]}
        return types.SimpleNamespace(line=lambda key, name, cols: [v[name][c] for c in cols])

    good = vals([40, 40, 41, 45, 50], [20, 20, 21, 23, 25], [60, 60, 60, 66, 72.6], [40, 40, 40, 44, 48.4])
    need(V.sign_problems(m, b, good)[0] == [] and V.parts_problems(m, b, good)[0] == [], "a sound statement fails")
    flip = vals([40, 40, 41, -24, -26], [20, 20, 21, 150, 160], [60, 60, 60, 66, 72.6], [40, 40, 40, 44, 48.4])
    sp = V.sign_problems(m, b, flip)[0]
    need(any(x.startswith("Cost of sales: positive in every reported year") for x in sp)
         and any("more than revenue" in x for x in sp) and any("gross margin 122%" in x for x in sp),
         f"flipped cost of sales: {sp}")
    apart = vals([40, 40, 41, 45, 50], [20, 20, 21, 23, 25], [60, 60, 60, 90, 95], [40, 40, 40, 44, 48.4])
    pp = V.parts_problems(m, b, apart)[0]
    need(pp and "add up to 134.0 in 2026E against the total 110.0" in pp[0], f"parts apart: {pp}")
    never = vals([40, 40, 41, 45, 50], [20, 20, 21, 23, 25], [50, 50, 50, 90, 95], [40, 40, 40, 44, 48.4])
    need(V.parts_problems(m, b, never)[0] == [], "parts that never added up are held to it")
    return ("GD and KO pass; amortization equal to depreciation, a flipped cost line (gross margin 122%), a cost line "
            "above revenue and parts adding to 134 against 110 each stop; parts that never added up are left alone")


@case("scenarios_block_checked", "10", "the probabilities of the three cases are checked before they reach the "
      "workbook: a complete block passes; a missing case, a misspelt case, a percentage written as 25, a total that "
      "is not 1 and a block that is not a mapping stop the compile, each named; a missing block or a missing reason "
      "is listed as still to give and the checker warns; a base case that is not the most likely draws a warning; "
      "a model with no switched driver is asked for nothing; editing the probabilities keeps the finished scenario "
      "runs; and the block's field names are fields nowhere else in the model")
def scenarios_block(S):
    import analysis as A
    import rules
    import verify_model as V
    m = S.model("KO")
    need(_switched(m), "the Coca-Cola test model has no switched driver to weight")
    good = {"probabilities": {"bull": 0.2, "base": 0.5, "bear": 0.3}, "reason": "test reason"}
    m["scenarios"] = copy.deepcopy(good)
    hard, soft = A.problems(m)
    need(not hard and not soft and A.weights(m) == ({"bear": 0.3, "base": 0.5, "bull": 0.2}, True),
         f"a complete block is reported: {hard} {soft}")

    def expect(what, block, text, kind):
        mm = copy.deepcopy(m)
        if block is None:
            mm.pop("scenarios")
        else:
            mm["scenarios"] = block
        hard, soft = A.problems(mm)
        got = hard if kind == "hard" else soft
        need(any(text in g for g in got), f"{what}: no {kind} problem with {text!r}; got {hard} {soft}")
        need(kind == "hard" or not hard, f"{what}: reported as a format error: {hard}")
        return mm

    P = lambda **k: {"probabilities": k, "reason": "test reason"}                # noqa: E731
    expect("a missing case", P(bull=0.5, base=0.5), "expected three numbers", "hard")
    expect("a misspelt case", P(bul=0.2, base=0.5, bear=0.3), "expected three numbers", "hard")
    expect("a percentage written as 25", P(bull=25, base=50, bear=25), "between 0 and 1", "hard")
    expect("a negative share", P(bull=-0.1, base=0.8, bear=0.3), "between 0 and 1", "hard")
    expect("a total of 1.1", P(bull=0.3, base=0.5, bear=0.3), "must add to 1", "hard")
    expect("text for a number", P(bull="high", base=0.5, bear=0.3), "expected three numbers", "hard")
    expect("a list for the block", [0.25, 0.5, 0.25], "expected a mapping", "hard")
    no_block = expect("no block", None, "no probabilities for the three cases", "soft")
    expect("no probabilities", {"reason": "x"}, "scenarios.probabilities", "soft")
    no_reason = expect("no reason", {"probabilities": dict(good["probabilities"])}, "scenarios.reason", "soft")
    need(A.weights(no_block) == (dict(A.START), False) and sum(A.START.values()) == 1
         and A.START["base"] > A.START["bull"] == A.START["bear"], f"the starting weights are {A.START}")
    plain = copy.deepcopy(m)
    for ln in _switched(plain):
        for k in ("switch", "bull", "bear", "switch_basis"):
            ln["param"].pop(k, None)
    plain.pop("scenarios")
    need(A.problems(plain) == ([], []), "a model with no switched driver is asked for probabilities")
    need(abs(A.expected({"bear": 80.0, "base": 100.0, "bull": 130.0}, {"bear": 0.3, "base": 0.5, "bull": 0.2})
             - 100.0) < 1e-12 and A.expected({"bear": 80.0, "base": None, "bull": 130.0}, A.START) is None,
         "the probability-weighted value is not the sum of each case times its probability")

    # the checker's own line
    def line(model):
        rep = V.Report("model.yaml", "model.xlsx")
        V.scenarios_section_check(model, rep)
        return {(i["check"], i["level"]) for i in rep.items}, rep

    name = "Scenario probabilities"
    need(line(m)[0] == {(name, "PASS")}, f"complete block: {line(m)[0]}")
    need(line(no_block)[0] == {(name, "WARN")} and line(no_reason)[0] == {(name, "WARN")},
         f"missing block {line(no_block)[0]}, missing reason {line(no_reason)[0]}")
    tilted = copy.deepcopy(m)
    tilted["scenarios"]["probabilities"] = {"bull": 0.5, "base": 0.3, "bear": 0.2}
    got, rep = line(tilted)
    need(got == {(name, "WARN")} and "not the most likely" in items(rep, "WARN", name)[0]["detail"],
         f"a bull case likelier than the base: {got}")
    wrong = copy.deepcopy(m)
    wrong["scenarios"]["probabilities"]["bull"] = 0.4
    need(line(wrong)[0] == {(name, "FAIL")}, f"a total of 1.2: {line(wrong)[0]}")
    need(line(plain)[0] == set(), f"no switches: {line(plain)[0]}")
    key = V.scenario_key(m)
    moved = copy.deepcopy(m)
    moved["dcf"]["terminal_growth"] = float(moved["dcf"]["terminal_growth"]) + 0.001
    need(V.scenario_key(tilted) == key == V.scenario_key(no_block) and V.scenario_key(moved) != key,
         "editing the probabilities should keep the finished scenario runs, and changing an assumption should not")
    # through the compiler, from decisions.yaml
    d = S.copy(S.decided("KO"), "scenarios_block")
    dec = os.path.join(d, "decisions.yaml")
    with open(dec, encoding="utf-8") as fh:
        base = fh.read()

    def compile_with(block):
        import yaml
        with open(dec, "w", encoding="utf-8") as fh:
            fh.write(base.rstrip() + "\n" + (yaml.safe_dump({"scenarios": block}, sort_keys=False, width=140)
                                             if block is not None else ""))
        return S.py("compile_model.py", d)

    rc, out = compile_with(good)
    need(rc == 0, f"a complete block does not compile (exit {rc}): {out[-500:]}")
    need(load_yaml(os.path.join(d, "model.yaml")).get("scenarios") == good,
         "the compiled model does not carry the block as written")
    need("scenarios" not in out.split("STILL TO FILL")[-1] if "STILL TO FILL" in out else True,
         f"a complete block is still listed as to fill: {out[-400:]}")
    rc, out = compile_with(P(bull=0.3, base=0.5, bear=0.3))
    need(rc != 0 and "must add to 1" in out, f"a total of 1.1 compiled (exit {rc}): {out[-400:]}")
    rc, out = compile_with({"probabilites": dict(good["probabilities"]), "reason": "x"})
    need(rc != 0 and "probabilites" in out and "Did you mean" in out, f"a misspelt field compiled (exit {rc}): "
         f"{out[-400:]}")
    rc, out = compile_with(None)
    need(rc == 0 and "STILL TO FILL" in out and "scenarios: no probabilities" in out,
         f"with no block the compile does not ask for one (exit {rc}): {out[-500:]}")
    for path, field in (("dcf", "probabilities"), ("cover", "scenarios"), ("cost_of_equity", "probabilities")):
        need(rules.unknown_field(path, field), f"`{path}.{field}` is accepted as a field of the model")
    need(rules.unknown_field("", "scenarios") is None and rules.unknown_field("scenarios", "probabilities") is None
         and rules.unknown_field("scenarios.probabilities", "bear") is None
         and rules.unknown_field("scenarios", "reasn"), "the block's own fields are not known to the compiler")
    return "a complete block passes; 7 format faults are each named and stop the compile; a missing block, " \
        "missing probabilities and a missing reason are listed as still to give and the checker warns; a bull " \
        "case likelier than the base warns; no switches: nothing asked; the probabilities do not restart the " \
        "scenario runs; the field names are not accepted elsewhere in the model"


@case("example_scenarios_block", "10", "the bundled GD example carries its own probabilities with a reason that "
      "states them, the base case is the most likely, the skill's instructions, the method file (rule 0.31) and "
      "the format notes describe the block, and the list of the model's fields is the one the code reads")
def example_scenarios(S):
    import analysis as A
    m = load_yaml(os.path.join(S.skill, "references", "examples", "GD.model.yaml"))
    hard, soft = A.problems(m)
    w, given = A.weights(m)
    need(given and not hard and not soft, f"the example's block: {hard} {soft}")
    need(abs(sum(w.values()) - 1) < 1e-9 and w["base"] > max(w["bull"], w["bear"]), f"the example's weights: {w}")
    reason = m["scenarios"]["reason"]
    need(all(f"{w[k] * 100:.0f}" in reason for k in w) and len(reason) > 150, "the example's reason does not state "
         "its three probabilities or is a stub")
    read = lambda *parts: open(os.path.join(S.skill, *parts), encoding="utf-8").read()      # noqa: E731
    skill, method, fmt_ = read("SKILL.md"), read("references", "gd-v4-method.md"), read("references", "format.md")
    for text, where, doc in (("scenarios:", "SKILL.md", skill), ("0.31", "SKILL.md", skill),
                             ("Price Implied", "SKILL.md", skill), ("Earnings Quality", "SKILL.md", skill),
                             ("| 0.31", "gd-v4-method.md", method), ("scenarios:", "format.md", fmt_),
                             ("probabilities:", "format.md", fmt_)):
        need(text in doc, f"{where} does not mention `{text}`")
    start = " / ".join(f"{A.START[k] * 100:.0f}" for k in ("bull", "base", "bear"))
    need(start in skill, f"SKILL.md does not give the starting weights {start}")
    need(len(skill.splitlines()) < 900, f"SKILL.md is {len(skill.splitlines())} lines")
    with open(os.path.join(S.skill, "scripts", "model_fields.json"), encoding="utf-8") as fh:
        fields = json.load(fh)
    need("scenarios" not in fields["words"] and "probabilities" not in fields["words"],
         "the block's field names leaked into the general word list (the unknown-field stop would loosen)")
    need(sorted(fields["paths"].get("scenarios.probabilities", [])) == ["base", "bear", "bull"],
         f"field list for scenarios.probabilities: {fields['paths'].get('scenarios.probabilities')}")
    return (f"example weights bull {w['bull']:.0%} / base {w['base']:.0%} / bear {w['bear']:.0%} with a "
            f"{len(reason)}-character reason; instructions, rule 0.31 and format notes describe the block; the "
            f"field list knows it and the general word list does not")


# ---------------------------------------------------------------- runner
def worker(a):
    sys.path.insert(0, os.path.join(a.worker, "scripts"))
    sys.dont_write_bytecode = True
    results = []
    with tempfile.TemporaryDirectory(prefix="ertests_") as tmp:
        S = Ctx(a.worker, tmp)
        for c in CASES:
            if c["recalc"] != bool(a.recalc) or (a.k and not any(k in c["name"] for k in a.k)):
                continue
            t0 = time.monotonic()
            try:
                detail, ok = c["fn"](S), True
            except AssertionError as err:
                detail, ok = str(err), False
            except (AttributeError, ImportError, KeyError, TypeError, FileNotFoundError) as err:
                last = traceback.extract_tb(err.__traceback__)[-1]
                detail, ok = (f"not in this version ({type(err).__name__}: {err}; {os.path.basename(last.filename)}:"
                              f"{last.lineno})"), False
            except Exception as err:                # noqa: BLE001
                detail, ok = f"{type(err).__name__}: {err}\n{traceback.format_exc()[-800:]}", False
            results.append({"name": c["name"], "ok": ok, "detail": detail, "seconds": round(time.monotonic() - t0, 1)})
            print(f"  {'ok  ' if ok else 'FAIL'} {c['name']} ({results[-1]['seconds']}s)", file=sys.stderr, flush=True)
        if a.recalc:
            extra = {t: dict(_facts_row(b["rep"]), seconds=b["seconds"]) for t, b in S._built.items() if b["rep"]}
        else:
            extra = {}
    with open(a.json, "w", encoding="utf-8") as fh:
        json.dump({"results": results, "builds": extra}, fh, indent=1)


def version_of(skill):
    try:
        with open(os.path.join(skill, "scripts", "runlog.py"), encoding="utf-8") as fh:
            return re.search(r'VERSION\s*=\s*"([^"]+)"', fh.read()).group(1)
    except (OSError, AttributeError):
        return "?"


def run_version(skill, a, tmp, tag):
    out = os.path.join(tmp, f"{tag}.json")
    cmd = [sys.executable, os.path.abspath(__file__), "--worker", skill, "--json", out]
    cmd += ["--recalc"] if a.recalc else []
    for k in a.k or []:
        cmd += ["-k", k]
    print(f"{tag}: version {version_of(skill)} at {skill}", flush=True)
    subprocess.run(cmd, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    with open(out, encoding="utf-8") as fh:
        return json.load(fh)

@case("recalc_completed_buyback", "12", "v2.5.2 (Salesforce live: a 25 billion buyback already made was re-priced at "
      "today's price): with `equity.repurchased_to_date` the recalculated workbook retires the shares the 10-Q "
      "reports plus the rest of the year's buyback at the year-1 price, the value per share stays 382.57 (it divides "
      "by today's count), only the 12-month target moves, and the checker passes it", recalc=True)
def recalc_completed_buyback(S):
    import openpyxl
    import build_workbook as B
    d = os.path.join(S.tmp, "recalc_completed_buyback")
    os.makedirs(d, exist_ok=True)
    m = _gd_model(S)
    m["equity"]["repurchased_to_date"] = {"value": 604.0, "shares": 2.4, "period_end": "2026-09-28", "source": "S3",
                                          "reason": "test: 604 paid for 2.4M shares in nine months (10-Q)"}
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    dump_yaml(m, model)
    rc, o = S.py("verify_model.py", model, out, "--no-scenarios")
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    need(rc == 0 and rep["status"].startswith("PASSED"), f"exit {rc}, {rep['status']}: {o[-300:]}")
    need(items(rep, "PASS", "Completed buybacks keep their reported shares"), "no passed completed-buyback line")
    b = B.Builder(copy.deepcopy(m))
    b.build(os.path.join(d, "rows.xlsx"))
    wb = openpyxl.load_workbook(out, data_only=True)
    E, c1 = b.rows["Eq"], b.fcols[0]
    eq = wb["Changes in Equity"] if "Changes in Equity" in wb.sheetnames else wb[B.TITLES["Eq"]]
    rv, price, got = (eq.cell(E[k], c1).value for k in ("Repurchase value", "Price per share", "Shares repurchased"))
    want = 2.4 + max(0.0, rv - 604.0) / price
    need(abs(got - want) < 1e-6, f"year-1 shares repurchased {got}, want 2.4 + ({rv} - 604) / {price} = {want}")
    D = b.rows["DCF"]
    value, target = (wb["DCF"].cell(D[k], 2).value for k in ("Value per share", "12-month target"))
    need(abs(value - 382.57) < 0.005, f"value per share {value}, want 382.57")
    need(abs(target - 400.79) > 0.005, f"12-month target {target} did not move from 400.79")
    return (f"year 1 retires {got:.3f}M shares (2.4 reported + {rv - 604:,.0f} at {price:,.2f}) instead of "
            f"{rv / price:.3f}M; value 382.57 unchanged, 12-month target {target:,.2f}")


@case("recalc_risk", "9", "the full checker on the GD example with a test register delivers five risk sheets with "
      "no error value, whose figures equal an independent calculation: volatility, drawdown and the bad-month "
      "measures from the model's own price history, debt, cash, operating income and interest from the statements, "
      "each register risk's dollars a share from the checker's own bear-case runs, the scores and ratings from the "
      "fixed thresholds; and the value, the target and the cost of equity are those of the same model without a "
      "risk section", recalc=True)
def recalc_risk(S):
    import statistics
    import openpyxl
    import build_workbook as B
    import risk as R
    d = os.path.join(S.tmp, "recalc_risk")
    os.makedirs(os.path.join(d, "plain"), exist_ok=True)
    m = _gd_plain(S)
    plain_model, plain_out = os.path.join(d, "plain", "model.yaml"), os.path.join(d, "plain", "GD model.xlsx")
    dump_yaml(m, plain_model)
    rc, o = S.py("verify_model.py", plain_model, plain_out, "--no-scenarios")
    with open(os.path.join(d, "plain", "GD model.checks.json"), encoding="utf-8") as fh:
        plain = json.load(fh)
    need(rc == 0, f"the GD example without a risk section: exit {rc}: {o[-300:]}")
    m["risk"] = _test_risk(m)
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    dump_yaml(m, model)
    t0 = time.monotonic()
    rc, o = S.py("verify_model.py", model, out, "--budget", "0")
    took = time.monotonic() - t0
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    need(rc == 0 and rep["status"].startswith("PASSED"), f"exit {rc}, {rep['status']}: {o[-300:]}")
    for name in ("Risk register", "Register risks are measured by the model", "Risk sheets read the checked model",
                 "The delivered workbook is the one that was checked", "Charts are in the workbook"):
        need(items(rep, "PASS", name), f"no passed `{name}` line in the report")
    for k in ("Value per share", "12-month target", "Cost of equity", "Rating"):
        need(rep["facts"][k] == plain["facts"][k], f"{k} is {rep['facts'][k]} with a risk section and "
             f"{plain['facts'][k]} without")
    need("Risk profile (report only)" in rep["facts"] and "Stress tests" in rep["facts"], "no risk facts in the report")
    wb = openpyxl.load_workbook(out, data_only=True)
    need(wb.sheetnames == SHEET_ORDER_23, f"sheets are {wb.sheetnames}")
    errors = [f"{t}!{c.coordinate} {c.value}" for t in RISK_SHEETS for row in wb[t].iter_rows() for c in row
              if isinstance(c.value, str) and re.match(r"#(DIV/0!|N/A|NAME\?|REF!|VALUE!|NUM!|NULL!)|Err:", c.value)]
    need(not errors, f"error values on the risk sheets: {errors[:6]}")

    def rows_of(title):                                 # v2.3: the rows of one part of a shared sheet
        ws = part(wb, title)
        return {str(ws.cell(r, 1).value): r for r in range(ws.first, ws.max_row + 1)
                if ws.cell(r, 1).value is not None}

    def row(title, start):
        rows = rows_of(title)
        hit = [rows[start]] if start in rows else [r for k, r in rows.items() if k.startswith(start)]
        need(len(hit) == 1, f"{title}: {len(hit)} rows start with {start!r}")
        return hit[0]

    def close(a, b_, what, tol=1e-9):
        need(isinstance(a, (int, float)) and abs(a - b_) <= tol * max(1.0, abs(b_)), f"{what}: the sheet says {a}, "
             f"an independent calculation {b_}")

    # ---- Market Risk against the model's own month-end prices
    beta = m["cost_of_equity"]["beta_data"]
    own = m["company"]["ticker"]
    mk = part(wb, "Market Risk")

    def rets(p):
        return [b_ / a - 1 for a, b_ in zip(p, p[1:])]

    def pctl(x, q):                                     # Excel's PERCENTILE: linear between the ranked values
        x = sorted(x)
        k = q * (len(x) - 1)
        lo = int(k)
        return x[lo] + (x[min(lo + 1, len(x) - 1)] - x[lo]) * (k - lo)

    head, c, hr = {}, 2, mk.first + 4                   # v2.3: the header row counts from the part's title
    while mk.cell(hr, c).value:                         # the measures' own columns end at the first empty header
        head[mk.cell(hr, c).value] = c
        c += 1
    series = dict(beta["series"])
    index = next(v for k, v in beta.items() if k not in ("series", "months") and isinstance(v, list))
    for name, prices in [(own, series[own]), ("S&P 500", index)] + [(t, p) for t, p in series.items() if t != own][:2]:
        c, r_ = head[name], rets(prices)
        sd = statistics.stdev(r_)
        close(mk.cell(row("Market Risk", "Annualised volatility"), c).value, sd * 12 ** 0.5, f"{name} volatility")
        close(mk.cell(row("Market Risk", "Worst month"), c).value, min(r_), f"{name} worst month")
        close(mk.cell(row("Market Risk", "A bad month: the 5th percentile"), c).value, pctl(r_, 0.05),
              f"{name} 5th percentile")
        close(mk.cell(row("Market Risk", "The same from a normal curve"), c).value,
              statistics.mean(r_) - 1.645 * sd, f"{name} normal-curve bad month")
        peak, dd = prices[0], 0.0
        for p in prices:
            peak = max(peak, p)
            dd = min(dd, p / peak - 1)
        close(mk.cell(row("Market Risk", "Largest fall from a peak"), c).value, dd, f"{name} largest fall")
        close(mk.cell(row("Market Risk", "Share of months with a loss"), c).value,
              sum(1 for x in r_ if x < 0) / len(r_), f"{name} share of loss months")
    r_own, r_idx = rets(series[own]), rets(index)
    mo, mi = statistics.mean(r_own), statistics.mean(r_idx)
    corr = sum((a - mo) * (b_ - mi) for a, b_ in zip(r_own, r_idx)) / \
        (sum((a - mo) ** 2 for a in r_own) * sum((b_ - mi) ** 2 for b_ in r_idx)) ** 0.5
    close(mk.cell(row("Market Risk", "Correlation with the S&P 500"), head[own]).value, corr, "correlation")
    vol = statistics.stdev(r_own) * 12 ** 0.5
    want_band = 1 + sum(vol >= c for c in R.VOL_CUTS)
    need(mk.cell(row("Market Risk", "Volatility band"), 2).value == want_band, "volatility band is not the "
         f"threshold's ({want_band})")
    # ---- Credit and Liquidity against the statements
    b = B.Builder(_gd_model(S))                         # a build of its own, for the row map of every sheet
    b.build(os.path.join(d, "rows.xlsx"))
    cr, bs, inc, sch = part(wb, "Credit and Liquidity"), wb["Balance Sheet"], wb["Income Statement"], wb["Schedules"]
    lh, f0 = b.hcols[-1], b.fcols[0]
    debt_lines = [ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("debt")]
    cash_line = next(ln["name"] for ln in m["balance_sheet"]["lines"] if ln.get("role") == "cash")
    oi_line = next(ln["name"] for ln in m["income_statement"]["lines"] if ln.get("role") == "operating_income")
    for col, year in ((lh, "last reported year"), (f0, "first forecast year")):
        debt = sum(bs.cell(b.rows["BS"][n], col).value for n in debt_lines)
        cash = bs.cell(b.rows["BS"][cash_line], col).value
        oi = inc.cell(b.rows["IS"][oi_line], col).value
        close(cr.cell(row("Credit and Liquidity", "Total debt"), col).value, debt, f"total debt, {year}")
        close(cr.cell(row("Credit and Liquidity", "Net debt (debt less cash)"), col).value, debt - cash,
              f"net debt, {year}")
        close(cr.cell(row("Credit and Liquidity", "Operating income"), col).value, oi, f"operating income, {year}")
        ebitda = cr.cell(row("Credit and Liquidity", "EBITDA ("), col).value
        need(ebitda > oi, f"EBITDA {ebitda} is not above operating income {oi}, {year}")
        close(cr.cell(row("Credit and Liquidity", "Net debt / EBITDA"), col).value, (debt - cash) / ebitda,
              f"net debt / EBITDA, {year}")
    interest = abs(sch.cell(b.rows["Sch"]["Interest expense"], f0).value)
    close(cr.cell(row("Credit and Liquidity", "Interest cover ("), f0).value,
          inc.cell(b.rows["IS"][oi_line], f0).value / interest, "interest cover, first forecast year")
    need(cr.cell(row("Credit and Liquidity", "Interest expense ("), lh).value == "n/a",
         "a year with no interest figure should read n/a, not 0")
    ladder = m["risk"]["debt_maturities"]["years"]
    liquid = bs.cell(b.rows["BS"][cash_line], lh).value + m["risk"]["undrawn_credit"]["amount"]
    close(cr.cell(row("Credit and Liquidity", "Liquidity cover"), 2).value, liquid / ladder[min(ladder)],
          "liquidity cover")
    dated = sorted(k for k in ladder if k != "thereafter")[:3]          # the sheet shows the first three dated years
    two = sum(ladder[k] for k in dated) / sum(ladder.values())
    close(cr.cell(row("Credit and Liquidity", "Debt due in "), 2).value, two, "share of debt due in the dated years")
    # ---- Stress Tests and the register against the checker's own runs
    with open(os.path.join(d, "GD model.scenarios.json"), encoding="utf-8") as fh:
        runs = json.load(fh)["runs"]
    st, dcf = wb["Stress Tests"], wb["DCF"]
    base = st.cell(row("Stress Tests", "Base case"), 3).value
    close(base, dcf.cell(b.rows["DCF"]["Value per share"], 2).value, "stress base value")
    labels = list(dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)))
    for lab in labels:
        close(st.cell(row("Stress Tests", f"{lab} at bear, alone"), 3).value, runs[f"{lab} bear"]["value"],
              f"stress row {lab}")
    close(st.cell(row("Stress Tests", "All drivers at bear"), 3).value, runs["all bear"]["value"], "all-bear row")
    close(st.cell(row("Stress Tests", "Revenue drivers at bear"), 3).value, runs["revenue drivers bear"]["value"],
          "revenue-drivers row")
    close(st.cell(row("Stress Tests", "Severe"), 3).value, runs["all bear"]["severe"]["value"], "severe row")
    g0 = b.rows["DCF"]["cv_grid"] + 2
    ke_up, g_down = dcf.cell(g0 + 5, 6).value, dcf.cell(g0 + 3, 5).value
    close(st.cell(row("Stress Tests", "Cost of equity 1 point higher"), 3).value, ke_up, "cost of equity row")
    need(runs["all bear"]["severe"]["value"] < min(runs["all bear"]["value"], ke_up) < base,
         "the severe case is not below both the all-bear case and the cost of equity shock")
    rg = wb["Risk Register"]
    all_loss = base - runs["all bear"]["value"]
    scores = {}
    for i, x in enumerate(m["risk"]["register"]):
        r = 5 + i
        need(rg.cell(r, R.C_NUM).value == i + 1 and rg.cell(r, R.C_RISK).value == x["risk"], f"register row {r}")
        drv = x["driver"]
        if drv == "none":
            want, impact = None, x["impact"]
        else:
            if isinstance(drv, list):
                want = min(sum(base - runs[f"{k} bear"]["value"] for k in drv), all_loss)
            elif drv == "all_bear":
                want = all_loss
            elif drv == "cost_of_equity":
                want = base - ke_up
            elif drv == "terminal_growth":
                want = base - g_down
            else:
                want = base - runs[f"{drv} bear"]["value"]
            close(rg.cell(r, R.C_VAR).value, want, f"register risk {i + 1} value at risk")
            impact = 1 + sum(want / base >= c for c in R.IMPACT_CUTS)
        need(rg.cell(r, R.C_IMPACT).value == impact, f"register risk {i + 1}: impact {rg.cell(r, R.C_IMPACT).value}, "
             f"{impact} from the thresholds")
        scores[i + 1] = x["likelihood"] * impact
        need(rg.cell(r, R.C_SCORE).value == scores[i + 1] and rg.cell(r, R.C_RATING).value ==
             R.band_of_score(scores[i + 1]), f"register risk {i + 1}: score {rg.cell(r, R.C_SCORE).value} "
             f"{rg.cell(r, R.C_RATING).value}, expected {scores[i + 1]} {R.band_of_score(scores[i + 1])}")
    # ---- Risk Summary: areas, overall, top five
    sm = wb["Risk Summary"]
    area_rows = [r for r in range(8, 16) if sm.cell(r, 1).value]
    need(len(area_rows) == 8, f"{len(area_rows)} areas on the summary")
    area_scores = [sm.cell(r, 3).value for r in area_rows]
    need(all(isinstance(v, (int, float)) for v in area_scores), f"area scores {area_scores}")
    overall = max(int(sum(area_scores) / len(area_scores) + 0.5), max(area_scores) - 1)
    need(sm.cell(4, 2).value == R.BANDS[overall - 1], f"overall {sm.cell(4, 2).value}, {R.BANDS[overall - 1]} from "
         f"the area scores {area_scores}")
    for key, title in (("strategic", "Strategic"), ("operational", "Operational"), ("legal", "Legal and regulatory")):
        mine = [scores[i + 1] for i, x in enumerate(m["risk"]["register"]) if x["area"] == key]
        want = 1 + sum(max(mine) >= c for c in R.SCORE_CUTS)
        need(sm.cell(row("Risk Summary", title), 3).value == want, f"{title}: score "
             f"{sm.cell(row('Risk Summary', title), 3).value}, {want} from its register risks {mine}")
    top = row("Risk Summary", "Top five risks by score") + 2
    got = [(sm.cell(top + k, 2).value, sm.cell(top + k, 3).value) for k in range(5)]
    need([s for _, s in got] == sorted(scores.values(), reverse=True)[:5] and all(scores[n] == s for n, s in got),
         f"top five {got} against the scores {scores}")
    return (f"PASSED in {took:.0f}s; value {rep['facts']['Value per share']} with and without the risk section; "
            f"{rep['facts']['Risk profile (report only)']}; {rep['facts']['Stress tests']}; market, credit, stress, "
            f"register and summary figures equal an independent calculation")


@case("recalc_analysis", "10", "the full checker on the GD example delivers the four analysis sheets with no error "
      "value, and their figures equal an independent calculation: the probability-weighted value, the gain and "
      "loss around the price and the two break-even probabilities from the checker's own runs and the example's "
      "probabilities; the implied terminal growth and the implied cost of equity, each put back into the model's "
      "own cell, return the price; the multiples from price, shares and earnings; the return on equity, cash "
      "conversion, accruals and the other scan figures from the model file's reported figures; every scan result "
      "from the fixed thresholds; the sheets follow the model when a switch is flipped; and an edited case input "
      "marks the saved scenario runs out of date (v2.5.1)", recalc=True)
def recalc_analysis(S):
    import openpyxl
    import analysis as A
    import build_workbook as B
    import verify_model as V
    d = os.path.join(S.tmp, "recalc_analysis")
    os.makedirs(d, exist_ok=True)
    m = _gd_model(S)
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    dump_yaml(m, model)
    t0 = time.monotonic()
    rc, o = S.py("verify_model.py", model, out, "--budget", "0")
    took = time.monotonic() - t0
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    need(rc == 0 and rep["status"].startswith("PASSED"), f"exit {rc}, {rep['status']}: {o[-300:]}")
    for name in ("Scenario probabilities", "Scenarios sheet reads the checked runs",
                 "Price Implied agrees with the checker's own solve",
                 "The delivered workbook is the one that was checked", "Charts are in the workbook"):
        need(items(rep, "PASS", name), f"no passed `{name}` line in the report")
    need("Probability-weighted value" in rep["facts"] and "Earnings quality scan (report only)" in rep["facts"],
         "no analysis facts in the report")
    wb = openpyxl.load_workbook(out, data_only=True)
    need(wb.sheetnames == SHEET_ORDER_23, f"sheets are {wb.sheetnames}")
    errors = [f"{t}!{c.coordinate} {c.value}" for t in ANALYSIS_SHEETS for row in wb[t].iter_rows() for c in row
              if isinstance(c.value, str) and re.match(r"#(DIV/0!|N/A|NAME\?|REF!|VALUE!|NUM!|NULL!)|Err:", c.value)]
    need(not errors, f"error values on the analysis sheets: {errors[:6]}")
    b = B.Builder(_gd_model(S))                         # a build of its own, for the row map of every sheet
    b.build(os.path.join(d, "rows.xlsx"))
    D = b.rows["DCF"]
    dcf = wb["DCF"]
    price, value, target = (dcf.cell(D[k], 2).value for k in ("Current price", "Value per share", "12-month target"))
    ke, g, shares = (dcf.cell(D[k], 2).value for k in ("Cost of equity", "Terminal growth rate",
                                                       "Shares, current (millions)"))

    def row(title, start, first=False):
        ws = part(wb, title)                            # v2.3: the rows of one part of a shared sheet
        names = {r: str(ws.cell(r, 1).value or "") for r in range(ws.first, ws.max_row + 1)}
        hit = [r for r, k in names.items() if k == start] or [r for r, k in names.items() if k.startswith(start)]
        need(len(hit) == 1 or (first and hit), f"{title}: {len(hit)} rows start with {start!r}")
        return hit[0]

    def close(a, b_, what, tol=1e-9):
        need(isinstance(a, (int, float)) and abs(a - b_) <= tol * max(1.0, abs(b_)), f"{what}: the sheet says {a}, "
             f"an independent calculation {b_}")

    # ---- Scenarios against the checker's runs and the example's probabilities
    with open(os.path.join(d, "GD model.scenarios.json"), encoding="utf-8") as fh:
        runs = json.load(fh)["runs"]
    sc = part(wb, "Scenarios")
    p = m["scenarios"]["probabilities"]
    v = {"bear": runs["all bear"]["value"], "base": value, "bull": runs["all bull"]["value"]}
    t = {"bear": runs["all bear"]["target"], "base": target, "bull": runs["all bull"]["target"]}
    order = ("bear", "base", "bull")
    rp, rv, rt = row("Scenarios", "Probability"), row("Scenarios", "Value per share"), \
        row("Scenarios", "12-month value per share")
    need(rp == b.scen["p"] and rv == b.scen["v"], "the Scenarios rows moved between two builds of one model")
    for j, k in enumerate(order):
        close(sc.cell(rp, 2 + j).value, p[k], f"{k} probability")
        close(sc.cell(rv, 2 + j).value, v[k], f"{k} value")
        close(sc.cell(rt, 2 + j).value, t[k], f"{k} 12-month value")
        close(sc.cell(row("Scenarios", "Value against the price"), 2 + j).value, v[k] / price - 1,
              f"{k} value against the price")
    ev = sum(p[k] * v[k] for k in order)
    close(sc.cell(rv, 5).value, ev, "probability-weighted value")
    close(sc.cell(rt, 5).value, sum(p[k] * t[k] for k in order), "probability-weighted 12-month value")
    close(sc.cell(row("Scenarios", "Probability-weighted value per share"), 2).value, ev, "weighted value, restated")
    up = sum(p[k] * (v[k] - price) for k in order if v[k] > price)
    down = sum(p[k] * (price - v[k]) for k in order if v[k] < price)
    need(up > 0 and down > 0, "the GD example should have a case on each side of the price")
    close(sc.cell(row("Scenarios", "Gain where a case is above the price"), 2).value, up, "weighted gain")
    close(sc.cell(row("Scenarios", "Loss where a case is below the price"), 2).value, down, "weighted loss")
    close(sc.cell(row("Scenarios", "Weighted gain for each dollar"), 2).value, up / down, "gain for each dollar of loss")
    close(sc.cell(row("Scenarios", "Probability that the value is above the price"), 2).value,
          sum(p[k] for k in order if v[k] > price), "probability above the price")
    rest = (p["base"] * v["base"] + p["bull"] * v["bull"]) / (p["base"] + p["bull"])
    be_bear = (rest - price) / (rest - v["bear"])
    close(sc.cell(row("Scenarios", "Bear probability at which"), 2).value, be_bear, "break-even bear probability")
    check = be_bear * v["bear"] + (1 - be_bear) * rest                 # at that probability the weighted value is the price
    need(abs(check - price) < 1e-9, f"the break-even bear probability gives {check}, not the price {price}")
    low = (p["bear"] * v["bear"] + p["base"] * v["base"]) / (p["bear"] + p["base"])
    be_bull = (price - low) / (v["bull"] - low)
    close(sc.cell(row("Scenarios", "Bull probability at which"), 2).value, be_bull, "break-even bull probability")
    said_ev = rep["facts"]["Probability-weighted value"]
    need(f"{ev:,.2f}" in said_ev and "bull 20%, base 55%, bear 25%" in said_ev, f"the report says {said_ev}")
    inc = wb["Income Statement"]
    rev_row = next(b.rows["IS"][ln["name"]] for ln in m["income_statement"]["lines"] if ln.get("role") == "revenue")
    ni_row = b.rows["IS"][m["income_statement"]["net_income_line"]]
    final = b.fcols[-1]
    for label, key, base_is in (("Revenue, ", "revenue", inc.cell(rev_row, final).value),
                                ("Net income, ", "net_income", inc.cell(ni_row, final).value)):
        r = row("Scenarios", label)
        close(sc.cell(r, 2).value, runs["all bear"]["case"][key], f"bear case {key}")
        close(sc.cell(r, 4).value, runs["all bull"]["case"][key], f"bull case {key}")
        close(sc.cell(r, 3).value, base_is, f"base case {key} against the Income Statement", tol=1e-9)
        need(sc.cell(r, 2).value < sc.cell(r, 3).value < sc.cell(r, 4).value, f"{key}: bear, base and bull are not "
             f"in order")
    for lab in dict.fromkeys(ln["param"]["switch"] for ln in _switched(m)):
        r = row("Scenarios", lab)
        close(sc.cell(r, 2).value, runs[f"{lab} bear"]["value"], f"{lab} bear, alone")
        close(sc.cell(r, 4).value, runs[f"{lab} bull"]["value"], f"{lab} bull, alone")
    text = " | ".join(str(c.value) for row_ in sc.iter_rows(min_col=1, max_col=1) for c in row_ if c.value)
    need("Current: the base value and the case inputs match the build" in text, "the Scenarios sheet does not say it is current")
    # ---- Price Implied: each implied figure, put back into the model's own cell, returns the price
    pi = part(wb, "Price Implied")
    g_imp = pi.cell(row("Price Implied", "Terminal growth, with the cost of equity held"), 2).value
    k_imp = pi.cell(row("Price Implied", "Cost of equity, with terminal growth held"), 2).value
    need(isinstance(g_imp, float) and isinstance(k_imp, float) and (g_imp < g) == (price < value)
         and (k_imp > ke) == (price < value), f"implied growth {g_imp} and cost of equity {k_imp} against the "
         f"model's {g} and {ke}, price {price}, value {value}")
    close(pi.cell(row("Price Implied", "Check: the formula used for the solves"), 2).value, value, "tie to the DCF value")
    back = {}
    for name, key, x in (("growth", "Terminal growth rate", g_imp), ("cost of equity", "Cost of equity", k_imp)):
        path = os.path.join(d, f"implied_{key.split()[0].lower()}.xlsx")
        w2 = openpyxl.load_workbook(out)
        w2["DCF"].cell(D[key], 2).value = x
        w2.save(path)
        V.recalc(path)
        got = openpyxl.load_workbook(path, data_only=True)["DCF"].cell(D["Value per share"], 2).value
        need(abs(got - price) < 0.005, f"with the implied {name} {x:.4%} in the model's own cell the value is "
             f"{got:.2f}, not the price {price:.2f}")
        back[name] = got
    close(pi.cell(row("Price Implied", "Every year's FCFE"), 2).value, price / value - 1, "the one-factor scale")
    ni_last, ni_f0 = inc.cell(ni_row, b.last_h).value, inc.cell(ni_row, b.fcols[0]).value
    close(pi.cell(row("Price Implied", f"Price / earnings, {b.hist[-1]}"), 2).value, price * shares / ni_last,
          "price / earnings on the last reported year")
    close(pi.cell(row("Price Implied", f"Price / earnings, {b.fcst[0]}"), 2).value, price * shares / ni_f0,
          "price / earnings on the first forecast year")
    close(pi.cell(row("Price Implied", f"Price / earnings, {b.hist[-1]}"), 3).value, value * shares / ni_last,
          "value / earnings on the last reported year")
    cfs = dcf.parent["Derived Cash Flow"]           # v2.5: the terminal year is the Derived Cash Flow's last column
    tv = cfs.cell(b.rows["CF"]["FCFE"], b.cf_terminal_col).value / (ke - g)
    close(pi.cell(row("Price Implied", "Terminal value at the end of"), 2).value, tv, "terminal value")
    close(pi.cell(row("Price Implied", "Terminal value / net income"), 2).value, tv / inc.cell(ni_row, final).value,
          "exit multiple")
    # ---- Returns and Earnings Quality against the model file's own reported figures
    def reported(section, pick):
        ln = next(x for x in m[section]["lines"] if pick(x))
        return [float(x) for x in (ln.get("reported") or ln.get("history"))]

    net = reported("income_statement", lambda x: x["name"] == m["income_statement"]["net_income_line"])
    revenue = reported("income_statement", lambda x: x.get("role") == "revenue")
    pretax = reported("income_statement", lambda x: x.get("role") == "pretax_income")
    tax = reported("income_statement", lambda x: x.get("role") == "tax")
    equity = [sum(col) for col in zip(*[ln["history"] for ln in m["balance_sheet"]["lines"]
                                        if ln.get("kind") == "equity"])]
    bs = wb["Balance Sheet"]
    assets = [bs.cell(b.rows["BS"][m["balance_sheet"]["total_assets_line"]], c).value for c in b.hcols]
    cfo = reported("cash_flow_history", lambda x: x.get("forecast") == "{CF:Cash from operating activities}")
    capex = [abs(x) for x in reported("cash_flow_history", lambda x: "{Sch:Capital expenditures}" in
                                      str(x.get("forecast")))]
    sbc = reported("cash_flow_history", lambda x: x["name"] == "Equity-based compensation")
    rt, lh = part(wb, "Returns"), b.last_h
    close(rt.cell(row("Returns", "Return on equity (net income"), lh).value, net[-1] / ((equity[-1] + equity[-2]) / 2),
          "return on equity, last reported year")
    close(rt.cell(row("Returns", "Return on assets"), lh).value, net[-1] / ((assets[-1] + assets[-2]) / 2),
          "return on assets, last reported year")
    close(rt.cell(row("Returns", "Net margin", first=True), lh).value, net[-1] / revenue[-1],
          "net margin, last reported year")
    close(rt.cell(row("Returns", "Effective tax rate"), lh).value, abs(tax[-1]) / pretax[-1], "effective tax rate")
    close(rt.cell(row("Returns", "The three multiplied"), lh).value,
          rt.cell(row("Returns", "Return on equity (net income"), lh).value, "margin x turnover x leverage")
    f0 = b.fcols[0]
    eq_f0 = sum(bs.cell(b.rows["BS"][ln["name"]], f0).value for ln in m["balance_sheet"]["lines"]
                if ln.get("kind") == "equity")
    close(rt.cell(row("Returns", "Return on equity (net income"), f0).value, ni_f0 / ((eq_f0 + equity[-1]) / 2),
          "return on equity, first forecast year")
    close(rt.cell(row("Returns", "Cost of equity (the model's"), lh).value, ke, "the cost of equity on Returns")
    eq, q = part(wb, "Earnings Quality"), b.eq_scan["rows"]
    need(len(cfo) >= 3 and len(net) >= 3, f"the example carries {len(cfo)} years of reported cash flow")
    mine = {"conv": sum(cfo[-3:]) / sum(net[-3:]),
            "accr": (net[-1] - cfo[-1]) / ((assets[-1] + assets[-2]) / 2),
            "fcf": (sum(cfo[-3:]) - sum(capex[-3:])) / sum(net[-3:]),
            "sbc": sbc[-1] / cfo[-1]}
    for key, want in mine.items():
        close(eq.cell(q[key], 2).value, want, f"scan figure `{key}`")
    words, measured = [], 0
    for key, worse_high, clear, flag in A.SCAN:
        fig, word = eq.cell(q[key], 2).value, eq.cell(q[key], 6).value
        if not isinstance(fig, (int, float)):
            need(word == "n/a", f"scan `{key}` has no figure and reads {word}")
            continue
        measured += 1
        if worse_high:
            want = "Clear" if fig < clear else "Watch" if fig < flag else "Flag"
        else:
            want = "Clear" if fig >= clear else "Watch" if fig >= flag else "Flag"
        need(word == want, f"scan `{key}`: {fig:.4f} reads {word}, the thresholds say {want}")
        words.append(word)
    flags, watches = words.count("Flag"), words.count("Watch")
    overall = "Flag" if flags >= 2 else "Watch" if flags + watches / 2 >= 1 else "Clear"
    overall = f"{overall}, {measured} of {len(A.SCAN)} measured"          # v2.4: the result names its count
    need(eq.cell(*b.eq_scan["overall"]).value == overall, f"overall {eq.cell(*b.eq_scan['overall']).value}, "
         f"{overall} from {flags} flag(s) and "
         f"{watches} watch(es)")
    need(f"overall {overall}" in rep["facts"]["Earnings quality scan (report only)"],
         f"the report says {rep['facts']['Earnings quality scan (report only)']}")
    # ---- live: set the first switch to bull and the sheets follow the model
    first = next(iter(b.switch_label_row))
    flipped = os.path.join(d, "flipped.xlsx")
    w2 = openpyxl.load_workbook(out)
    w2["Cover"].cell(b.switch_label_row[first], V.SW_COL).value = 1
    w2.save(flipped)
    V.recalc(flipped)
    wf = openpyxl.load_workbook(flipped, data_only=True)
    new_value = wf["DCF"].cell(D["Value per share"], 2).value
    need(new_value > value + 0.5, f"{first} set to bull: value {new_value}")
    sf, pf = part(wf, "Scenarios"), part(wf, "Price Implied")
    close(sf.cell(rv, 3).value, value, "the base value as of build stays as written")
    text = " | ".join(str(c.value) for row_ in sf.iter_rows(min_col=1, max_col=1) for c in row_ if c.value)
    need("The model has changed since the as-of-build figures were written" in text,
         "after a switch was flipped the Scenarios sheet still says it is current")
    # v2.3: the delivered Scenarios part carries the runs, so Price Implied starts lower than in the row-map build
    shift = pf.first - b.risk_layout["Implied"].r0 - 1
    close(pf.cell(b.implied["value"] + shift, 2).value, new_value, "Price Implied follows the model's value")
    close(pf.cell(b.implied["tie"] + shift, 2).value, new_value, "the solves' value formula follows the model")
    g_new = pf.cell(b.implied["g"] + shift, 2).value
    need(isinstance(g_new, float) and g_new < g_imp, f"a higher value should need less growth to reach the price: "
         f"implied growth {g_imp} before, {g_new} after")
    # ---- v2.5.1 (outside review of the Stryker runs: a bear growth cut from 6% to 3% left the saved scenarios
    # reading "Current"): an edited bull, base or bear input, every switch left at base, marks the saved runs out of
    # date on Scenarios, Stress Tests and Charts, while the value itself does not move
    def marks(wbk):
        cells = [str(c.value) for t in ("Scenarios", "Stress Tests", "Charts") for row_ in wbk[t].iter_rows()
                 for c in row_ if isinstance(c.value, str)]
        return (sum(x.startswith("Current: the base value and the case inputs match") for x in cells),
                sum("has changed since" in x for x in cells))
    need(marks(wb) == (3, 0), f"the delivered workbook's markers (current, changed): {marks(wb)}")
    sk, nm, _ = b.switches[0]
    edited = os.path.join(d, "edited.xlsx")
    w3 = openpyxl.load_workbook(out)
    cell = w3[B.TITLES[sk]].cell(b.rows[sk][("bear", nm)], b.fcols[0])
    was = cell.value
    cell.value = was / 2 if isinstance(was, (int, float)) and was else -0.01
    w3.save(edited)
    V.recalc(edited)
    we = openpyxl.load_workbook(edited, data_only=True)
    close(we["DCF"].cell(D["Value per share"], 2).value, value, "a bear input edit leaves the base value")
    need(marks(we) == (0, 3), f"after the {nm} bear input was edited ({was} to {cell.value}) the markers "
         f"(current, changed) are {marks(we)}")
    return (f"PASSED in {took:.0f}s; weighted value {ev:.2f} at bull {p['bull']:.0%} / base {p['base']:.0%} / bear "
            f"{p['bear']:.0%}, break-even bear probability {be_bear:.1%}; implied growth {g_imp:.2%} and implied "
            f"cost of equity {k_imp:.2%} each return {price:.2f} in the model's own cells ({back['growth']:.2f}, "
            f"{back['cost of equity']:.2f}); return on equity {net[-1] / ((equity[-1] + equity[-2]) / 2):.1%}, cash "
            f"conversion {mine['conv']:.1%}; {measured} scan results follow the thresholds, overall {overall}; "
            f"{first} set to bull moves the value to {new_value:.2f} and the sheets follow; an edited {nm} bear "
            f"input marks all three saved-run markers out of date")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--old", help="an older copy of the skill (its equity-research folder) to run the same cases on")
    ap.add_argument("--recalc", action="store_true", help="the recalculation suite (needs LibreOffice)")
    ap.add_argument("-k", action="append", help="only cases whose name contains this text (may be repeated)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--skill", default=SKILL, help="the skill folder to test (default: the one beside tests/)")
    ap.add_argument("--report", help="also write the results as JSON to this file")
    ap.add_argument("--worker", help=argparse.SUPPRESS)
    ap.add_argument("--json", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.worker:
        return worker(a)
    if a.list:
        for c in CASES:
            print(f"{'recalc ' if c['recalc'] else 'offline'}  section {c['section']:<3} {c['name']}: {c['what']}")
        return 0
    if a.recalc and not (shutil.which("soffice") or shutil.which("libreoffice")):
        print("The recalculation suite needs LibreOffice (soffice) and it is not installed here. Nothing was "
              "recalculated; no workbook was verified.")
        return 4
    with tempfile.TemporaryDirectory(prefix="ertests_main_") as tmp:
        new = run_version(os.path.abspath(a.skill), a, tmp, "this version")
        old = run_version(os.path.abspath(a.old), a, tmp, "old version") if a.old else None
    what = {c["name"]: c for c in CASES}
    by_old = {r["name"]: r for r in (old or {}).get("results", [])}
    print()
    print(f"{'recalculation suite' if a.recalc else 'offline cases'}: version {version_of(a.skill)}"
          + (f" against {version_of(a.old)}" if a.old else ""))
    fixed = same = 0
    for r in new["results"]:
        o = by_old.get(r["name"])
        mark = "PASS" if r["ok"] else "FAIL"
        omark = "" if o is None else ("  (old: PASS)" if o["ok"] else "  (old: FAIL)")
        print(f"[{mark}] section {what[r['name']]['section']:<3} {r['name']}{omark}")
        print(f"         shows: {what[r['name']]['what']}")
        print(f"         {'evidence' if r['ok'] else 'FAILED'}: {r['detail']}")
        if o is not None and not o["ok"]:
            print(f"         old version: {o['detail'].splitlines()[0][:400]}")
            fixed += r["ok"]
        elif o is not None:
            same += r["ok"]
    bad = [r for r in new["results"] if not r["ok"]]
    print()
    if a.recalc and new.get("builds"):
        print("Values on the frozen demo packs (recalculated, full checker)" + (", before and after" if old else ""))
        for t, row in new["builds"].items():
            o = (old or {}).get("builds", {}).get(t)
            if o:
                print(f"  {t}: value {o['value']:.2f} -> {row['value']:.2f}; target {o['target']:.2f} -> "
                      f"{row['target']:.2f}; Ke {o['ke']:.2f}% -> {row['ke']:.2f}%; rating {o['rating']} -> "
                      f"{row['rating']}; {o['status']} -> {row['status']}")
                print(f"      all bull / all bear {o['bull_bear']} -> {row['bull_bear']}")
                print(f"      today's premium: {o['today']} -> {row['today']}")
                print(f"      terminal: {o['terminal']} -> {row['terminal']}")
                print(f"      reverse DCF: {o['reverse']} -> {row['reverse']}")
            else:
                print(f"  {t}: value {row['value']:.2f}; target {row['target']:.2f}; Ke {row['ke']:.2f}%; "
                      f"{row['rating']}; {row['status']}; all bull / all bear {row['bull_bear']}")
        print()
    print(f"{len(new['results']) - len(bad)} of {len(new['results'])} cases pass on this version"
          + (f"; {fixed} of them fail on the old version, {same} pass on both" if old else ""))
    if bad:
        print("FAILED: " + ", ".join(r["name"] for r in bad))
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"this": new, "old": old, "version": version_of(a.skill),
                       "old_version": version_of(a.old) if a.old else None}, fh, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
