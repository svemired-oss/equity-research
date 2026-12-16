"""Rules that the draft, the compiler and the checker must read the same way (v1.13).

Two runs of one company answered the lead-beta tests in opposite ways (CRM, Dec 8 2026) because the tests were
yes/no questions with no figures behind them. Here they are computed from the model's own history, so every run
starts from the same answer; Claude may still answer differently, with `lead_tests_reason` (a judgement, shown as a
warning). Sravan's rule (Dec 8 2026): the company's own past beta leads for a stable, mature business; the sector
beta leads when the business or its debt has changed, or the price history is short; the forward beta is a cross-check.
"""

import re

GROWTH_LIMIT = 0.10      # revenue growing or shrinking faster than 10% a year over the history is not "stable, mature"
DEBT_CHANGE = 0.50       # debt more than 50% above or below its level three years earlier
REVENUE_JUMP = 0.25      # revenue up or down more than 25% in one year (a deal or a disposal)
MONTHS_NEEDED = 60       # five years of month-end prices behind the historical beta
PREMIUM_MAX_AGE = 45     # days: Damodaran restates the implied premium on the first of each month


def _nums(xs):
    return [x for x in (xs or []) if isinstance(x, (int, float)) and not isinstance(x, bool)]


def lead_tests_auto(revenue, net_income, debt, assets, months):
    """(tests, evidence): tests = {stable_mature, business_or_debt_changed}. `revenue`, `net_income`, `assets` are
    history lists (oldest first); `debt` is total debt for the history years plus, when known, the first two
    forecast years. Missing data makes a test None (Claude answers it)."""
    rev, ni, dbt = _nums(revenue), _nums(net_income), _nums(debt)
    ev = []
    stable = None
    if len(rev) >= 3 and rev[0] > 0 and rev[-1] > 0:
        cagr = (rev[-1] / rev[0]) ** (1 / (len(rev) - 1)) - 1
        prof = bool(ni) and all(v > 0 for v in ni)
        long_enough = months is None or months >= MONTHS_NEEDED
        stable = abs(cagr) <= GROWTH_LIMIT and prof and long_enough
        ev.append(f"revenue {cagr:+.1%} a year over {len(rev)} years (limit {GROWTH_LIMIT:.0%}); "
                  f"profit {'positive every year' if prof else 'not positive every year'}; "
                  f"{months if months is not None else 'unknown'} months of prices (need {MONTHS_NEEDED})")
    changed = None
    if len(rev) >= 2:
        jumps = [b / a - 1 for a, b in zip(rev, rev[1:]) if a > 0]
        big = [j for j in jumps if abs(j) > REVENUE_JUMP]
        short = months is not None and months < MONTHS_NEEDED
        debt_moved, dtxt = False, "no debt figures"
        if len(dbt) >= 4:
            a_last = _nums(assets)[-1] if _nums(assets) else None
            worst = 0.0
            for i in range(3, len(dbt)):
                old, new = dbt[i - 3], dbt[i]
                material = a_last is None or max(old, new) >= 0.10 * a_last
                if material and max(old, new) > 0:
                    ch = (new - old) / old if old > 0 else 1.0
                    if abs(ch) > abs(worst):
                        worst = ch
            debt_moved = abs(worst) > DEBT_CHANGE
            dtxt = f"largest 3-year change in debt {worst:+.0%} (limit {DEBT_CHANGE:.0%})"
        changed = bool(big) or debt_moved or short
        ev.append(dtxt + f"; largest one-year revenue move {max(jumps, key=abs, default=0):+.0%} "
                         f"(limit {REVENUE_JUMP:.0%})" + ("; short price history" if short else ""))
    return {"stable_mature": stable, "business_or_debt_changed": changed}, "; ".join(ev)


def lead_from(tests):
    st, ch = tests.get("stable_mature"), tests.get("business_or_debt_changed")
    if not isinstance(st, bool) or not isinstance(ch, bool):
        return None
    return "historical" if st and not ch else "comparable"


def analyst_estimates(ar):
    """(low, high, problems) from `analyst_range.estimates: [{who, value, kind: ke|wacc, asof, source}]`. Two runs of
    CAT cited 11-14% and 7.4-10.5% (Dec 8 2026): a range typed from memory or inferred from price targets. Now each
    figure is listed with who published it, and the range is the lowest and highest cost of equity listed."""
    est = (ar or {}).get("estimates")
    if not isinstance(est, list) or not est:
        return None, None, ["list each published figure: `analyst_range.estimates: [{who, value, kind: ke, asof, "
                            "source}, ...]` (kind `ke` for a cost of equity, `wacc` for a WACC); at least two"]
    prob, ke = [], []
    for i, e in enumerate(est):
        if not isinstance(e, dict):
            prob.append(f"estimates[{i}]: expected a mapping")
            continue
        v = e.get("value")
        if not isinstance(v, (int, float)) or not 0.02 <= v <= 0.25:
            prob.append(f"estimates[{i}]: value must be a rate such as 0.085")
        if str(e.get("kind", "")).lower() not in ("ke", "wacc"):
            prob.append(f"estimates[{i}]: kind must be ke or wacc")
        for f in ("who", "asof", "source"):
            if not str(e.get(f, "") if e.get(f) is not None else "").strip():
                prob.append(f"estimates[{i}]: no {f}")
        if isinstance(v, (int, float)) and str(e.get("kind", "")).lower() == "ke":
            ke.append(v)
    if len(est) < 2:
        prob.append("at least two published figures are needed")
    if not ke and not prob:
        ke = [e["value"] for e in est]          # only WACC figures found: the range is the WACC range (Ke sits above)
    return (min(ke), max(ke), prob) if ke else (None, None, prob)


# ---------------------------------------------------------------- v1.15: terminal anchors and standard sources
RETURN_CAP = 0.40        # no company is assumed to earn more than this on new equity forever
RETURN_BAND = 0.03       # a terminal return within 3 points of the anchor needs no further explanation
GROWTH_FAST = 0.06       # 5-year revenue growth at or above this (and no down year) supports 3.0% instead of 2.5%
KE_SOURCES = ("valueinvesting.io", "alphaspread", "gurufocus")       # looked up on every run, in this order
# S&P 500 long-term EPS growth: one series, LSEG I/B/E/S "LTEG" as Yardeni Research charts it (v2.4: on Dec 14 2026
# two runs used 20.2% and a third 13% from another publisher on the same day; a second series is not a fallback)
GROWTH_SOURCES = ("yardeni", "lseg", "i/b/e/s", "ibes")


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def terminal_return_anchor(roe_median, ke):
    """The starting point for the return on new equity in the terminal year, and the reason for it. Two runs of one
    company chose 18% and 25% (UPS), 20% and 15% (CRM), 45% and 60% (AAPL) from the same filings. The anchor is
    halfway between the cost of equity (what new investment earns once every advantage is competed away) and the
    company's own 5-year median return on equity, the median held between the cost of equity and 40%. It is a
    starting point: Claude moves off it for a named reason, and the checker shows the distance."""
    if not isinstance(ke, (int, float)) or not isinstance(roe_median, (int, float)):
        return None, ""
    held = min(max(roe_median, ke), RETURN_CAP)
    a = round((ke + held) / 2, 3)
    how = (f"halfway between the cost of equity {ke:.1%} and the 5-year median return on equity {roe_median:.1%}"
           + (f" (held at {held:.1%})" if abs(held - roe_median) > 0.0005 else ""))
    return a, how


def terminal_growth_anchor(revenue):
    """2.5%, or 3.0% for a company whose revenue grew at least 6% a year over the history with no down year."""
    rev = [v for v in revenue if isinstance(v, (int, float))]
    if len(rev) < 3 or rev[0] <= 0 or rev[-1] <= 0:
        return 0.025, "2.5%: too little revenue history to support more"
    g = (rev[-1] / rev[0]) ** (1 / (len(rev) - 1)) - 1
    down = any(b < a for a, b in zip(rev, rev[1:]))
    # v1.16 (DAL live): growth measured from a collapsed year is a recovery, not a rate the business sustains
    swing = max(abs(b / a - 1) for a, b in zip(rev, rev[1:]) if a > 0)
    if swing > REVENUE_JUMP:
        return 0.025, (f"2.5%: revenue moved {swing:.0%} in one year of the history (a rebound or a deal), so its "
                       f"{g:.1%} a year is not a steady rate (3.0% needs at least {GROWTH_FAST:.0%}, no down year and "
                       f"no yearly move above {REVENUE_JUMP:.0%})")
    if g >= GROWTH_FAST and not down:
        return 0.03, (f"3.0%: revenue grew {g:.1%} a year over {len(rev)} years with no down year "
                      f"(at least {GROWTH_FAST:.0%} supports 3.0%)")
    return 0.025, (f"2.5%: revenue grew {g:.1%} a year over {len(rev)} years"
                   + (" with a down year" if down else "") + f" (3.0% needs at least {GROWTH_FAST:.0%} and no down year)")


def standard_sources(names, wanted):
    """How many of the standard sources appear among the cited names."""
    low = " | ".join(str(n).lower() for n in names)
    return [w for w in wanted if w in low]


# ---------------------------------------------------------------- v1.16
PREMIUM_BASIS = "adjusted payout"   # Damodaran's home page gives five implied premiums each month; this is the first
MATERIAL_STAKE = 0.02               # a stake below 2% of value per share is not worth a line (rule 0.19a)
MARGIN_BAND = 0.01                  # final-year operating margin more than 1 point outside the 5-year range
YEAR1_OI_BAND = 0.10                # year-1 operating income more than 10% from what the 10-Q implies
BUYBACK_BURST = 2.0                 # year-1 buybacks above twice the larger of the 10-Q pace and the 3-year average
PLUG_SHARE = 0.05                   # `Corporate and eliminations` above 5% of revenue hides a business
STAKE_INCOME = (r"equity (method|in (the )?(net )?(earnings|income|loss))|(income|loss|earnings)[^|]{0,30}equity "
                r"(method|affiliates|investees)|(gains?|loss(es)?)[^|]{0,25}(strategic |equity )?(investments?|"
                r"securities)|investment (income|gains?)")


def premium_headline(et):
    """Today's premium is one published figure, not a choice. On Dec 8 2026 eight runs used 4.62%, 4.23%, 4.30%
    (another site) and 3.97%: Damodaran's page lists five implied premiums for the same date. The rule: the first one,
    'Trailing 12 month, with adjusted payout', with the line copied. Returns (ok, problem)."""
    v, q = (et or {}).get("value"), str((et or {}).get("quote", "") or "")
    if not isinstance(v, (int, float)):
        return False, ""
    shown = f"{v * 100:.2f}"
    if PREMIUM_BASIS in q.lower() and re.search(re.escape(shown) + r"\s*%?\s*\(?\s*trailing 12 month,? with adjusted",
                                                q, re.I):
        return True, ""
    return False, ("copy into `erp_today.quote` the line from Damodaran's home page (pages.stern.nyu.edu/~adamodar, "
                   "'Implied ERP on <first of this month> = X% (Trailing 12 month, with adjusted payout); ...') and "
                   f"use that first figure; the quote must show {shown}% followed by '(Trailing 12 month, with "
                   "adjusted payout)'. The page lists four other premiums for the same date; they are not the one")


VOLUME_HINTS = (
    ((4512, 4513, 4522), "available seat miles x passenger revenue per available seat mile (operating statistics in "
                         "the 10-K and each earnings release)"),
    ((4210, 4213, 4215), "packages or shipments per day x revenue per piece"),
    ((4011,), "carloads x revenue per carload"),
    ((1311, 1381, 1382, 1389, 2911), "production or sales volumes (barrels of oil equivalent a day, refinery "
                                     "throughput) x the realised price or margin per barrel"),
    ((1000, 1040, 1220, 1221), "tonnes or ounces sold x the realised price"),
    ((3711, 3713, 3715, 3716), "vehicles delivered x revenue per vehicle"),
    ((3571, 3572, 3663, 3651), "units shipped x the average selling price"),
    ((4812, 4813, 4841, 4899), "subscribers x revenue per subscriber"),
    ((5812, 5810), "restaurants x sales per restaurant (or comparable sales and new openings)"),
    (tuple(range(5200, 5400)) + tuple(range(5600, 5700)) + (5411, 5412, 5912, 5940, 5945, 5990),
     "stores (or square feet, or members) x sales per store"),
    ((7011, 7990, 7996), "rooms, visits or passenger days x revenue per unit"),
    ((7372, 7370, 7374), "customers, seats or subscriptions x revenue per customer (or remaining performance "
                         "obligation converting to revenue)"),
    ((2080, 2082, 2086), "cases or unit volume x price and mix (the 10-K gives the volume change)"),
    ((2111,), "sticks or units shipped x price"),
    ((3021, 2300, 2320, 3140), "units x the average selling price, or stores and digital orders x revenue per order"),
)


def volume_hint(sic):
    """The volume figure companies in this industry report, to start the volume x price build from."""
    try:
        sic = int(sic)
    except (TypeError, ValueError):
        return ""
    return next((h for codes, h in VOLUME_HINTS if sic in codes), "")


# ---------------------------------------------------------------- v1.21: forecast period ends and DCF weights
# Outside review of v1.18 (Dec 13 2026). The DCF dated each forecast year DATE(label year, month, day of the SEC
# "fiscal year end" field). Home Depot calls the year ended February 1, 2026 "fiscal 2025", so its first forecast
# year (2026E) was dated January 31, 2026: one day BEFORE the last reported year end, every period a year early,
# and a full year of cash flow counted with 54 days of it left (value $199.61; with the dates right, $181.88).
# Forecast years now end one fiscal year after the last reported year end, each on the company's own convention.
import calendar as _cal
import datetime as _dt

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _month_end(year, month):
    return _dt.date(year, month, _cal.monthrange(year, month)[1])


def _nearest_weekday(anchor, weekday):
    """The `weekday` nearest to the date `anchor` (three days either side)."""
    back = (anchor.weekday() - weekday) % 7
    return anchor - _dt.timedelta(days=back) if back <= 3 else anchor + _dt.timedelta(days=7 - back)


def _last_weekday(anchor, weekday):
    return anchor - _dt.timedelta(days=(anchor.weekday() - weekday) % 7)


def period_end_convention(hist_ends):
    """How the company ends its fiscal year, read from its reported year ends (ISO dates or dates).
    Returns (kind, detail) where kind is 'fixed' (same month and day), 'month_end', 'nearest' or 'last' (a 52/53-week
    year ending on the weekday nearest to, or last on or before, a month end), or 'weeks' (none of these fits)."""
    ends = sorted(_dt.date.fromisoformat(str(e)[:10]) for e in hist_ends)
    if not ends:
        return "fixed", {"month": 12, "day": 31}
    last = ends[-1]
    if all(e == _month_end(e.year, e.month) for e in ends) and len({e.month for e in ends}) == 1:
        return "month_end", {"month": last.month}
    if len({(e.month, e.day) for e in ends}) == 1:
        return "fixed", {"month": last.month, "day": last.day}
    if len({e.weekday() for e in ends}) == 1 and len(ends) >= 2:
        wd = last.weekday()
        # the month whose end the year ends near: the month end closest to the latest year end
        cands = [_month_end(last.year, last.month)]
        prev = last.replace(day=1) - _dt.timedelta(days=1)
        cands.append(prev)
        anchor = min(cands, key=lambda d: abs((d - last).days))
        for kind, fn in (("nearest", _nearest_weekday), ("last", _last_weekday)):
            def at(e, fn=fn):
                # the anchor month end in the year that puts it closest to e
                opts = [_month_end(y, anchor.month) for y in (e.year - 1, e.year, e.year + 1)]
                return fn(min(opts, key=lambda d: abs((d - e).days)), wd)
            if all(at(e) == e for e in ends):
                return kind, {"month": anchor.month, "weekday": wd}
    return "weeks", {"weekday": last.weekday()}


def project_period_ends(hist_ends, n):
    """The next n fiscal year ends after the last reported one, on the company's own convention, and a sentence
    that says how they were estimated. Never a date on or before the last reported year end."""
    ends = sorted(_dt.date.fromisoformat(str(e)[:10]) for e in hist_ends)
    last = ends[-1]
    kind, d = period_end_convention(ends)
    out = []
    for i in range(1, n + 1):
        if kind == "month_end":
            nxt = _month_end(last.year + i, d["month"])
        elif kind == "fixed":
            try:
                nxt = _dt.date(last.year + i, d["month"], d["day"])
            except ValueError:                       # February 29 in a year without one
                nxt = _month_end(last.year + i, d["month"])
        elif kind in ("nearest", "last"):
            base = out[-1] if out else last
            opts = [_month_end(y, d["month"]) for y in (base.year, base.year + 1, base.year + 2)]
            target = base + _dt.timedelta(days=365)
            anchor = min(opts, key=lambda x: abs((x - target).days))
            nxt = (_nearest_weekday if kind == "nearest" else _last_weekday)(anchor, d["weekday"])
        else:                                        # 52 weeks, 53 when the year end has drifted a week early
            base = out[-1] if out else last
            nxt = base + _dt.timedelta(days=364)
            near = min((_month_end(y, m) for y in (nxt.year - 1, nxt.year) for m in (last.month, (last.month - 2) % 12 + 1)),
                       key=lambda x: abs((x - _dt.date(nxt.year, last.month, min(last.day, 28))).days))
            if (near - nxt).days > 6:
                nxt += _dt.timedelta(days=7)
        out.append(nxt)
    month = _cal.month_name[d["month"]] if "month" in d else ""
    how = {"month_end": f"each fiscal year ends on the last day of {month}",
           "fixed": f"each fiscal year ends on {month} {d.get('day')}",
           "nearest": f"52/53-week year ending on the {WEEKDAYS[d.get('weekday', 0)]} nearest the end of {month}",
           "last": f"52/53-week year ending on the last {WEEKDAYS[d.get('weekday', 0)]} of {month}",
           "weeks": "52-week years counted from the last reported year end (no month-end rule fits the reported "
                    "year ends)"}[kind]
    basis = (f"{how}, read from the {len(ends)} reported year ends ({ends[0].isoformat()} to {last.isoformat()}); "
             f"forecast year ends are estimates until the company reports them")
    return [x.isoformat() for x in out], basis


def dcf_weight(period_end, as_of):
    """(t, weight) for one forecast year at one date, as in the GD V4 and FedEx hand models: t is the years left to
    the period end on a 365-day basis, never negative; the cash flow counted is the part of the year still to come:
    nothing for a year that has ended, all of it for a year wholly ahead, the remaining fraction for the year that
    contains the date."""
    t = max((_dt.date.fromisoformat(str(period_end)[:10]) - _dt.date.fromisoformat(str(as_of)[:10])).days / 365.0, 0.0)
    return t, min(t, 1.0)


# ---------------------------------------------------------------- borrowings and placeholders (v1.21)
# Outside review of v1.18, Dec 13 2026. Deere's balance sheet carries three borrowing lines (63.9 billion in fiscal
# 2025); only "Short-term borrowings" (us-gaap:DebtCurrent, 13.8 billion) was treated as debt, because the other two
# use us-gaap:SecuredDebt and a tag of Deere's own. They were forecast as a share of revenue like a payable, and the
# interest rate was worked out on the short-term line alone (21%). A face-of-balance-sheet liability is borrowed
# money when its concept, in any namespace, or failing that its label, says so.
_BORROW_CONCEPT = re.compile(
    r"Debt|Borrowing|NotesPayable|LoansPayable|CommercialPaper|LineOfCredit|LinesOfCredit|SeniorNotes|"
    r"SeniorLongTermNotes|ConvertibleNotes|ConvertibleLongTermNotes|MediumTermNotes|Debentures|TermLoan|BankLoans|"
    r"NotesAndLoansPayable|LoansAndNotesPayable")
_BORROW_NOT_CONCEPT = re.compile(r"IssuanceCost|InterestPayable|AccruedInterest|Derivative|Guarantee|Deposit|"
                                 r"DebtSecurities|Extinguishment")
_BORROW_LABEL = re.compile(
    r"\b(borrowings?|debt|notes payable|loans payable|loans and notes payable|notes and loans payable|"
    r"commercial paper|term loans?|senior notes|convertible (?:senior )?notes|debentures|credit facilit(?:y|ies)|"
    r"lines? of credit|bank loans?)\b", re.I)
_BORROW_NOT_LABEL = re.compile(r"\b(accrued interest|interest payable|issuance costs?|derivatives?|swaps?|"
                               r"guarantees?|deposits?|debt securities)\b", re.I)
_FINANCE_ARM = re.compile(r"securitiz|financial (services|products)|financing (operations|subsidiar)|"
                          r"captive|credit (company|corporation)", re.I)
_FIN_RECEIVABLE = re.compile(r"financ\w* receivables?|receivables?[^|]{0,30}financ|finance leases? receivable|"
                             r"NotesAndLoansReceivable|FinancingReceivable|securitized", re.I)


def is_borrowing(concept, label):
    """True for a liability line that is borrowed money: debt, borrowings, notes or loans payable, commercial paper,
    credit lines. Accrued interest, debt issuance costs, derivatives and deposits are not. Leases on their own line
    stay outside, as before (a line that combines debt and finance leases counts, as before)."""
    local = (concept or "").split(":")[-1]
    if local and _BORROW_CONCEPT.search(local) and not _BORROW_NOT_CONCEPT.search(local):
        return True
    lab = label or ""
    return bool(_BORROW_LABEL.search(lab)) and not _BORROW_NOT_LABEL.search(lab)


def finance_arm_line(concept, label):
    """A borrowing line that names the finance arm (securitization borrowings, Financial Products debt)."""
    return bool(_FINANCE_ARM.search(f"{(concept or '').split(':')[-1]} {label or ''}"))


def financing_receivable(concept, label):
    """An asset line that is lending to customers (the sign of a captive finance arm)."""
    return bool(_FIN_RECEIVABLE.search(f"{(concept or '').split(':')[-1]} {label or ''}"))


_LEASED_OUT = re.compile(r"equipment on operating leases?|operating leases? equipment|leased to others|"
                         r"PropertySubjectToOrAvailableForOperatingLease|EquipmentOnOperatingLeases", re.I)


def finance_arm_lending(concept, label):
    """An asset line the finance arm funds with borrowings: lending to customers, or equipment leased out to them."""
    return financing_receivable(concept, label) or bool(
        _LEASED_OUT.search(f"{(concept or '').split(':')[-1]} {label or ''}"))


CAPTIVE_SHARE = 0.10     # financing receivables at or above 10% of total assets: the company runs a finance arm
FUNDING_GAP = 0.10       # a finance arm's borrowings and lending part by over 10% of the larger of the two: say why
DEBT_TIE = 0.0005        # two debt figures within 0.05% (or 1 million) are the same figure: rounding only

PLACEHOLDER = re.compile(r"^\W*(tbd|todo|to do|to be (determined|decided|confirmed|added|filled)|tk|tbc|n/?a|none|"
                         r"null|nil|unknown|placeholder|pending|xxx+|\?+|-+|\.+|fill( me)?( in)?|source( here)?|"
                         r"reason( here)?|later|same|see above|ditto)\W*$", re.I)


def blank(v):
    """True when a reason or a source says nothing: missing, YAML null, empty, or a placeholder such as TBD.
    (v1.21: `str(None)` is the text "None", so a null reason used to count as a reason.)"""
    if v is None or isinstance(v, bool):
        return True
    if isinstance(v, (int, float)):
        return False
    if isinstance(v, (list, tuple, set)):
        return all(blank(x) for x in v)
    if isinstance(v, dict):
        return not v
    return bool(PLACEHOLDER.match(str(v))) or not str(v).strip()


def source_ids(text):
    """The source ids (S1, S12...) a source field names."""
    return re.findall(r"\bS\d+\b", str(text or ""))


# ---------------------------------------------------------------- v1.21: decisions that cannot be lost in silence
def load_yaml_unique(text):
    """Read YAML and list every mapping key that is written twice in the same mapping, at any depth.

    Returns (data, duplicates), each duplicate as (key, first line, second line). Plain `yaml.safe_load` keeps the
    last of two equal keys and drops the first without a word: a decisions file with two `set:` blocks lost the
    whole first block (a growth rate stayed at the draft's 2% beside a reason written for 3%)."""
    import yaml

    class Unique(yaml.SafeLoader):
        pass

    dups = []

    def construct_mapping(loader, node, deep=False):
        seen = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            try:
                key = loader.construct_object(key_node, deep=True)
                hash(key)
            except Exception:                  # noqa: BLE001 - an unhashable key fails in the normal constructor
                continue
            line = key_node.start_mark.line + 1
            if key in seen:
                dups.append((key, seen[key], line))
            else:
                seen[key] = line
        return yaml.SafeLoader.construct_mapping(loader, node, deep)

    Unique.construct_mapping = construct_mapping
    loader = Unique(text)
    try:
        data = loader.get_single_data()
    finally:
        loader.dispose()
    return data, dups


def duplicate_key_message(dups, name="decisions.yaml"):
    """One line per key written twice, with both line numbers."""
    return "\n".join(f"  {name} line {b}: `{k}` is " + ("written twice on this line" if a == b else
                                                            f"already given at line {a}")
                     + ". YAML keeps only the second and drops the first without a word; write the key once "
                       "(merge the two entries)." for k, a, b in sorted(dups, key=lambda d: d[2]))


_FIELDS = None


def model_fields():
    """The fields each part of the model file has, from `model_fields.json` beside this script (written by
    dev/model_fields.py from the scripts and the example models, and checked by the offline tests).
    {"paths": {dotted path: [fields]}, "words": [every field name a script reads], "any": [paths with free keys]}."""
    global _FIELDS
    if _FIELDS is None:
        import json
        import os
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "model_fields.json"),
                      encoding="utf-8") as fh:
                _FIELDS = json.load(fh)
        except (OSError, ValueError):
            _FIELDS = {"paths": {}, "words": [], "any": []}
    return _FIELDS


def closest_field(key, candidates):
    """The known field nearest to a misspelt one, or None."""
    import difflib
    hit = difflib.get_close_matches(str(key), sorted({str(c) for c in candidates}), n=1, cutoff=0.72)
    return hit[0] if hit else None


def unknown_field(path, key, present=()):
    """None when `key` is a field of the model at `path` (a dotted path, list items as `[]`), else a message that
    names the closest field. `present` are the keys the draft already has there (always accepted).

    A key that no script reads changes nothing in the workbook, so accepting it hides a slip: terminal_growht (for
    terminal_growth) compiled without a word and the model kept the draft's growth rate."""
    f = model_fields()
    if not f["paths"]:
        return None                                   # no field list shipped: nothing to judge against
    if path in f.get("any", []) or any(path.startswith(a + ".") for a in f.get("any", [])):
        return None
    known = set(f["paths"].get(path, [])) | {str(k) for k in present}
    key = str(key)
    if key in known:
        return None
    where = f"{path}.{key}" if path else key
    near = closest_field(key, known - {key})
    if near:
        return f"{where}: not a field of the model. Did you mean `{(path + '.') if path else ''}{near}`?"
    if key in f["words"]:
        return None                                   # read somewhere by a script: kept (the list above is not final)
    some = ", ".join(sorted(known)[:14])
    return f"{where}: not a field of the model, and no script reads it" + (f". Fields here: {some}" if some else "")


# ---------------------------------------------------------------- v1.21: figures read from the filings stay as read
EXTRACT_FILE = "filing_extract.json"
EXTRACT_SCALARS = ("equity.last_share_count", "equity.last_dividend_per_share")
EXTRACT_BLOCKS = ("company.year1_evidence",)
SHEET_OF = {"revenue": "Rev", "income_statement": "IS", "balance_sheet": "BS", "schedules": "Sch",
            "cash_flow_history": "CF"}


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def same_figure(a, b):
    """Two figures are the same figure when both are empty or they agree to a part in a billion."""
    if a is None or b is None:
        return a is None and b is None
    if _is_num(a) and _is_num(b):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return a == b


def _dig(model, path):
    node = model
    for k in path.split("."):
        if not isinstance(node, dict) or k not in node:
            return None
        node = node[k]
    return node


def _leaves(o, path, out):
    if isinstance(o, dict):
        for k, v in o.items():
            _leaves(v, f"{path}.{k}", out)
    elif _is_num(o):
        out[path] = o


def extract_digest(ex):
    import hashlib
    import json
    body = {k: ex.get(k) for k in ("history_years", "lines", "values")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def filing_extract(model):
    """Every figure the draft read (or computed) from the filings, apart from the model that uses them: each
    line's history and as-reported row, the last share count and dividend per share, and the 10-Q evidence.

    Why (review, Dec 13 2026): the checker tied totals, so moving $100M of reported revenue from one segment to
    another through two `replace:` entries passed every tie-out. The compiler and the checker now compare each
    figure with this extract; a figure changes only as a recorded correction with a reason and a source."""
    lines = {}
    for sec, sh in SHEET_OF.items():
        for ln in (model.get(sec) or {}).get("lines") or []:
            rec = {f: list(ln[f]) for f in ("history", "reported") if isinstance(ln.get(f), list)}
            if rec and ln.get("name") is not None:
                lines[f"{sh}:{ln['name']}"] = rec
    values = {}
    for p in EXTRACT_SCALARS:
        v = _dig(model, p)
        if _is_num(v):
            values[p] = v
    for p in EXTRACT_BLOCKS:
        _leaves(_dig(model, p), p, values)
    ex = {"what": "Read-only. The figures scripts/draft_model.py read from the filings for this run. The compiler "
                  "and the checker compare the model with them; a figure that is wrong in the filing data is "
                  "changed under `corrections:` in decisions.yaml, never here.",
          "history_years": list((model.get("company") or {}).get("history_years") or []),
          "lines": lines, "values": values}
    ex["sha256"] = extract_digest(ex)
    return ex


def extract_compare(model, ex, renamed=None, corrections=None):
    """Compare a model with a filing extract. Returns (changed, stats).

    changed: [{line|field, series, year, was, now}] for every figure that differs and that no recorded correction
    accounts for (a correction accounts for a figure when it names the line, series and year and its value is the
    figure now in the model). stats: lines and figures compared, lines the model no longer has."""
    renamed, corrections = renamed or {}, corrections or []
    years = list(ex.get("history_years") or [])
    by_key = {}
    for sec, sh in SHEET_OF.items():
        for ln in (model.get(sec) or {}).get("lines") or []:
            by_key.setdefault(f"{sh}:{ln.get('name')}", ln)

    def covered(**want):
        for c in corrections:
            if isinstance(c, dict) and all(c.get(k) == v for k, v in want.items() if k != "now") \
                    and same_figure(c.get("value"), want["now"]):
                return True
        return False

    changed, n_lines, n_fig, gone = [], 0, 0, []
    for key, rec in (ex.get("lines") or {}).items():
        sh, name = key.split(":", 1)
        now_key = f"{sh}:{renamed.get(name, name)}"
        ln = by_key.get(now_key)
        if ln is None:
            gone.append(key)
            continue
        n_lines += 1
        for series, was in rec.items():
            now = ln.get(series)
            if not isinstance(now, list):
                continue                       # the line now computes this row (a formula or a sum)
            if len(now) != len(was):
                changed.append({"line": now_key, "series": series, "year": None, "was": f"{len(was)} years",
                                "now": f"{len(now)} years"})
                continue
            for i, (a, b) in enumerate(zip(was, now)):
                n_fig += 1
                if not same_figure(a, b):
                    yr = years[i] if i < len(years) else i
                    if not covered(line=now_key, series=series, year=yr, now=b):
                        changed.append({"line": now_key, "series": series, "year": yr, "was": a, "now": b})
    for path, was in (ex.get("values") or {}).items():
        now = _dig(model, path)
        n_fig += 1
        if not same_figure(was, now) and not covered(field=path, now=now):
            changed.append({"field": path, "was": was, "now": now})
    return changed, {"lines": n_lines, "figures": n_fig, "gone": gone}


def figure_text(c):
    """One changed figure in words."""
    def f(v):
        return f"{v:,.4g}" if _is_num(v) and abs(v) < 100 else f"{v:,.0f}" if _is_num(v) else str(v)
    if c.get("field"):
        return f"{c['field']}: {f(c['was'])} in the filing extract, {f(c['now'])} in the model"
    yr = "" if c.get("year") is None else f" {c['year']}"
    ser = "" if c.get("series") == "history" else f" ({c.get('series')} row)"
    return f"{c['line']}{yr}{ser}: {f(c['was'])} in the filing extract, {f(c['now'])} in the model"


# ---------------------------------------------------------------- v1.21: stakes judged together are found together
def distinct_stakes(cands):
    """The stake candidates with repeated disclosures taken out, largest first.

    A filing often shows one investment twice (the balance sheet line and the note; fair value in two tables) or a
    total beside its parts. Counted twice, they would pass the combined 2% test on their own. Two rules, both on
    the figures: a candidate with the same value as one already kept (within 0.5%) is the same disclosure; a
    candidate that equals the sum of two or more smaller ones (within 0.5%) is their total and is left out."""
    rows = [c for c in cands or [] if isinstance(c, dict) and _is_num(c.get("value_musd")) and c["value_musd"]]
    rows.sort(key=lambda c: -abs(c["value_musd"]))
    kept = []
    for c in rows:
        v = abs(c["value_musd"])
        if any(abs(v - abs(k["value_musd"])) <= 0.005 * max(v, abs(k["value_musd"])) for k in kept):
            continue
        kept.append(c)
    import itertools
    out = []
    for i, c in enumerate(kept):
        v, rest = abs(c["value_musd"]), [abs(k["value_musd"]) for k in kept[i + 1:]]
        total = any(abs(sum(combo) - v) <= 0.005 * v
                    for n in range(2, min(len(rest), 5) + 1) for combo in itertools.combinations(rest, n))
        if not total:
            out.append(c)
    return out


def stakes_to_call(cands, base):
    """The candidates a run must make a call on, and how the group was judged.

    As before, every candidate at 2% of the value or more. New in v1.21 (review, Dec 13 2026): the candidates
    below 2% are judged together, as the three tests already judge listed stakes (v1.17): when they add up to 2%
    or more, each of them takes a call. Two stakes of 1.8% and 1.5% used to be listed by neither the draft nor the
    checker, so a run could leave 3.3% of the value out without a word. Listing is not adding: every entry starts
    as shown and not added, and the three tests (earnings in the forecast, filing value, materiality) and the run
    still decide. `base` is the value the shares are measured against (market value in the draft, value in the
    checker). Returns (candidates, note)."""
    if not (_is_num(base) and base > 0):
        return [], ""
    rows = distinct_stakes(cands)
    big = [c for c in rows if abs(c["value_musd"]) / base >= MATERIAL_STAKE]
    small = [c for c in rows if abs(c["value_musd"]) / base < MATERIAL_STAKE]
    together = sum(abs(c["value_musd"]) for c in small) / base
    if len(small) >= 2 and together >= MATERIAL_STAKE:
        return big + small, (f"{len(small)} below {MATERIAL_STAKE:.0%} each add up to {together:.1%} "
                             f"({', '.join(f'{abs(c['value_musd']) / base:.1%}' for c in small)})")
    return big, ""


# ---------------------------------------------------------------- v2.4: names a reader recognises
_LEGAL = re.compile(r"(?:[\s,]+(?:inc|incorporated|corp|corporation|co|company|companies|ltd|limited|plc|llc|"
                    r"l\.?p|n\.?v|s\.?a|ag|se)\.?)+\s*$", re.I)
_SMALL = {"of", "and", "the", "for", "in", "on", "at", "a", "an", "&"}


def _cap(word):
    """One word of an upper-case name in title case: McDonald's, Coca-Cola, Lowe's; acronyms (CSX, AT&T, 3M) stay."""
    if not re.search(r"[A-Za-z]", word) or re.search(r"\d|&", word) or (len(word) > 1 and word.isupper()
                                                                         and not re.search(r"[AEIOUY]", word)):
        return word
    parts = re.split(r"(-)", word)
    out = []
    for p in parts:
        if p == "-" or not p:
            out.append(p)
            continue
        low = p.lower()
        m = re.match(r"^(mc)(\w)(.*)$", low)
        out.append("Mc" + m.group(2).upper() + m.group(3) if m and len(low) > 3 else low[:1].upper() + low[1:])
    return "".join(out)


def display_name(*names):
    """The company's name as a reader knows it, from the 10-K cover's registrant name (first, it keeps the
    punctuation: McDONALD'S CORPORATION) or the SEC's name: legal endings and the SEC's /NEW marks dropped, an
    upper-case name in title case. STRYKER CORP -> Stryker; LOWE'S COMPANIES, INC -> Lowe's; a name already in
    mixed case keeps its case."""
    raw = next((str(n).strip() for n in names if n and str(n).strip()), "")
    s = re.sub(r"\s*/[A-Z]{2,4}/?\s*$", "", raw.replace("’", "'"))         # COSTCO WHOLESALE CORP /NEW
    s = _LEGAL.sub("", s).strip(" ,&")
    s = re.sub(r"^the\s+", "", s, flags=re.I) or raw
    letters = [ch for ch in s if ch.isalpha()]
    if letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.8:
        words = s.split()
        s = " ".join(w.lower() if i and w.lower() in _SMALL else _cap(w) for i, w in enumerate(words))
    return s


_XBRL_MARK = re.compile(r"\s*\[(?:abstract|member|line items|table|axis|domain|text block)\]", re.I)
_SHARE_DETAIL = re.compile(r"\s*\((?=[^)]*\d[\d,]{4,})(?=[^)]*\bshares?\b)[^)]*\)|,\s*[\d,.]+ (?:million )?shares "
                           r"(?:in|at) \d{4}(?: and [\d,.]+ (?:million )?shares (?:in|at) \d{4})?", re.I)
_ALLOWANCE = re.compile(r",?\s*(?:less|net of) (?:the )?allowances?(?: for [^,$]*?)? of \$[\d,.]+(?: (?:and|in) "
                        r"(?:\$[\d,.]+|\d{4}))*", re.I)


def tidy_label(label):
    """v2.4 (look review: raw filing labels on the statements): the label a reader sees. Drops the XBRL marks
    ([Abstract], [Member]), share counts and allowance amounts typed into a caption, and note references; "(in
    shares)" reads "(shares)"; an all-capital caption is written in sentence case; "Liabilities, Noncurrent" reads
    "Noncurrent liabilities". The line's name, which formulas use, is not changed."""
    s = str(label)
    lead = re.match(r"^\s*", s).group(0)
    t = _XBRL_MARK.sub("", s.strip())
    t = _SHARE_DETAIL.sub("", t)
    t = _ALLOWANCE.sub(", net", t)
    t = re.sub(r"\s*\((?:see )?notes? [\w.\- ,and]+\)", "", t, flags=re.I)
    t = re.sub(r"\(in ([^)]+)\)", r"(\1)", t)
    t = re.sub(r"^(\w[\w ]*?), (Noncurrent|Current)$", lambda m: f"{m.group(2)} {m.group(1).lower()}", t)
    letters = [ch for ch in t if ch.isalpha()]
    if len(letters) > 3 and all(ch.isupper() for ch in letters):
        t = t[:1] + t[1:].lower()
    t = re.sub(r"\s{2,}", " ", t).strip(" ,")
    return lead + (t or s.strip())


# v2.5.1 (Stryker, Dec 15 2026: three runs passed with $3.52 or $3.60 a year when the company had declared $0.92 a
# quarter a week earlier). The Cover dividend comes from the company's newest declaration, read from a primary
# source: the company's own site, its newswire release or an SEC filing. Market data pages are secondary.
NEWSWIRES = ("sec.gov", "businesswire.com", "prnewswire.com", "globenewswire.com", "accessnewswire.com",
             "accesswire.com")
_NAME_STOP = {"inc", "corp", "corporation", "company", "co", "the", "group", "holdings", "holding", "international",
              "incorporated", "plc", "ltd", "limited", "technologies", "technology", "industries", "systems", "and",
              "of", "sa", "nv", "ag", "se", "brands", "global", "america", "american", "united", "services"}
DECLARATION_SLACK = 45   # days past one payment interval before the newest declaration counts as out of date


def primary_host(url, name="", ticker=""):
    """True when the url is a newswire, the SEC or the company's own site (a host that carries a word of the
    company's name, its initials or its ticker)."""
    from urllib.parse import urlparse
    host = (urlparse(str(url or "")).hostname or "").lower()
    if not host:
        return False
    if any(host == h or host.endswith("." + h) for h in NEWSWIRES):
        return True
    labels = host.split(".")[:-1]                       # the top-level domain carries nothing
    words = [w for w in re.split(r"[^a-z0-9]+", str(name).lower()) if w]
    keys = {w for w in words if len(w) >= 4 and w not in _NAME_STOP}
    legal = {"inc", "corp", "corporation", "co", "plc", "ltd", "limited", "incorporated", "the", "and", "of", "sa",
             "nv", "ag", "se"}
    inits = {x for x in ("".join(w[0] for w in words if w not in _NAME_STOP),
                         "".join(w[0] for w in words if w not in legal)) if len(x) >= 2}
    t = str(ticker or "").lower()
    for lab in labels:
        flat = lab.replace("-", "")
        if any(k in flat for k in keys) or flat in inits or (t and flat == t):
            return True
    return False


def declared_dividend(cover):
    """(annual dividend, per payment, payments a year, declared date text) from cover.dividend_declaration, or None
    when the block is missing or incomplete."""
    dd = (cover or {}).get("dividend_declaration")
    if not isinstance(dd, dict):
        return None
    per, n = dd.get("per_payment"), dd.get("payments_per_year") or 4
    if not isinstance(per, (int, float)) or isinstance(per, bool) or not isinstance(n, (int, float)) or n <= 0:
        return None
    return round(per * n, 4), per, n, str(dd.get("declared") or "")
