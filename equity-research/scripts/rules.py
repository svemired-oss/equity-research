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
GROWTH_SOURCES = ("yardeni", "factset", "lseg")                     # S&P 500 long-term EPS growth, in this order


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
