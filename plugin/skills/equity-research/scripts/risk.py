"""The risk profile inside the workbook (v2.1; Sravan, December 14 2026: an end-to-end risk profile of the kind a
risk assessor would write, and "lets keep the sheets as individual as possible").

build_workbook.py calls add(builder) once every other sheet and the charts are written. Five sheets follow the
Charts sheet: Risk Summary, Risk Register, Credit and Liquidity, Market Risk and Stress Tests. (v2.3: Credit and
Liquidity and Market Risk share one sheet, Credit and Market, the market part below.)

Report only. Nothing here feeds the valuation: no cell of the model reads a risk sheet, so the value per share, the
cost of equity and the Cover rating are what they were. (Beta already prices market risk inside the cost of equity;
adding a second risk charge would count it twice.)

Three kinds of figure, and each sheet says which is which:
  live      formulas over the model's own cells and the Beta Data prices (leverage, cover, volatility, drawdown, the
            cost of equity and growth shocks read from the DCF grids). They move when an assumption changes.
  as of build   values that need the whole model recalculated with the Cover switches moved (the bear cases). Only
            the checker can make those runs; it hands them to the builder as builder.scenarios, and they are typed in
            beside a line that says when the model has moved on since.
  typed     what the run read in the filings and wrote in the model file's `risk:` section, each with its source:
            the risk register, agency credit ratings, the debt maturity ladder, undrawn credit lines and the market
            exposures of 10-K Item 7A.

Ratings come from the thresholds below and nowhere else, so two runs that record the same facts rate alike. The
likelihood of a register risk (1 to 5) is the run's stated judgment; its impact is the dollars a share the model loses
when the driver that risk hits goes to its bear case, scored on the fixed bands.

Rows are found through the builder's row map and the model's roles, never by a label, with one exception shared
with the checker: the interest expense line (an income statement line named "... interest expense ...", else the
schedule line "Interest expense"); `risk.interest_line: "IS:<line name>"` names it when neither exists.
"""
import math
import re
import sys

from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

SHEETS = ("RSum", "RReg", "Credit", "MRisk", "Stress")
AREAS = (("strategic", "Strategic"), ("operational", "Operational"), ("financial", "Financial"),
         ("market", "Market"), ("legal", "Legal and regulatory"))
AREA_NAME = dict(AREAS)
LIKELIHOOD = ((1, "Remote"), (2, "Unlikely"), (3, "Possible"), (4, "Likely"),
              (5, "Almost certain or already happening"))
IMPACT_CUTS = (0.02, 0.05, 0.10, 0.20)           # share of value per share lost: under 2% scores 1 ... over 20% scores 5
IMPACT = ((1, "under 2% of value"), (2, "2% to 5%"), (3, "5% to 10%"), (4, "10% to 20%"), (5, "more than 20%"))
BANDS = ("Low", "Moderate", "Elevated", "High")
SCORE_CUTS = (5, 10, 15)                         # likelihood x impact: under 5 Low, 5-9 Moderate, 10-14 Elevated, 15+ High
MIN_RISKS, MAX_RISKS, MIN_AREAS = 8, 20, 4
DRIVER_KE, DRIVER_G, DRIVER_NONE, DRIVER_ALL = "cost_of_equity", "terminal_growth", "none", "all_bear"
# fixed thresholds (upper bounds of Low, Moderate, Elevated; anything beyond is High)
LEVERAGE_CUTS = (1.0, 2.5, 4.0)                  # net debt / EBITDA, last reported year
COVER_CUTS = (8.0, 4.0, 2.0)                     # operating income / interest expense (lower bounds)
LIQUIDITY_CUTS = (2.0, 1.0, 0.5)                 # (cash + undrawn credit lines) / debt due in 12 months (lower bounds)
VOL_CUTS = (0.20, 0.30, 0.45)                    # annualised volatility of monthly returns
DRAWDOWN_CUTS = (-0.20, -0.35, -0.50)            # largest fall from a peak in the price history (lower bounds)
PREMIUM_CUTS = (0.0, 0.15, 0.40)                 # price above the model's value
TV_CUTS = (0.60, 0.75, 0.85)                     # terminal value share of the value
KE_SENS_CUTS = (0.10, 0.15, 0.25)                # value lost when the cost of equity is one point higher
# Damodaran's synthetic rating table for large non-financial companies: interest cover of at least ... reads as ...
# ("Ratings, Interest Coverage Ratios and Default Spread", data as of January 2026, read December 14 2026 at
# SYNTHETIC_SOURCE; the cover bands have been the same for years, only his default spreads move)
SYNTHETIC_SOURCE = "pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ratings.html"
SYNTHETIC = ((-1e9, "D"), (0.2, "C"), (0.65, "CC"), (0.8, "CCC"), (1.25, "B-"), (1.5, "B"), (1.75, "B+"), (2.0, "BB"),
             (2.25, "BB+"), (2.5, "BBB"), (3.0, "A-"), (4.25, "A"), (5.5, "A+"), (6.5, "AA"), (8.5, "AAA"))
FILL = {"Low": "CDE9CE", "Moderate": "FFF2B3", "Elevated": "FBD3A8", "High": "F5B0AE"}
QUIET = Font(italic=True, color="595959")
WRAP = Alignment(wrap_text=True, vertical="top")
CENTRE = Alignment(horizontal="center", vertical="center", wrap_text=True)
NOT_YET = "after the full check"
CHOOSE_BAND = ",".join(f'"{w}"' for w in BANDS)


def _bw(b):
    """The module the Builder lives in (build_workbook, or __main__ when that file is run as a script)."""
    return sys.modules[type(b).__module__]


def _fill(colour):
    return PatternFill("solid", start_color=colour, end_color=colour)


def band_of_score(score):
    return BANDS[sum(score >= c for c in SCORE_CUTS)]


def impact_of_share(share):
    return 1 + sum(share >= c for c in IMPACT_CUTS)


# ---------------------------------------------------------------- the risk section of the model file
def section(m):
    r = m.get("risk")
    return r if isinstance(r, dict) else {}


def register(m):
    reg = section(m).get("register")
    return [r for r in reg if isinstance(r, dict)] if isinstance(reg, list) else []


def drivers_of(x):
    """A register risk's driver: a list of switch labels, or one name ('' when missing)."""
    d = x.get("driver")
    if isinstance(d, (list, tuple)):
        return [str(k).strip() for k in d]
    return "" if d is None else str(d).strip()


def switch_labels(m):
    """Every switch label of the model, in the order the Cover lists them."""
    out = []
    for sec in ("revenue", "income_statement", "balance_sheet", "schedules", "cash_flow_history"):
        for ln in (m.get(sec) or {}).get("lines", []) or []:
            s = (ln.get("param") or {}).get("switch") if isinstance(ln, dict) else None
            if s and s not in out:
                out.append(s)
    return out


LADDER_BASES = ("principal", "carrying")
LADDER_GAP = 0.10            # a ladder more than a tenth away from the debt it should add up to is asked about


MATURITY_TAGS = ("us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
                 "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo",
                 "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree",
                 "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour",
                 "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive")
MATURITY_AFTER = "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive"
TAGGED_GAP = 0.01            # a ladder against the 10-K's own tagged maturities: same basis, so within 1%


def tagged_maturities(facts, year):
    """v2.5: the debt maturities the latest 10-K tags in XBRL (facts.json of the pull): principal due in each of the
    next five fiscal years and after, in $ millions, or None when the 10-K tags none. {"year": last reported fiscal
    year, "years": {"2026": ..}, "after": .. or None, "total": the sum when every bucket is tagged, else None}."""
    if not isinstance(facts, dict) or year is None:
        return None
    vals = []
    for t in MATURITY_TAGS + (MATURITY_AFTER,):
        rec = (facts.get(t) or {}).get(str(year))
        vals.append(rec["val"] / 1e6 if isinstance(rec, dict) and isinstance(rec.get("val"), (int, float)) else None)
    if all(v is None for v in vals):
        return None
    years = {str(int(year) + i + 1): v for i, v in enumerate(vals[:5]) if v is not None}
    total = sum(vals) if all(v is not None for v in vals) else None
    return {"year": int(year), "years": years, "after": vals[5], "total": total}


def due_limit(dm, m):
    """v2.5.3: (the ladder's date as written, the last ladder year that can fall due within 12 months of it). The
    date is the ladder's `as_of`, else the last reported year end; the limit is that date's year plus one (a bucket
    of that year starts inside the 12 months). (as_of, None) when no date can be read."""
    asof = str((dm or {}).get("as_of") or "").strip()
    mo = re.match(r"((?:19|20)\d\d)(?:-(\d\d?))?", asof)
    if not mo:
        asof = str(((m or {}).get("company") or {}).get("last_actual_period_end") or "").strip()[:10]
        mo = re.match(r"((?:19|20)\d\d)", asof)
    return asof, (int(mo.group(1)) + 1 if mo else None)


def ladder_problems(m, tagged=None):
    """v2.4 (outside review of the v2.3 runs: Philip Morris's ladder left out its 2031-35 and 2036-40 buckets, and
    the liquidity rating rests on these typed rows): (problems, what was checked) for the typed maturity ladder. The
    ladder should run year by year with no gap, add up to the debt note's own total when the run gives it, else to
    within a tenth of the balance sheet's debt, and say whether it is principal or carrying amount."""
    dm = (m.get("risk") or {}).get("debt_maturities")
    if not isinstance(dm, dict) or not isinstance(dm.get("years"), dict):
        return [], ""
    yrs = {str(k).strip(): v for k, v in dm["years"].items()
           if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if not yrs:
        return [], ""
    out, said = [], []
    dated = sorted(int(k) for k in yrs if re.fullmatch(r"(19|20)\d\d", k))
    gaps = [y for y in range(dated[0], dated[-1] + 1) if y not in dated] if dated else []
    if gaps:
        out.append(f"the ladder skips {', '.join(map(str, gaps))}; give each year the note lists, or a bucket that "
                   f"names the years it holds (\"2031-2035\")")
    asof, last = due_limit(dm, m)
    if dated and last is not None and dated[0] > last:
        # v2.5.3: a ladder that starts after the next 12 months must say so, with 0 in the years before it, so the
        # liquidity line reads its first year as the debt due soonest only when it is
        out.append(f"the ladder is dated {asof} but starts in {dated[0]}; list "
                   f"{', '.join(str(y) for y in range(last - 1, dated[0]))} too (0 when the note shows nothing "
                   f"due), so the debt due within 12 months reads right")
    total = sum(yrs.values())
    tot = dm.get("total")
    if tagged:
        # v2.5 (outside review of the v2.4 runs: Philip Morris's ladder added up to 45,793 against the 10-K's 49,005,
        # and passed, because it was compared with a total the run typed itself): the 10-K's own tagged maturities
        # are the independent figure; each of the next five years and the total must agree with them
        gap = TAGGED_GAP if str(dm.get("basis") or "principal").strip().lower() == "principal" else 0.05
        off = [f"{y}: ladder {yrs[y]:,.0f}, tagged {v:,.0f}" for y, v in sorted(tagged["years"].items())
               if y in yrs and abs(yrs[y] - v) > gap * max(abs(v), 1) + 1]
        miss = [y for y in sorted(tagged["years"]) if y not in yrs and tagged["years"][y] > 1
                and not any(re.fullmatch(r"(19|20)\d\d\s*-\s*(19|20)\d\d", k) and
                            int(k[:4]) <= int(y) <= int(k[-4:]) for k in yrs)]
        if off:
            out.append("the ladder's years differ from the 10-K's tagged maturities (" + "; ".join(off[:3]) + ")")
        if miss:
            out.append(f"the 10-K tags principal due in {', '.join(miss)}, which the ladder leaves out")
        if tagged["total"]:
            if abs(total - tagged["total"]) > gap * tagged["total"] + 1:
                out.append(f"the ladder adds up to {total:,.0f} but the 10-K's tagged maturities add up to "
                           f"{tagged['total']:,.0f} ({total / tagged['total']:.0%}); a bucket is missing or double "
                           f"counted")
            said.append(f"adds up to the 10-K's tagged maturities {tagged['total']:,.0f}")
        else:
            said.append(f"next {len(tagged['years'])} years as the 10-K tags them")
    if isinstance(tot, (int, float)) and not isinstance(tot, bool) and tot > 0:
        if abs(total - tot) > 0.005 * tot + 1:
            out.append(f"the ladder adds up to {total:,.0f} but the note's total is {tot:,.0f} "
                       f"({total / tot:.0%}); a bucket is missing or double counted")
        said.append(f"adds up to the note's total {tot:,.0f}")
    if not (tagged and tagged.get("total")):
        # v2.5: against the balance sheet as well when the run gives its own total, so the typed total is never
        # the only figure the ladder is checked against
        bs = [ln for ln in (m.get("balance_sheet") or {}).get("lines") or [] if ln.get("debt")]
        last = [ln["history"][-1] for ln in bs if isinstance(ln.get("history"), list) and ln["history"]
                and isinstance(ln["history"][-1], (int, float))]
        debt = sum(abs(v) for v in last)
        if debt > 0:
            if abs(total / debt - 1) > LADDER_GAP:
                out.append(f"the ladder adds up to {total:,.0f}, {total / debt:.0%} of the balance sheet's debt "
                           f"{debt:,.0f}; add the missing buckets, or give `total` (the note's own total) and `basis`")
            said.append(f"{total / debt:.0%} of the balance sheet's debt {debt:,.0f}")
    if str(dm.get("basis") or "").strip().lower() not in LADDER_BASES:
        out.append("say whether the ladder is principal or carrying amount (`basis: principal` or `basis: carrying`)")
    else:
        said.append(f"basis {str(dm['basis']).strip().lower()}")
    span = f"{dated[0]} to {dated[-1]}" if dated else "no dated year"
    return out, f"ladder {total:,.0f} over {span}" + (", no year skipped" if dated and not gaps else "") + \
        ("; " + "; ".join(said) if said else "")


FILING_ITEM = re.compile(r"\bitem\s*(1a|1b|1c|1|2|3|7a|7|8)\b", re.I)
FILING_SOURCE = re.compile(r"\b(form\s*)?10-?[kq]\b|\bannual report\b|\bquarterly report\b", re.I)
FILING_URL = re.compile(r"sec\.gov/(Archives|cgi-bin/browse-edgar|ix\?doc=)", re.I)
EXHIBIT = re.compile(r"exhibit|ex-?99|earnings release|press release|transcript", re.I)


def citation_problems(m):
    """v2.4 (outside review of the v2.3 runs: a risk cited Item 1A from a Surface Transportation Board schedule):
    (problems, count checked) for register risks whose `where` names a 10-K item (Item 1A, 3, 7A...). At least one
    of the risk's sources must be a 10-K or 10-Q: its title says so, or it is a filing on sec.gov that is not an
    exhibit or a release."""
    srcs = {str(s.get("id")): s for s in m.get("sources") or [] if isinstance(s, dict)}

    def is_filing(s):
        title, url = str(s.get("title") or ""), str(s.get("url") or "")
        if EXHIBIT.search(title) or EXHIBIT.search(url):
            return bool(FILING_SOURCE.search(title)) and not EXHIBIT.search(title)
        return bool(FILING_SOURCE.search(title)) or bool(FILING_URL.search(url))
    out, n = [], 0
    for i, x in enumerate(register(m)):
        if not FILING_ITEM.search(str(x.get("where") or "")):
            continue
        n += 1
        ids = [t.strip() for t in str(x.get("source") or "").split(",") if t.strip()]
        if ids and not any(is_filing(srcs[t]) for t in ids if t in srcs):
            item = FILING_ITEM.search(str(x["where"])).group(0)
            named = ", ".join(f"{t} ({str(srcs[t].get('title') or '')[:60]})" for t in ids if t in srcs)
            out.append(f"risk {i + 1} ({str(x.get('risk') or '')[:40]}) cites {item} from {named or ', '.join(ids)}, "
                       f"which is not a 10-K or 10-Q; cite the filing it was read in")
    return out, n


def problems(m, sources=None):
    """What is wrong or missing in the model's `risk:` section, as (hard, soft): hard items are format errors the
    compiler stops on and the checker fails; soft items are content still to give (the checker fails on them too,
    the compiler lists them under STILL TO FILL)."""
    hard, soft = [], []
    r = m.get("risk")
    if r is None:
        return hard, ["risk: no risk section (register, credit_ratings, debt_maturities, market_exposures)"]
    if not isinstance(r, dict):
        return ["risk: expected a mapping (register, credit_ratings, debt_maturities, market_exposures)"], soft
    ids = {str(s.get("id")) for s in (sources if sources is not None else m.get("sources") or [])
           if isinstance(s, dict)}
    labels = switch_labels(m)

    def blank(v):
        return v is None or isinstance(v, bool) or not str(v).strip() or \
            str(v).strip().lower() in ("tbd", "n/a", "na", "none", "todo", "?", "-")

    def cites(where, v):
        found = re.findall(r"\bS\d+\b", str(v or ""))
        if not found:
            soft.append(f"{where}: source names no source id (S1, S2...)")
        for s in found:
            if ids and s not in ids:
                hard.append(f"{where}: source {s} is not in sources")

    reg = r.get("register")
    if reg is None:
        soft.append("risk.register: no risks recorded")
        reg = []
    elif not isinstance(reg, list):
        hard.append("risk.register: expected a list of risks")
        reg = []
    areas = set()
    for i, x in enumerate(reg):
        w = f"risk.register[{i + 1}]"
        if not isinstance(x, dict):
            hard.append(f"{w}: expected a mapping (area, risk, detail, source, likelihood, driver...)")
            continue
        a = str(x.get("area", "")).strip().lower()
        if a not in AREA_NAME:
            hard.append(f"{w}: area {x.get('area')!r} is not one of {', '.join(AREA_NAME)}")
        else:
            areas.add(a)
        lk = x.get("likelihood")
        if not (isinstance(lk, int) and not isinstance(lk, bool) and 1 <= lk <= 5):
            hard.append(f"{w}: likelihood {lk!r} must be a whole number from 1 (remote) to 5 (almost certain)")
        d = drivers_of(x)
        if isinstance(d, list):
            unknown = [k for k in d if k not in labels]
            if unknown or len(d) < 2 or len(set(d)) != len(d):
                hard.append(f"{w}: driver list {d} must name two or more different switches of this model "
                            f"({', '.join(labels) or 'none'})")
            elif x.get("impact") is not None:
                hard.append(f"{w}: impact is measured from the model for these drivers; remove `impact`")
        elif d in (DRIVER_NONE, ""):
            im = x.get("impact")
            if d == "":
                hard.append(f"{w}: no driver. Name the switch this risk hits ({', '.join(labels) or 'no switches yet'}), "
                            f"or {DRIVER_KE}, {DRIVER_G}, or `none` with impact (1-5) and impact_reason")
            elif not (isinstance(im, int) and not isinstance(im, bool) and 1 <= im <= 5):
                hard.append(f"{w}: driver is none, so impact must be a whole number from 1 to 5 (share of value "
                            f"lost: 1 under 2%, 2 up to 5%, 3 up to 10%, 4 up to 20%, 5 more)")
            if d == DRIVER_NONE and blank(x.get("impact_reason")):
                soft.append(f"{w}: impact_reason (why this impact, since no model driver measures it)")
        elif d not in (DRIVER_KE, DRIVER_G, DRIVER_ALL) and d not in labels:
            hard.append(f"{w}: driver {d!r} is not a switch of this model ({', '.join(labels) or 'none'}), a list "
                        f"of them, {DRIVER_ALL}, {DRIVER_KE}, {DRIVER_G} or none")
        elif x.get("impact") is not None:
            hard.append(f"{w}: impact is measured from the model for driver {d!r}; remove `impact` (it is typed "
                        f"only when driver is none)")
        for k, what in (("risk", "a short name"), ("detail", "what could happen"),
                        ("likelihood_reason", "why this likelihood"), ("mitigant", "what limits it"),
                        ("warning_sign", "what to watch")):
            if blank(x.get(k)):
                soft.append(f"{w}: {k} ({what})")
        cites(w, x.get("source"))
        if blank(x.get("where")):
            soft.append(f"{w}: where (the part of the source, for example \"Item 1A, risk 12\")")
    if isinstance(r.get("register"), list):
        if len(reg) < MIN_RISKS:
            soft.append(f"risk.register: {len(reg)} risks; record at least {MIN_RISKS} (the ones that matter most)")
        if len(reg) > MAX_RISKS:
            hard.append(f"risk.register: {len(reg)} risks; keep the {MAX_RISKS} that matter most")
        if reg and len(areas) < MIN_AREAS:
            soft.append(f"risk.register: risks cover {len(areas)} area(s) ({', '.join(sorted(areas))}); cover at "
                        f"least {MIN_AREAS} of {', '.join(AREA_NAME)}")
        named = [drivers_of(x) for x in reg if isinstance(x, dict)]
        if reg and not any(d not in (DRIVER_NONE, "") for d in named):
            soft.append("risk.register: no risk names a model driver; tie each risk to the switch it would move "
                        "where one fits, so its cost is measured")
    cr = r.get("credit_ratings")
    if cr is None and blank(r.get("credit_ratings_note")):
        soft.append("risk.credit_ratings: [{agency, rating, outlook, as_of, source}] from a page you can cite, or "
                    "credit_ratings_note: where you looked and found none")
    elif cr is not None and not isinstance(cr, list):
        hard.append("risk.credit_ratings: expected a list of {agency, rating, outlook, as_of, source}")
    for i, x in enumerate(cr if isinstance(cr, list) else []):
        w = f"risk.credit_ratings[{i + 1}]"
        if not isinstance(x, dict):
            hard.append(f"{w}: expected {{agency, rating, outlook, as_of, source}}")
            continue
        for k in ("agency", "rating", "as_of"):
            if blank(x.get(k)):
                soft.append(f"{w}: {k}")
        cites(w, x.get("source"))
    dm = r.get("debt_maturities")
    if dm is None and blank(r.get("debt_maturities_note")):
        soft.append("risk.debt_maturities: {source, as_of, years: {2027: n, ..., thereafter: n}} from the debt note, "
                    "or debt_maturities_note: why there is none (for example, no debt)")
    elif dm is not None:
        yrs = dm.get("years") if isinstance(dm, dict) else None
        if not isinstance(yrs, dict) or not yrs:
            hard.append("risk.debt_maturities: expected {source, as_of, years: {2027: n, ..., thereafter: n}}")
        else:
            for k, v in yrs.items():
                if not (isinstance(v, (int, float)) and not isinstance(v, bool)):
                    hard.append(f"risk.debt_maturities.years.{k}: {v!r} is not a number")
            cites("risk.debt_maturities", dm.get("source"))
            if blank(dm.get("as_of")):
                soft.append("risk.debt_maturities: as_of (the balance sheet date of the ladder)")
            tot = dm.get("total")
            if tot is not None and not (isinstance(tot, (int, float)) and not isinstance(tot, bool)):
                hard.append(f"risk.debt_maturities.total: {tot!r} is not a number (the debt note's own total)")
            if dm.get("basis") is not None and str(dm.get("basis")).strip().lower() not in LADDER_BASES:
                hard.append(f"risk.debt_maturities.basis: {dm.get('basis')!r} must be one of "
                            f"{', '.join(LADDER_BASES)}")
    uc = r.get("undrawn_credit")
    if uc is not None:
        if not isinstance(uc, dict) or not (isinstance(uc.get("amount"), (int, float))
                                            and not isinstance(uc.get("amount"), bool)):
            hard.append("risk.undrawn_credit: expected {amount, source, note}")
        else:
            cites("risk.undrawn_credit", uc.get("source"))
    me = r.get("market_exposures")
    if me is None and blank(r.get("market_exposures_note")):
        soft.append("risk.market_exposures: [{exposure, what, source, where}] from 10-K Item 7A, or "
                    "market_exposures_note: what the filing says instead")
    elif me is not None and not isinstance(me, list):
        hard.append("risk.market_exposures: expected a list of {exposure, what, source, where}")
    for i, x in enumerate(me if isinstance(me, list) else []):
        w = f"risk.market_exposures[{i + 1}]"
        if not isinstance(x, dict):
            hard.append(f"{w}: expected {{exposure, what, source, where}}")
            continue
        for k in ("exposure", "what"):
            if blank(x.get(k)):
                soft.append(f"{w}: {k}")
        cites(w, x.get("source"))
    il = r.get("interest_line")
    if il is not None and not re.match(r"^(IS|Sch):.+", str(il)):
        hard.append("risk.interest_line: write it as \"IS:<line name>\" or \"Sch:<line name>\"")
    return hard, soft


# ---------------------------------------------------------------- where things sit in the model
def driver_groups(b):
    """Switch labels split in two: those that move a revenue line (the tree under the total revenue line) and the
    rest (margins, costs, capital spending, working capital...)."""
    bw = _bw(b)
    lines = {ln["name"]: ln for ln in b.m.get("revenue", {}).get("lines", [])}
    total = next((ln["name"] for ln in lines.values() if ln.get("role") == "total_revenue"), None)
    tree, todo = set(), [total] if total else []
    while todo:
        n = todo.pop()
        if n in tree or n not in lines:
            continue
        tree.add(n)
        ln = lines[n]
        todo += [str(x) for x in ln.get("sum") or []]
        for k in ("forecast", "formula"):
            for tok in bw.TOKEN.findall(str(ln.get(k) or "")):
                tok = tok.strip()
                tok = tok[:-5] if tok.endswith(("@prev", "@next")) else tok
                if tok in ("param", "prev"):
                    continue
                if tok.startswith("Rev:"):
                    tok = tok[4:]
                todo.append(tok)
    rev = []
    for sheet, name, short in b.switches:
        if sheet == "Rev" and name in tree and short not in rev:
            rev.append(short)
    other = [s for s in b.switch_label_row if s not in rev]
    return {"revenue": [s for s in b.switch_label_row if s in rev], "other": other}


def _lines(b, key):
    return b.m.get(_bw(b).key_section(key), {}).get("lines", [])


def _role_row(b, key, role):
    for ln in _lines(b, key):
        if ln.get("role") == role and ln["name"] in b.rows[key]:
            return b.rows[key][ln["name"]]
    return None


def _named_row(b, key, name):
    for ln in _lines(b, key):
        if ln["name"].strip().lower() == name and not ln.get("header") and ln["name"] in b.rows[key]:
            return b.rows[key][ln["name"]]
    return None


def interest_line(b):
    """(sheet key, row, line name) of the interest expense line, or None: the line the checker reads."""
    own = str(section(b.m).get("interest_line") or "")
    if ":" in own:
        key, name = own.split(":", 1)
        if key in b.rows and name in b.rows[key]:
            return key, b.rows[key][name], name
    for ln in _lines(b, "IS"):
        if "interest expense" in ln["name"].lower() and not ln.get("header") and ln["name"] in b.rows["IS"]:
            return "IS", b.rows["IS"][ln["name"]], ln["name"]
    for ln in _lines(b, "Sch"):
        if ln["name"].strip().lower() == "interest expense" and not ln.get("header") and ln["name"] in b.rows["Sch"]:
            return "Sch", b.rows["Sch"][ln["name"]], ln["name"]
    return None


def da_rows(b):
    """Schedule rows of depreciation and amortization: the depreciation role, plus every non-cash charge the cash
    flow statement adds back from a long-lived asset line (cf_split entries of an investing asset line that read one
    schedule line)."""
    rows, names = [], []
    dep = next((ln["name"] for ln in _lines(b, "Sch") if ln.get("role") == "depreciation"), None)
    cand = [dep] if dep else []
    for ln in b.m["balance_sheet"]["lines"]:
        if ln.get("kind") != "asset" or ln.get("cf_section") != "investing":
            continue
        for sp in ln.get("cf_split") or []:
            if len(sp) >= 3 and sp[1] == "operating":
                mo = re.fullmatch(r"\{Sch:([^{}@]+)\}", str(sp[2]).strip())
                if mo:
                    cand.append(mo.group(1))
    for n in cand:
        if n in b.rows["Sch"] and n not in names:
            names.append(n)
            rows.append(b.rows["Sch"][n])
    return rows, names


# v2.4 (outside review of the v2.3 runs; Sravan: "do as the company did in previous 10ks"): EBITDA in the reported
# years takes depreciation and amortization from the company's own cash flow statement, one combined line, else
# depreciation plus amortization of intangibles. The forecast keeps the model's own depreciation lines.
DA_COMBINED = ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
               "DepreciationAmortizationAndAccretionNet", "DepreciationAmortizationAndOther")
DA_PARTS = ("Depreciation", "AmortizationOfIntangibleAssets", "DepreciationNonproduction",
            "AmortizationOfAcquiredIntangibleAssets", "FiniteLivedIntangibleAssetsAmortizationExpense")
DA_INTANGIBLE = ("AmortizationOfIntangibleAssets", "AmortizationOfAcquiredIntangibleAssets",
                 "FiniteLivedIntangibleAssetsAmortizationExpense")
DA_EXCLUDES = re.compile(r"\bexclud|\bexcept\b|\bother than\b|\bnot including\b", re.I)
DA_AVOID = re.compile(r"deferred|debt|discount|premium|issuance|financing cost|right[- ]of[- ]use|operating lease|"
                      r"tax|contract|film|content|program|accretion of|stock|share", re.I)


def reported_da(b):
    """(rows, names) of the Reported Cash Flow sheet's depreciation and amortization add-back in the operating
    section: one combined line by its tag or name, else the depreciation line plus the amortization of intangibles.
    Empty when the sheet or the line is missing."""
    if "RCF" not in b.ws or "RCF" not in b.rows:
        return [], []
    lines = [ln for ln in _lines(b, "RCF") if not ln.get("header") and ln["name"] in b.rows["RCF"]]
    end = next((i for i, ln in enumerate(lines)
                if re.search(r"NetCashProvidedByUsedInOperatingActivities", str(ln.get("concept") or ""))
                or re.match(r"(net )?cash .*operat", ln["name"].lower())), len(lines))
    ops = [ln for ln in lines[:end] if not DA_AVOID.search(ln["name"])]

    def tail(ln):
        return str(ln.get("concept") or "").split(":")[-1]
    comb = next((ln for ln in ops if tail(ln) in DA_COMBINED), None) or \
        next((ln for ln in ops if re.search(r"depreciation.*amortization|amortization.*depreciation",
                                            ln["name"].lower())), None)
    if comb:
        got = [comb]
        if DA_EXCLUDES.search(comb["name"]):
            # v2.5.3 (outside review of the v2.5.2 runs: Home Depot's "Depreciation and amortization, excluding
            # amortization of intangible assets" left its 607 of intangible amortization out of EBITDA, so debt /
            # EBITDA read 2.29x for 2.23x): the line the combined one leaves out is added beside it
            got += [ln for ln in ops if ln is not comb and (tail(ln) in DA_INTANGIBLE or re.match(
                r"(intangible (asset )?amortization|amortization of (acquired |purchased )?intangible)",
                ln["name"].lower().strip()))]
        return [b.rows["RCF"][ln["name"]] for ln in got], [ln["name"] for ln in got]
    parts = [ln for ln in ops if tail(ln) in DA_PARTS or re.match(
        r"depreciation\b|amortization of (acquired |purchased )?intangible", ln["name"].lower().strip())]
    return [b.rows["RCF"][ln["name"]] for ln in parts], [ln["name"] for ln in parts]


# ---------------------------------------------------------------- one sheet being written
def stack_row(b, key):
    """v2.3: the row above which a part written on a shared sheet starts: 0 on a sheet of its own, else two blank
    rows below what the sheet already holds."""
    ws = b.ws[key]
    return ws.max_row + 2 if ws.max_row > 1 or ws.cell(1, 1).value is not None else 0


class Page:
    def __init__(self, b, key, title, note, width, widths, r0=None):
        self.b, self.key, self.ws, self.width = b, key, b.ws[key], width
        # v2.3: a part written below another on a shared sheet starts at row r0 + 1 (its title); its own rows count
        # from there, so every row number and formula it writes is the row it has on the sheet
        self.r0 = stack_row(b, key) if r0 is None else r0
        self.sections, self.headers, self.notes = [], [], []
        self.print_cols = None          # the last printed column, when helper columns sit to the right
        self.scale = None               # a fixed print scale, for a page too wide to read on one sheet of paper
        self.col_break = None           # with it: the last column of the first printed page
        self.title_rows = self.title_cols = None     # rows and columns repeated on every printed page
        self.row_breaks = []            # rows after which a new printed page starts
        self.years_row = None           # the row that carries the model's years, on a sheet with a column a year
        self.one_page = False           # printed on one page tall as well as one page wide
        self.w = {}
        for c, w in enumerate(widths, start=1):
            if self.r0:                          # a shared sheet: each column as wide as the wider part needs
                w = max(w, self.ws.column_dimensions[L(c)].width or 0)
            self.ws.column_dimensions[L(c)].width = w
            self.w[c] = w
        if self.r0:                              # and the part above reads the same widths
            for pg in getattr(b, "risk_layout", {}).values():
                if pg.ws is self.ws and pg is not self:
                    pg.w.update({c: max(pg.w.get(c, 0), self.w[c]) for c in self.w})
        bw = _bw(b)
        b.put(key, self.r0 + 1, 1, title, font=bw.TITLE)
        b.put(key, self.r0 + 2, 1, note, font=Font(italic=True))
        self._fit_note()                 # v2.4: the note under the title wraps across the page, read on screen
        b.risk_layout[key] = self

    def _fit_note(self):
        r = self.r0 + 2
        if self.width > 1 and not any(m.min_row == r for m in self.ws.merged_cells.ranges):
            self.ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=self.width)
        cell = self.ws.cell(r, 1)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        chars = sum(self.w.get(c, 10) for c in range(1, self.width + 1))
        self.ws.row_dimensions[r].height = max(15.0, 12.6 * self.lines_of(cell.value, chars) + 3)

    def lead(self, text):
        """v2.4 (look review, Sravan "apply"): a short note on how to read the sheet, at the top under its title,
        so the reader meets it before the numbers; the longer notes stay at the foot of the sheet."""
        cell = self.ws.cell(self.r0 + 2, 1)
        cell.value = f"{cell.value}\nHow to read this sheet: {text}"
        self._fit_note()

    def title(self, sheet):
        return f"'{_bw(self.b).TITLES[sheet]}'!"

    def put(self, r, c, v, fmt=None, bold=False, font=None, fill=None):
        return self.b.put(self.key, r, c, v, fmt=fmt, bold=bold, font=font, fill=fill)

    def word(self, r, c, v, bold=False):
        """A formula whose result is a word (a rating, a name): black, not the green of a figure linked from
        another sheet."""
        return self.b.put(self.key, r, c, v, bold=bold, font=_bw(self.b).BLACK)

    def section(self, r, text):
        self.put(r, 1, text, bold=True)
        self.sections.append(r)
        return r + 1

    def header(self, r, labels, c0=1, height=30):
        for j, t in enumerate(labels):
            if t is not None:
                self.put(r, c0 + j, t, bold=True).alignment = CENTRE if j or c0 > 1 else \
                    Alignment(vertical="center", wrap_text=True)
        self.headers.append((r, c0, c0 + len(labels) - 1))
        self.ws.row_dimensions[r].height = height
        return r + 1

    def lines_of(self, text, chars):
        """Lines a text takes when wrapped in a cell about `chars` characters wide."""
        text = str(text or "")
        n = 0
        for part in text.split("\n"):
            n += max(1, math.ceil(len(part) / max(4.0, chars * 1.05)))
        return n

    def fit(self, r, cells, least=15.0):
        """Wrap the given (column, text) cells of a row and set the row's height to hold the longest."""
        tall = 1
        for c, text in cells:
            self.ws.cell(r, c).alignment = WRAP
            tall = max(tall, self.lines_of(text, self.w.get(c, 10)))
        self.ws.row_dimensions[r].height = max(least, 12.6 * tall + 3)

    def wide(self, r, c1, c2, text, font=None, bold=False):
        """One text across several columns, wrapped; returns the row below."""
        self.put(r, c1, text, font=font, bold=bold)
        if c2 > c1:
            self.ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
        chars = sum(self.w.get(c, 10) for c in range(c1, c2 + 1))
        self.ws.cell(r, c1).alignment = WRAP
        self.ws.row_dimensions[r].height = max(15.0, 12.6 * self.lines_of(text, chars) + 3)
        return r + 1

    def note(self, r, text, c2=None):
        self.notes.append(r)
        return self.wide(r, 1, c2 or self.width, text, font=QUIET)

    def rated(self, rng):
        """Colour the cells of a range by the rating word they hold (the words stay; colour is not the only cue)."""
        for word in BANDS:
            self.ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=[f'"{word}"'],
                                                              fill=_fill(FILL[word])))


def _band_formula(x, cuts, rising=True, when_missing='""'):
    """1 to 4 from a figure and three cut-offs. rising: a higher figure is riskier (leverage); else lower is."""
    a, b_, c = cuts
    op = "<" if rising else ">"
    return f"IF(ISNUMBER({x}),IF({x}{op}{a},1,IF({x}{op}{b_},2,IF({x}{op}{c},3,4))),{when_missing})"


def _word(x):
    return f'IF(ISNUMBER({x}),CHOOSE({x},{CHOOSE_BAND}),"n/a")'


def _pct(v):
    return f"{v:.0%}"


# ---------------------------------------------------------------- Stress Tests
def stress_sheet(b):
    bw = _bw(b)
    sc = b.scenarios or None
    st = (sc or {}).get("stress") or {}
    D = b.rows["DCF"]
    groups = driver_groups(b)
    p = Page(b, "Stress", "STRESS TESTS: what the value becomes when things go wrong",
             "Report only: nothing on this sheet feeds the valuation. \"As of build\" rows were computed by the "
             "checker, which recalculates the whole model with the Cover switches moved, and are typed in. \"Live\" "
             "rows are formulas that read the DCF sheet's own sensitivity grid.", 12,
             (40, 58, 14, 14, 11, 14, 14, 10, 16, 16, 16, 14))
    p.lead(f"each row is one shock, measured from the base value; the loss band runs from 1 (under "
           f"{_pct(IMPACT_CUTS[0])}) to 5 (more than {_pct(IMPACT_CUTS[3])}), the bands the Risk Register uses.")
    value, price = f"DCF!$B${D['Value per share']}", f"DCF!$B${D['Current price']}"
    target = f"DCF!$B${D['12-month target']}"
    g0, t0 = D["cv_grid"] + 2, D["tm_grid"] + 2          # first value row of each 7 x 7 grid (cost of equity -1.5pt)
    r = p.header(4, ("Stress test", "What changes", "Value per share", "Change from the base value", "Change",
                     "12-month value", "Value against the price", "Loss band (1-5)",
                     "Highest net debt / EBITDA in the forecast", "Lowest interest cover in the forecast",
                     "Lowest closing cash", "Basis"), height=44)
    pos = {"sw": {}}
    first = r

    def row(key, label, what, val, tgt=None, facts=None, basis="As of build", base_cell=None):
        nonlocal r
        if key is not None:
            pos[key] = r
        p.put(r, 1, label)
        p.put(r, 2, what)
        p.put(r, 3, val, fmt="num2")
        ref = base_cell or f"$C${first}"
        if r != first:
            p.put(r, 4, f"=IF(AND(ISNUMBER(C{r}),ISNUMBER({ref})),C{r}-{ref},\"\")", fmt="num2")
            p.put(r, 5, f"=IF(AND(ISNUMBER(D{r}),ISNUMBER({ref})),IF({ref}>0,D{r}/{ref},\"\"),\"\")", fmt="pct")
            p.put(r, 8, f"=IF(ISNUMBER(E{r}),IF(-E{r}<{IMPACT_CUTS[0]},1,IF(-E{r}<{IMPACT_CUTS[1]},2,"
                        f"IF(-E{r}<{IMPACT_CUTS[2]},3,IF(-E{r}<{IMPACT_CUTS[3]},4,5)))),\"\")", fmt="0")
        if tgt is not None:
            p.put(r, 6, tgt, fmt="num2")
        p.put(r, 7, f"=IF(AND(ISNUMBER(C{r}),{price}>0),C{r}/{price}-1,\"\")", fmt="pct")
        f = facts or {}
        for c, k, fm in ((9, "nd_ebitda", "x"), (10, "cover", "x"), (11, "min_cash", "num")):
            v = f.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                p.put(r, c, v, fmt=fm)
            elif facts is not None:
                p.put(r, c, "n/a")
            p.ws.cell(r, c).alignment = Alignment(horizontal="right", vertical="top")
        p.put(r, 12, basis)
        p.fit(r, ((1, label), (2, what)))
        for c in range(3, 13):
            p.ws.cell(r, c).alignment = Alignment(horizontal="right" if c < 12 else "center", vertical="top")
        r += 1

    facts = st.get("facts") or {}
    if sc:
        row("base", "Base case", "Every Cover switch at 2 (base), as the model is delivered",
            sc["base"]["value"], sc["base"]["target"], facts.get("base"))
        labels = list(b.switch_label_row)
        row("bear", "All drivers at bear", "Every Cover switch at 3 (bear): " + ", ".join(labels),
            sc["all"]["bear"]["value"], sc["all"]["bear"]["target"], facts.get("all bear"))
        for g in st.get("groups") or []:
            row(("group", g["key"]), g["label"], g["what"], g["value"], g.get("target"), g.get("facts"))
        for s in sc.get("switches") or []:
            pos["sw"][s["label"]] = r
            kind = "a revenue driver" if s["label"] in groups["revenue"] else "a margin, cost or balance sheet driver"
            row(None, f"{s['label']} at bear, alone", f"Only this switch at 3 (bear); it is {kind}",
                s["bear"], s.get("bear_target"), facts.get(f"{s['label']} bear"))
    else:
        row("base", "Base case", "Every Cover switch at 2 (base), as the model is delivered", f"={value}",
            f"={target}", None, basis="Live")
        p.put(r, 1, "Bear cases for the switched drivers")
        p.put(r, 2, "Written by the full check (step 5): the checker recalculates the model once per bear case. "
                    "Until then only the live rows below are filled." if b.switches else
                    "This model has no switched driver, so there is no bear case to run.")
        p.put(r, 12, "Not written yet")
        p.fit(r, ((2, p.ws.cell(r, 2).value),))
        pos["pending"] = r
        r += 1
    live = f"={value}"

    def grid(cell):
        return f"=IF(ISNUMBER(DCF!{cell}),DCF!{cell},\"n/a\")"

    for key, label, what, cv, tm in (
            ("ke", "Cost of equity 1 point higher", "The cost of equity rises by one percentage point; cash flows "
             "unchanged (DCF sensitivity grid)", f"F{g0 + 5}", f"F{t0 + 5}"),
            ("g", "Terminal growth 0.5 point lower", "Terminal growth falls by half a percentage point; forecast "
             "years unchanged (DCF sensitivity grid)", f"E{g0 + 3}", f"E{t0 + 3}"),
            ("keg", "Cost of equity 1 point higher and growth 0.5 point lower", "Both together (DCF sensitivity "
             "grid)", f"E{g0 + 5}", f"E{t0 + 5}")):
        row(key, label, what, grid(cv), grid(tm), None, basis="Live", base_cell=value)
        for c in (9, 10, 11):
            p.put(r - 1, c, "as the base case", font=QUIET).alignment = Alignment(horizontal="right", vertical="top")
    sv = st.get("severe") or {}
    if sc and isinstance(sv.get("value"), (int, float)):
        row("severe", "Severe: all drivers at bear, cost of equity 1 point higher, growth 0.5 point lower",
            "The all-bear run, read at the grid cell one point up in cost of equity and half a point down in growth",
            sv["value"], sv.get("target"), facts.get("all bear"))
    last = r - 1
    if sc:
        r += 1
        pos["stale"] = r
        base_ref = f"$C${pos['base']}"
        p.put(r, 1, f"=IF({b.stale_test(value, base_ref)},\"The model "
                    f"has changed since the as-of-build rows were written ({sc.get('asof', '')}): run the checker "
                    f"again to refresh them.\",\"Current: the base value and the case inputs match the build of "
                    f"{sc.get('asof', '')}.\")", font=Font(bold=True))
    r += 2
    r = p.section(r, "More on reading this sheet")
    for text in (
            "Change is measured from the base value. A bear case is the low end the run gave each switched driver, "
            "with its reason, on the driver's own assumption row; it is a plausible bad outcome, not the worst "
            "imaginable.",
            f"Loss band: 1 = the value falls by under {_pct(IMPACT_CUTS[0])}, 2 = under {_pct(IMPACT_CUTS[1])}, "
            f"3 = under {_pct(IMPACT_CUTS[2])}, 4 = under {_pct(IMPACT_CUTS[3])}, 5 = more. The Risk Register scores "
            "impact on the same bands.",
            "Value against the price compares each stressed value with the current price: a stress that still "
            "leaves the value above the price is the margin of safety.",
            "Net debt / EBITDA, interest cover and closing cash are the weakest year of the forecast in that run "
            "(Credit and Market sheet). A cost of equity or growth shock changes the value, not the statements."):
        r = p.note(r, text, 8)
    p.ws.freeze_panes = "B5"
    b.stress = pos
    b.stress_range = (first, last)
    return p


# ---------------------------------------------------------------- Credit and Liquidity
def credit_sheet(b):
    bw = _bw(b)
    m, rk = b.m, section(b.m)
    cols = b.hcols + b.fcols
    lastc = max(cols + [8])
    widths = [66] + [13] * (lastc - 1)
    p = Page(b, "Credit", "CREDIT AND LIQUIDITY: can the company carry and refinance its debt",
             f"{m['company'].get('units', '')}. Report only. The ratios are formulas over the model's own lines; "
             "agency ratings, the maturity ladder and undrawn credit lines are typed from the sources shown.",
             lastc, widths)
    p.years_row = 3
    for c, y in zip(cols, b.hist + b.fcst):
        p.put(3, c, y, bold=True).alignment = Alignment(horizontal="right")
    R = b.rows["Credit"]
    bs, isn, sch, cf = p.title("BS"), p.title("IS"), p.title("Sch"), p.title("CF")
    debt = [b.rows["BS"][ln["name"]] for ln in m["balance_sheet"]["lines"]
            if ln.get("debt") and ln["name"] in b.rows["BS"]]
    cash = _role_row(b, "BS", "cash")
    oi = _role_row(b, "IS", "operating_income")
    da, da_names = da_rows(b)
    ie = interest_line(b)
    ta = b.rows["BS"].get(m["balance_sheet"].get("total_assets_line"))
    tca, tcl = _named_row(b, "BS", "total current assets"), _named_row(b, "BS", "total current liabilities")
    r = p.section(4, "Debt, cash and earnings")

    def line(name, label, make, fmt="num", only=None, bold=False, word=False):
        nonlocal r
        R[name] = r
        p.put(r, 1, label, bold=bold)
        for c in (only or cols):
            (p.word(r, c, make(L(c)), bold=bold) if word else p.put(r, c, make(L(c)), fmt=fmt, bold=bold)
             ).alignment = Alignment(horizontal="right")
        r += 1
        return r - 1

    line("debt", "Total debt (every borrowing line of the balance sheet)",
         lambda x: "=" + ("+".join(f"{bs}{x}{i}" for i in debt) if debt else "0"))
    if cash:
        line("cash", "Cash", lambda x: f"={bs}{x}{cash}")
    line("net_debt", "Net debt (debt less cash)",
         lambda x: f"={x}{R['debt']}" + (f"-{x}{R['cash']}" if cash else ""), bold=True)
    pre = _role_row(b, "IS", "pretax_income")
    if oi:
        line("oi", "Operating income", lambda x: f"={isn}{x}{oi}")
    elif pre and ie:
        # v2.3 (Deere live, Dec 14): an income statement with no operating income line left credit unmeasured.
        # Operating income is then pretax income with the interest expense added back, on the same consolidated
        # basis as the debt above.
        ref = f"{p.title(ie[0])}"
        line("oi", "Operating income: pretax income plus interest expense (the income statement has no operating "
             "income line)", lambda x: f"={isn}{x}{pre}+ABS(N({ref}{x}{ie[1]}))")
        oi = pre
    rda, rda_names = reported_da(b)
    hl = {L(c) for c in b.hcols}
    if rda or da:
        # v2.4: reported years from the 10-K's own cash flow statement where it shows the add-back; forecast years
        # from the model's depreciation lines. A year with neither reads n/a, never 0.
        rcf = p.title("RCF") if rda else None
        where = []
        if rda:
            where.append(f"reported years: the 10-K cash flow statement's {' + '.join(rda_names)}")
            where.append(f"forecast: Schedules {', '.join(da_names)}" if da else "forecast: n/a, the model has no "
                         "depreciation line")
        else:
            where.append(f"Schedules: {', '.join(da_names)}")

        def da_cell(x):
            if x in hl and rda:
                return (f"=IF(COUNT({','.join(f'{rcf}{x}{i}' for i in rda)})=0,\"n/a\","
                        + "+".join(f"ABS(N({rcf}{x}{i}))" for i in rda) + ")")
            if da:
                return "=" + "+".join(f"{sch}{x}{i}" for i in da)
            return "n/a"
        line("da", "Depreciation and amortization (" + "; ".join(where) + ")", da_cell)
    if oi:
        line("ebitda", "EBITDA (operating income plus depreciation and amortization)" if "da" in R else
             "EBITDA: no depreciation and amortization found in the model or the reported cash flow, so n/a",
             lambda x: (f"=IF(ISNUMBER({x}{R['da']}),{x}{R['oi']}+{x}{R['da']},\"n/a\")" if "da" in R else "n/a"),
             bold=True)
        if rda and da:
            # Stryker (v2.3 live): the model's depreciation line left out the amortization of intangibles, so the
            # forecast's EBITDA sits on a narrower basis than the reported years'. Said, not adjusted.
            line("da_cover", f"Model depreciation as a share of the reported add-back, {b.hist[-1]} (under 100%: "
                             "forecast EBITDA is on a narrower basis than the reported years)",
                 lambda x: (f"=IF(AND(ISNUMBER({x}{R['da']}),{x}{R['da']}>0),("
                            + "+".join(f"{sch}{x}{i}" for i in da) + f")/{x}{R['da']},\"n/a\")"),
                 fmt="pct", only=[b.last_h])
    if ie:
        # a year the line has no figure for (a model that carries interest net of interest income in its history)
        # reads n/a, not 0, and the cover ratios of that year read n/a with it
        line("interest", f"Interest expense ({bw.TITLES[ie[0]]}: {ie[2]})",
             lambda x: f"=IF(N({p.title(ie[0])}{x}{ie[1]})=0,\"n/a\",ABS({p.title(ie[0])}{x}{ie[1]}))")
    if ta:
        line("assets", "Total assets", lambda x: f"={bs}{x}{ta}")
    line("fcfe", "Free cash flow to equity (forecast)", lambda x: f"={cf}{x}{b.rows['CF']['FCFE']}", only=b.fcols)
    r += 1
    r = p.section(r, "Ratios")

    def over(a, d, cond=None):
        # v2.4.1 (Stryker and Philip Morris live, v2.4: a model with no depreciation line reads EBITDA n/a in the
        # forecast, and EBITDA / interest divided that text into #VALUE!): a ratio whose either side is not a
        # number reads n/a
        return lambda x: (f"=IF(AND(ISNUMBER({x}{R[a]}),ISNUMBER({x}{R[d]})),IF({x}{R[d]}>0,{x}{R[a]}/{x}{R[d]},"
                          f"\"n/a\"),\"n/a\")")

    if "ebitda" in R:
        line("debt_ebitda", "Debt / EBITDA", over("debt", "ebitda"), fmt="x")
        line("nd_ebitda", "Net debt / EBITDA", over("net_debt", "ebitda"), fmt="x")
    if "interest" in R and oi:
        line("cover", "Interest cover (operating income / interest expense)", over("oi", "interest"), fmt="x")
        line("ebitda_cover", "EBITDA / interest expense", over("ebitda", "interest"), fmt="x")
    if ta:
        line("debt_assets", "Debt / total assets", over("debt", "assets"), fmt="pct")
    line("fcfe_debt", "Free cash flow to equity / total debt (forecast)", over("fcfe", "debt"), fmt="pct",
         only=b.fcols)
    if cash:
        line("cash_debt", "Cash / total debt", over("cash", "debt"), fmt="pct")
    if tca and tcl:
        line("current", "Current ratio (current assets / current liabilities)",
             lambda x: f"=IF({bs}{x}{tcl}>0,{bs}{x}{tca}/{bs}{x}{tcl},\"n/a\")", fmt="num2")
    r += 1
    r = p.section(r, "Credit risk read from the ratios (fixed thresholds)")
    nde, cov = R.get("nd_ebitda"), R.get("cover")
    a1, a2, a3 = LEVERAGE_CUTS
    c1, c2, c3 = COVER_CUTS
    if nde:
        line("lev_band", f"Leverage band (net debt / EBITDA under {a1:g}x = 1, {a2:g}x = 2, {a3:g}x = 3, else 4)",
             lambda x: f"=IF({x}{R['debt']}<=0,1,IF(NOT(ISNUMBER({x}{R['ebitda']})),\"\",IF(ISNUMBER({x}{nde}),"
                       f"IF({x}{nde}<{a1},1,IF({x}{nde}<{a2},2,IF({x}{nde}<{a3},3,4))),4)))", fmt="0")
    if cov:
        line("cov_band", f"Cover band (interest cover over {c1:g}x = 1, {c2:g}x = 2, {c3:g}x = 3, else 4)",
             lambda x: f"=IF({x}{R['debt']}<=0,1,IF(ISNUMBER({x}{cov}),IF({x}{cov}>{c1},1,IF({x}{cov}>{c2},2,"
                       f"IF({x}{cov}>{c3},3,4))),\"\"))", fmt="0")
    bands = [R[k] for k in ("lev_band", "cov_band") if k in R]
    if bands:
        line("band", "Credit risk band (the worse of the two)",
             lambda x: "=IF(COUNT(" + ",".join(f"{x}{i}" for i in bands) + ")=0,\"\",MAX("
                       + ",".join(f"{x}{i}" for i in bands) + "))", fmt="0")
        line("rating", "Credit risk rating", lambda x: "=" + _word(f"{x}{R['band']}"), bold=True, word=True)
        p.rated(f"{L(cols[0])}{R['rating']}:{L(cols[-1])}{R['rating']}")
    syn_at = None
    if cov:
        syn_at = r
        R["synthetic"] = r
        p.put(r, 1, "Synthetic rating from interest cover (table at the foot of the sheet)")
        r += 1
    r += 1
    lh = L(b.last_h)
    # ---- agency ratings (typed)
    r = p.section(r, "Agency credit ratings (typed from the sources shown)")
    cr = rk.get("credit_ratings") if isinstance(rk.get("credit_ratings"), list) else []
    if cr:
        r = p.header(r, ("Agency", "Rating", "Outlook", "As of", "Source"), height=18)
        for x in cr:
            if not isinstance(x, dict):
                continue
            p.put(r, 1, str(x.get("agency", "")))
            for j, k in enumerate(("rating", "outlook", "as_of", "source")):
                p.put(r, 2 + j, str(x.get(k) if x.get(k) is not None else "")).alignment = \
                    Alignment(horizontal="center")
            r += 1
        if str(rk.get("credit_ratings_note") or "").strip():     # what the run says about the agencies not listed
            r = p.note(r, str(rk["credit_ratings_note"]))
    else:
        r = p.note(r, str(rk.get("credit_ratings_note") or "No agency rating is recorded in this model."))
    r += 1
    # ---- maturity ladder (typed)
    r = p.section(r, "Debt maturities (typed from the debt note)")
    dm = rk.get("debt_maturities") if isinstance(rk.get("debt_maturities"), dict) else {}
    yrs = [(str(k), v) for k, v in (dm.get("years") or {}).items()
           if isinstance(v, (int, float)) and not isinstance(v, bool)]
    # calendar years first, in order; "thereafter" and any other bucket after them, as written
    dated = sorted((k, v) for k, v in yrs if re.fullmatch(r"(19|20)\d\d", k.strip()))
    yrs = dated + [(k, v) for k, v in yrs if not re.fullmatch(r"(19|20)\d\d", k.strip())]
    lad = None
    if yrs:
        r = p.header(r, ("Due in", "Amount", "Share of the total", "Cumulative share"), height=30)
        top = r
        end = top + len(yrs) - 1
        for k, v in yrs:
            p.put(r, 1, k)
            p.put(r, 2, v, fmt="num")
            p.put(r, 3, f"=IF($B${end + 1}>0,B{r}/$B${end + 1},\"\")", fmt="pct")
            p.put(r, 4, f"=IF($B${end + 1}>0,SUM($B${top}:B{r})/$B${end + 1},\"\")", fmt="pct")
            r += 1
        p.put(r, 1, "Total", bold=True)
        p.put(r, 2, f"=SUM(B{top}:B{end})", fmt="num", bold=True)
        lad = {"top": top, "end": end, "total": r}
        r += 1
        p.put(r, 1, "Ladder total / total debt on the balance sheet, last reported year")
        p.put(r, 2, f"=IF({lh}{R['debt']}>0,B{lad['total']}/{lh}{R['debt']},\"n/a\")", fmt="pct")
        r += 1
        nt = dm.get("total")
        if isinstance(nt, (int, float)) and not isinstance(nt, bool) and nt > 0:
            # v2.4: the debt note's own total, typed beside the ladder, so a missing bucket shows as a gap
            p.put(r, 1, "Ladder total / the debt note's own total (100% when no bucket is missing)")
            p.put(r, 2, f"=B{lad['total']}/{nt}", fmt="pct")
            lad["note_total"] = r
            r += 1
        basis = str(dm.get("basis") or "").strip().lower()
        what = {"principal": "The ladder is principal as the note gives it, so it can differ from the balance "
                             "sheet's carrying amount (discounts, leases, fair value adjustments).",
                "carrying": "The ladder is carrying amount, as the balance sheet shows it."}.get(
            basis, "The run did not say whether the ladder is principal or carrying amount.")
        r = p.note(r, f"Source: {dm.get('source', '')}; as of {dm.get('as_of', '')}. {what}")
    else:
        r = p.note(r, str(rk.get("debt_maturities_note") or "No maturity ladder is recorded in this model."))
    r += 1
    # ---- liquidity
    r = p.section(r, "Liquidity")
    uc = rk.get("undrawn_credit") if isinstance(rk.get("undrawn_credit"), dict) else None
    liq = {}

    def one(key, label, value, fmt="num", note=None, bold=False, word=False):
        nonlocal r
        liq[key] = r
        p.put(r, 1, label, bold=bold)
        (p.word(r, 2, value, bold=bold) if word else p.put(r, 2, value, fmt=fmt, bold=bold)).alignment = \
            Alignment(horizontal="right")
        if note:
            p.wide(r, 3, p.width, note, font=QUIET)          # wrapped inside the page, not run off its edge
            for c in (1, 2, 3):                              # a taller row: the three cells sit on one line
                cell = p.ws.cell(r, c)
                cell.alignment = Alignment(horizontal=cell.alignment.horizontal, vertical="center",
                                           wrap_text=c == 3)
        r += 1

    if cash:
        one("cash", f"Cash, {b.hist[-1]}", f"={lh}{R['cash']}")
    if uc and isinstance(uc.get("amount"), (int, float)):
        one("undrawn", "Undrawn committed credit lines", uc["amount"],
            note=f"{uc.get('source', '')}: {uc.get('note', '')}".strip(": "))
    have = [f"B{liq[k]}" for k in ("cash", "undrawn") if k in liq]
    one("on_hand", "Liquidity on hand", "=" + ("+".join(have) if have else "0"), bold=True)
    if lad and not dated:
        lad = None                                   # a ladder with no dated year says nothing about the next 12 months
    if lad:
        # v2.5.3 (outside review of the v2.5.2 runs: Salesforce's ladder, dated 2026-10-31, began with the 6,000 due
        # in its 2028 bucket, and that was read as due within 12 months, so liquidity rated a band worse than it is):
        # the first year counts only when it can fall due within 12 months of the ladder's date
        asof, last = due_limit(dm, b.m)
        k0 = dated[0][0]
        if last is None or int(k0) <= last:
            one("due", f"Debt due within 12 months of the ladder's date ({asof or 'undated'}): the {k0} bucket",
                f"=B{lad['top']}")
        else:
            one("due", f"Debt due within 12 months of the ladder's date ({asof}): none, the ladder's first year {k0} "
                       f"starts after {last}", 0)
        one("cover", "Liquidity cover (liquidity on hand / debt due within 12 months)",
            f"=IF(B{liq['due']}>0,B{liq['on_hand']}/B{liq['due']},\"No debt due\")", fmt="x")
        n3 = min(3, len(dated))
        span = dated[0][0] if n3 == 1 else f"{dated[0][0]} to {dated[n3 - 1][0]}"
        one("due3", f"Debt due in {span}, share of the total",
            f"=IF(B{lad['total']}>0,SUM(B{lad['top']}:B{lad['top'] + n3 - 1})/B{lad['total']},\"\")", fmt="pct")
    one("fcfe1", f"Free cash flow to equity, {b.fcst[0]} (forecast, after interest and net borrowing)",
        f"={L(b.fcols[0])}{R['fcfe']}")
    l1, l2, l3 = LIQUIDITY_CUTS
    if lad:
        one("band", f"Liquidity band (cover of at least {l1:g}x = 1, {l2:g}x = 2, {l3:g}x = 3, else 4)",
            f"=IF(ISNUMBER(B{liq['cover']}),IF(B{liq['cover']}>={l1},1,IF(B{liq['cover']}>={l2},2,"
            f"IF(B{liq['cover']}>={l3},3,4))),1)", fmt="0")
    else:
        one("band", "Liquidity band (needs the maturity ladder)", "=\"\"", fmt="0")
    one("rating", "Liquidity risk rating", "=" + _word(f"B{liq['band']}"), bold=True, word=True)
    p.rated(f"B{liq['rating']}")
    r += 1
    # ---- notes and the synthetic rating table
    r = p.section(r, "Notes")
    r = p.note(r, "Debt is every balance sheet line the model flags as a borrowing, so for a company with a "
                  "finance arm it includes the borrowings that fund customer loans and leases; leverage then reads "
                  "higher than the agencies' view of the industrial business alone. The agency ratings above are "
                  "the cross-check.")
    if not ie:
        r = p.note(r, "No interest expense line was found (an income statement line named \"interest expense\" or "
                      "the schedule line \"Interest expense\"), so cover is not shown and the credit rating reads "
                      "leverage alone. `risk.interest_line: \"IS:<line name>\"` names the line.")
    else:
        src = next((ln for ln in _lines(b, ie[0]) if ln.get("name") == ie[2]), {})
        past = [v for v in (src.get("history") or src.get("reported") or []) if isinstance(v, (int, float)) and v]
        if not past and not src.get("history_formula"):
            r = p.note(r, f"The model's interest expense line ({ie[2]}) has no history: the filings show interest "
                          f"net of interest income in those years. Interest cover therefore starts in "
                          f"{b.fcst[0]}, and the credit rating of the history years reads leverage alone.")
    r = p.note(r, "A rating here is a reading of the ratios on fixed thresholds, not an agency rating and not a "
                  "forecast of default.")
    r += 1
    r = p.section(r, "Synthetic rating table (Damodaran, large non-financial companies, January 2026)")
    r = p.header(r, ("Interest cover of at least", "Reads as"), height=18)
    t0 = r
    for cut, word in SYNTHETIC:
        p.put(r, 1, cut if cut > -1e8 else -1e9, fmt='0.00"x";(0.00"x")' if cut > -1e8 else '"below 0.20x"').alignment = \
            Alignment(horizontal="left")
        p.put(r, 2, word).alignment = Alignment(horizontal="center")
        r += 1
    t1 = r - 1
    r = p.note(r, f"Source: A. Damodaran, Ratings, Interest Coverage Ratios and Default Spread, {SYNTHETIC_SOURCE}. "
                  f"It reads a rating off interest cover alone, so it is a cross-check on the agency ratings above, "
                  f"not a replacement for them.")
    if syn_at:
        for c in cols:
            x = L(c)
            p.word(syn_at, c, f"=IF({x}{R['debt']}<=0,\"No debt\",IF(ISNUMBER({x}{cov}),LOOKUP({x}{cov},"
                              f"$A${t0}:$A${t1},$B${t0}:$B${t1}),\"n/a\"))").alignment = \
                Alignment(horizontal="right")
    p.ws.freeze_panes = "B4"
    here = p.title("Credit")
    b.risk_cells.update({
        # the summary rates credit on the worse of the last reported year and the first forecast year (a model
        # whose interest line has no history is then still rated on cover)
        "credit_band": (f"IF(COUNT({here}${lh}${R['band']},{here}${L(b.fcols[0])}${R['band']})=0,\"\","
                        f"MAX({here}${lh}${R['band']},{here}${L(b.fcols[0])}${R['band']}))") if "band" in R else None,
        "credit_rating": f"{here}${lh}${R['rating']}" if "rating" in R else None,
        "nd_ebitda": f"{here}${lh}${R['nd_ebitda']}" if "nd_ebitda" in R else None,
        "cover": f"{here}${lh}${R['cover']}" if "cover" in R else None,
        "synthetic": f"{here}${lh}${R['synthetic']}" if "synthetic" in R else None,
        "liq_band": f"{here}$B${liq['band']}", "liq_rating": f"{here}$B${liq['rating']}",
        "liq_cover": f"{here}$B${liq['cover']}" if "cover" in liq else None})
    return p


# ---------------------------------------------------------------- Market Risk
def market_sheet(b):
    bw = _bw(b)
    m, rk = b.m, section(b.m)
    D, K = b.rows["DCF"], b.rows["Ke"]
    beta = b.beta if "Beta" in b.ws else None
    tickers = list(beta["series"]) if beta else []
    own = str(m["company"].get("ticker", ""))
    order = ([own] if own in tickers else tickers[:1])
    order += [t for t in tickers if t not in order]
    names = ([order[0], "S&P 500"] + order[1:]) if order else []
    ncols = max(8, 1 + len(names))
    helper = ncols + 2
    p = Page(b, "MRisk", "MARKET RISK: how the share price has behaved and what moves the value",
             "Report only. Price behaviour is computed from the month-end prices on the Beta Data sheet; the value "
             "shocks read the DCF sheet's own grid. Exposures are typed from 10-K Item 7A.", ncols,
             [70] + [13] * (ncols - 1))
    cells = b.risk_cells
    price, value = f"Ke!${L(bw.KE_VALUE)}${K['price']}", f"DCF!$B${D['Value per share']}"
    r0 = p.r0                                       # v2.3: written below Credit and Liquidity, on its sheet
    r = r0 + 4
    rows = {}
    if beta:
        bt = p.title("Beta")
        n = len(beta["months"])
        top = b.beta_data_top
        p1, pn = top + 1, top + n                       # price rows
        first, last = top + 2, top + n                  # return rows
        ncol = len(tickers) + 2
        ret0 = ncol + 2

        def pcol(name):                                 # price column on Beta Data
            return L(2) if name == "S&P 500" else L(3 + tickers.index(name))

        def rcol(name):
            return L(ret0) if name == "S&P 500" else L(ret0 + 1 + tickers.index(name))

        def rets(name):
            return f"{bt}${rcol(name)}${first}:${rcol(name)}${last}"

        def prices(name):
            return f"{bt}${pcol(name)}${p1}:${pcol(name)}${pn}"

        r = p.section(r, f"Price behaviour over {n - 1} months to {str(beta['months'][-1])[:10]}")
        r = p.header(r, ["Measure"] + names, height=18)
        idx = rets("S&P 500")
        # the drawdown helper: each month's fall from the highest month-end close so far
        hr = r0 + 5
        p.put(hr - 1, helper, "Fall from the highest month-end close so far (the columns the largest fall reads)",
              font=QUIET)
        p.put(hr, helper, "Month-end", bold=True)
        for j, nm in enumerate(names):
            p.put(hr, helper + 1 + j, nm, bold=True).alignment = Alignment(horizontal="right")
        for i in range(n):
            rr = hr + 1 + i
            p.put(rr, helper, f"={bt}$A${p1 + i}", fmt="date")
            for j, nm in enumerate(names):
                c = pcol(nm)
                p.put(rr, helper + 1 + j, f"=IFERROR({bt}{c}{p1 + i}/MAX({bt}{c}${p1}:{c}{p1 + i})-1,\"\")",
                      fmt="pct")
        p.ws.column_dimensions[L(helper)].width = 13

        def measure(key, label, make, fmt="pct", only=None):
            nonlocal r
            rows[key] = r
            p.put(r, 1, label)
            for j, nm in enumerate(names):
                if only and nm not in only:
                    continue
                v = make(nm, L(2 + j), j)
                if v is not None:
                    p.put(r, 2 + j, v, fmt=fmt).alignment = Alignment(horizontal="right")
            r += 1

        def err(f):
            return f"=IFERROR({f},\"n/a\")"

        measure("vol", "Annualised volatility (standard deviation of monthly returns x square root of 12)",
                lambda nm, x, j: err(f"STDEV({rets(nm)})*SQRT(12)"))
        measure("beta", "Beta against the S&P 500 (Beta Data sheet)",
                lambda nm, x, j: 1 if nm == "S&P 500" else f"={bt}$B${b.beta_rows[nm]}", fmt="num2")
        measure("rsq", "Share of the moves explained by the market (R-squared)",
                lambda nm, x, j: None if nm == "S&P 500" else f"={bt}$C${b.beta_rows[nm]}", fmt="pct")
        measure("corr", "Correlation with the S&P 500",
                lambda nm, x, j: None if nm == "S&P 500" else err(f"CORREL({rets(nm)},{idx})"), fmt="num2")
        measure("mkt_vol", "Volatility that comes from the market (beta x the index's volatility)",
                lambda nm, x, j: None if nm == "S&P 500" else err(f"ABS({x}{rows['beta']})*$C${rows['vol']}"))
        measure("own_vol", "Volatility that is the company's own",
                lambda nm, x, j: None if nm == "S&P 500" else
                err(f"SQRT(MAX(0,{x}{rows['vol']}^2-{x}{rows['mkt_vol']}^2))"))
        measure("worst", "Worst month", lambda nm, x, j: err(f"MIN({rets(nm)})"))
        measure("best", "Best month", lambda nm, x, j: err(f"MAX({rets(nm)})"))
        measure("down", "Share of months with a loss",
                lambda nm, x, j: err(f"COUNTIF({rets(nm)},\"<0\")/COUNT({rets(nm)})"))
        measure("p5", "A bad month: the 5th percentile of monthly returns (1 month in 20 was worse)",
                lambda nm, x, j: err(f"PERCENTILE({rets(nm)},0.05)"))
        measure("var", "The same from a normal curve (average less 1.645 standard deviations)",
                lambda nm, x, j: err(f"AVERAGE({rets(nm)})-1.645*STDEV({rets(nm)})"))
        measure("p5_usd", "A bad month in dollars a share at today's price",
                lambda nm, x, j: err(f"{x}{rows['p5']}*{price}"), fmt="num2", only=(names[0],))
        measure("dd", "Largest fall from a peak (month-end closes)",
                lambda nm, x, j: err(f"MIN({L(helper + 1 + j)}{hr + 1}:{L(helper + 1 + j)}{hr + n})"))
        measure("from_high", "Latest close against the highest month-end close",
                lambda nm, x, j: err(f"{bt}{pcol(nm)}{pn}/MAX({prices(nm)})-1"))
        measure("chg", f"Price change over the {n - 1} months",
                lambda nm, x, j: err(f"{bt}{pcol(nm)}{pn}/{bt}{pcol(nm)}{p1}-1"))
        r += 1
    else:
        r = p.section(r, "Price behaviour")
        r = p.note(r, "This model carries no month-end price history (no Beta Data sheet), so volatility and "
                      "drawdown are not computed and the market rating reads the register alone.")
        r += 1
    # ---- what a market move does to the value
    r = p.section(r, "What a change in the market's pricing does to the value")
    g0 = D["cv_grid"] + 2
    sens = {}

    def one(key, label, value_f, fmt="num2", second=None, fmt2="pct"):
        nonlocal r
        sens[key] = r
        p.put(r, 1, label)
        p.put(r, 2, value_f, fmt=fmt).alignment = Alignment(horizontal="right")
        if second:
            p.put(r, 3, second, fmt=fmt2).alignment = Alignment(horizontal="right")
        r += 1

    p.put(r, 3, "Change in value", bold=True).alignment = Alignment(horizontal="right")
    r += 1
    one("price", "Current price", f"={price}")
    one("value", "Value per share (base case)", f"={value}")
    one("premium", "Price above (below) the value", f"=IF({value}>0,{price}/{value}-1,\"n/a\")", fmt="pct")
    one("ke", "Cost of equity", f"=DCF!$B${D['Cost of equity']}", fmt="pct2")
    for key, label, cell in (("ke_up", "Value if the cost of equity is 1 point higher", f"F{g0 + 5}"),
                             ("g_down", "Value if terminal growth is 0.5 point lower", f"E{g0 + 3}"),
                             ("both", "Value with both", f"E{g0 + 5}")):
        one(key, label, f"=IF(ISNUMBER(DCF!{cell}),DCF!{cell},\"n/a\")",
            second=f"=IF(AND(ISNUMBER(B{r}),{value}>0),B{r}/{value}-1,\"n/a\")")
    one("tv", "Terminal value share of the value", f"=DCF!$B${D['TV share']}", fmt="pct")
    r += 1
    # ---- rating
    r = p.section(r, "Market risk read from the price history (fixed thresholds)")
    v1, v2, v3 = VOL_CUTS
    d1, d2, d3 = DRAWDOWN_CUTS
    band = {}
    if beta:
        band["vol"] = r
        p.put(r, 1, f"Volatility band (under {v1:.0%} = 1, {v2:.0%} = 2, {v3:.0%} = 3, else 4)")
        p.put(r, 2, "=" + _band_formula(f"B{rows['vol']}", VOL_CUTS), fmt="0").alignment = \
            Alignment(horizontal="right")
        r += 1
        band["dd"] = r
        p.put(r, 1, f"Drawdown band (largest fall smaller than {-d1:.0%} = 1, {-d2:.0%} = 2, {-d3:.0%} = 3, else 4)")
        p.put(r, 2, "=" + _band_formula(f"B{rows['dd']}", DRAWDOWN_CUTS, rising=False), fmt="0").alignment = \
            Alignment(horizontal="right")
        r += 1
    band["band"] = r
    p.put(r, 1, "Market risk band (the worse of the two)")
    p.put(r, 2, (f"=IF(COUNT(B{band['vol']},B{band['dd']})=0,\"\",MAX(B{band['vol']},B{band['dd']}))" if beta
                 else "=\"\""), fmt="0").alignment = Alignment(horizontal="right")
    r += 1
    band["rating"] = r
    p.put(r, 1, "Market risk rating", bold=True)
    p.word(r, 2, "=" + _word(f"B{band['band']}"), bold=True).alignment = Alignment(horizontal="right")
    p.rated(f"B{r}")
    r += 2
    # ---- Item 7A exposures (typed)
    r = p.section(r, "Exposures the company reports (10-K Item 7A, typed)")
    me = rk.get("market_exposures") if isinstance(rk.get("market_exposures"), list) else []
    if me:
        hd = r
        p.put(r, 1, "Exposure", bold=True)
        p.put(r, 2, "What the filing says", bold=True)
        p.put(r, ncols, "Source", bold=True).alignment = Alignment(horizontal="center")
        p.headers.append((r, 1, ncols))
        r += 1
        for x in me:
            if not isinstance(x, dict):
                continue
            p.put(r, 1, str(x.get("exposure", "")))
            src = ", ".join(str(v) for v in (x.get("source"), x.get("where")) if v)
            p.wide(r, 2, ncols - 1, str(x.get("what", "")))
            p.put(r, ncols, src).alignment = WRAP
            p.ws.cell(r, 1).alignment = WRAP
            tall = 12.6 * p.lines_of(src, p.w.get(ncols, 13)) + 3        # a source that wraps is not cut off
            if tall > (p.ws.row_dimensions[r].height or 15.0):
                p.ws.row_dimensions[r].height = tall
            r += 1
        _ = hd
    else:
        r = p.note(r, str(rk.get("market_exposures_note") or "No Item 7A exposure is recorded in this model."))
    r += 1
    r = p.note(r, "A rating here reads five years of price behaviour on fixed thresholds. It says how far the price "
                  "has moved, not where it will go; the cost of equity already charges for the market's share of "
                  "that movement through beta.")
    if not r0:
        p.ws.freeze_panes = "B4"
    p.print_cols = ncols
    here = p.title("MRisk")
    cells.update({"mkt_band": f"{here}$B${band['band']}", "mkt_rating": f"{here}$B${band['rating']}",
                  "vol": f"{here}$B${rows['vol']}" if beta else None,
                  "dd": f"{here}$B${rows['dd']}" if beta else None,
                  "premium": f"{here}$B${sens['premium']}", "ke_up_chg": f"{here}$C${sens['ke_up']}",
                  "tv": f"{here}$B${sens['tv']}"})
    return p


# ---------------------------------------------------------------- Risk Register
REG_COLS = ("#", "Area", "Risk", "What could happen", "Source", "Likelihood (1-5)", "Why this likelihood",
            "Model driver hit", "Value at risk ($ a share)", "Share of value", "Impact (1-5)",
            "Score (likelihood x impact)", "Rating", "How the impact is measured", "What limits it",
            "Warning sign to watch")
REG_WIDTHS = (5, 16, 28, 46, 18, 11, 34, 22, 13, 10, 9, 11, 11, 30, 36, 36, 3)
C_NUM, C_AREA, C_RISK, C_DETAIL, C_SRC, C_LIKE, C_WHY, C_DRIVER, C_VAR, C_SHARE, C_IMPACT, C_SCORE, C_RATING, \
    C_BASIS, C_MIT, C_WARN, C_KEY = range(1, 18)


def register_sheet(b):
    D = b.rows["DCF"]
    reg = register(b.m)
    p = Page(b, "RReg", "RISK REGISTER: each risk, how likely it is and what it would cost",
             "Report only. Likelihood is the run's stated judgment (scale below). Impact is measured by the model "
             "wherever a risk names the driver it hits: the dollars a share lost when that driver goes to its bear "
             "case. Score = likelihood x impact.", 16, REG_WIDTHS)
    value = f"DCF!$B${D['Value per share']}"
    g0 = D["cv_grid"] + 2
    st, stress = getattr(b, "stress", {}), p.title("Stress")
    r = p.header(4, REG_COLS, height=44)
    first = r
    by_area = {a: [] for a, _ in AREAS}
    for i, x in enumerate(reg, start=1):
        area = str(x.get("area", "")).strip().lower()
        by_area.setdefault(area, []).append(r)
        drv = drivers_of(x) or DRIVER_NONE
        p.put(r, C_NUM, i)
        p.put(r, C_AREA, AREA_NAME.get(area, str(x.get("area", ""))))
        p.put(r, C_RISK, str(x.get("risk", "")), bold=True)
        p.put(r, C_DETAIL, str(x.get("detail", "")))
        src = ", ".join(str(v) for v in (x.get("source"), x.get("where")) if v)
        p.put(r, C_SRC, src)
        p.put(r, C_LIKE, x.get("likelihood"), fmt="0")
        p.put(r, C_WHY, str(x.get("likelihood_reason", "")))
        var, base, basis, shown = None, None, "", drv
        if drv == DRIVER_KE:
            shown, base = "Cost of equity", value
            var = f"=IF(ISNUMBER(DCF!F{g0 + 5}),{value}-DCF!F{g0 + 5},\"\")"
            basis = "Live: the value lost when the cost of equity is 1 point higher (DCF grid)"
        elif drv == DRIVER_G:
            shown, base = "Terminal growth", value
            var = f"=IF(ISNUMBER(DCF!E{g0 + 3}),{value}-DCF!E{g0 + 3},\"\")"
            basis = "Live: the value lost when terminal growth is 0.5 point lower (DCF grid)"
        elif drv == DRIVER_NONE:
            shown = "None in the model"
            basis = "Judgment: " + str(x.get("impact_reason", ""))
        elif drv == DRIVER_ALL and "bear" in st:
            shown, base = "Every switched driver", f"{stress}$C${st['base']}"
            var = f"=IF(ISNUMBER({stress}$C${st['bear']}),{base}-{stress}$C${st['bear']},\"\")"
            basis = "As of build: the value lost with every switch at bear (Stress Tests)"
        elif isinstance(drv, list) and "bear" in st and all(k in (st.get("sw") or {}) for k in drv):
            shown, base = " + ".join(drv), f"{stress}$C${st['base']}"
            cells_ = [f"{stress}$C${st['sw'][k]}" for k in drv]
            var = (f"=IF(COUNT({','.join(cells_)},{stress}$C${st['bear']})={len(drv) + 1},MIN({base}-{stress}$C$"
                   f"{st['bear']}," + "+".join(f"({base}-{c})" for c in cells_) + "),\"\")")
            basis = ("As of build: the sum of the losses with each of these switches at bear, alone, and never more "
                     "than the all-bear loss (Stress Tests)")
        elif isinstance(drv, str) and drv in (st.get("sw") or {}):
            base = f"{stress}$C${st['base']}"
            var = f"=IF(ISNUMBER({stress}$C${st['sw'][drv]}),{base}-{stress}$C${st['sw'][drv]},\"\")"
            basis = f"As of build: the value lost with the {drv} switch at bear, alone (Stress Tests)"
        else:
            shown = " + ".join(drv) if isinstance(drv, list) else "Every switched driver" if drv == DRIVER_ALL else drv
            var = NOT_YET
            known = drv == DRIVER_ALL or all(k in b.switch_label_row for k in (drv if isinstance(drv, list)
                                                                              else [drv]))
            basis = ("The value lost with the driver at bear: written by the full check (step 5)" if known
                     else f"{shown} is not a switch of this model")
        p.put(r, C_DRIVER, shown)
        if var is not None:
            p.put(r, C_VAR, var, fmt="num2")
        if base:
            p.put(r, C_SHARE, f"=IF(AND(ISNUMBER({L(C_VAR)}{r}),ISNUMBER({base})),IF({base}>0,"
                              f"{L(C_VAR)}{r}/{base},\"\"),\"\")", fmt="pct")
        if drv == DRIVER_NONE:
            im = x.get("impact")
            p.put(r, C_IMPACT, im if isinstance(im, int) and not isinstance(im, bool) else None, fmt="0")
        else:
            s = f"{L(C_SHARE)}{r}"
            p.put(r, C_IMPACT, f"=IF(ISNUMBER({s}),IF({s}<{IMPACT_CUTS[0]},1,IF({s}<{IMPACT_CUTS[1]},2,"
                               f"IF({s}<{IMPACT_CUTS[2]},3,IF({s}<{IMPACT_CUTS[3]},4,5)))),\"\")", fmt="0")
        lk, im = f"{L(C_LIKE)}{r}", f"{L(C_IMPACT)}{r}"
        sc = f"{L(C_SCORE)}{r}"
        p.put(r, C_SCORE, f"=IF(AND(ISNUMBER({lk}),ISNUMBER({im})),{lk}*{im},\"\")", fmt="0")
        p.word(r, C_RATING, f"=IF(ISNUMBER({sc}),IF({sc}>={SCORE_CUTS[2]},\"High\",IF({sc}>={SCORE_CUTS[1]},"
                           f"\"Elevated\",IF({sc}>={SCORE_CUTS[0]},\"Moderate\",\"Low\"))),\"n/a\")")
        p.put(r, C_BASIS, basis)
        p.put(r, C_MIT, str(x.get("mitigant", "")))
        p.put(r, C_WARN, str(x.get("warning_sign", "")))
        sh = f"{L(C_SHARE)}{r}"
        # the order of the top-five list: score, then the measured share of value, then the register's own order
        p.put(r, C_KEY, f"=IF(ISNUMBER({sc}),{sc}+IF(ISNUMBER({sh}),MAX(0,MIN({sh},0.99))/10,0)-{i}/10000,-{i})",
              font=Font(color="A6A6A6"))
        p.fit(r, [(c, p.ws.cell(r, c).value) for c in (C_AREA, C_RISK, C_DETAIL, C_SRC, C_WHY, C_DRIVER, C_BASIS,
                                                        C_MIT, C_WARN)])
        for c in (C_NUM, C_LIKE, C_IMPACT, C_SCORE, C_RATING):
            p.ws.cell(r, c).alignment = Alignment(horizontal="center", vertical="top")
        for c in (C_VAR, C_SHARE):
            p.ws.cell(r, c).alignment = Alignment(horizontal="right", vertical="top")
        r += 1
    last = r - 1
    if reg:
        p.rated(f"{L(C_RATING)}{first}:{L(C_RATING)}{last}")
        thin = Side(style="hair", color="BFBFBF")
        for rr in range(first, last + 1):
            for c in range(1, C_WARN + 1):
                p.ws.cell(rr, c).border = Border(bottom=thin)
    else:
        r = p.note(r, "This model has no risk register (no `risk:` section in the model file), so the Risk Summary "
                      "rates only what the model and the price history measure: credit, liquidity, market, valuation "
                      "and model risk. A run of the skill writes the register from the 10-K's risk factors.", 8)
    p.ws.column_dimensions[L(C_KEY)].hidden = True
    r += 1
    r = p.section(r, "Scales")
    p.put(r, 2, "Likelihood over the forecast years", bold=True)
    p.put(r, 5, "Impact: share of the value per share lost", bold=True)
    r += 1
    for (n, word), (n2, word2) in zip(LIKELIHOOD, IMPACT):
        p.put(r, 1, n, font=Font(bold=True)).alignment = Alignment(horizontal="center")
        p.put(r, 2, word)
        p.put(r, 4, n2, font=Font(bold=True)).alignment = Alignment(horizontal="right")
        p.put(r, 5, word2)
        r += 1
    r += 1
    for text in (
            f"Rating from the score: under {SCORE_CUTS[0]} Low, {SCORE_CUTS[0]} to {SCORE_CUTS[1] - 1} Moderate, "
            f"{SCORE_CUTS[1]} to {SCORE_CUTS[2] - 1} Elevated, {SCORE_CUTS[2]} and over High.",
            "Value at risk is the loss in the model's value per share if the risk happens as the bear case of its "
            "driver describes. Two risks that hit the same driver show the same figure: they are two ways to the "
            "same loss, not two losses to add.",
            "A risk with no driver in the model (a lawsuit, a cyber incident) carries an impact the run typed, "
            "with its reason in the column \"How the impact is measured\".",
            "Sources name the filing and the part read (S ids resolve on the Sources sheet)."):
        r = p.note(r, text, 8)
    p.ws.freeze_panes = f"{L(C_DETAIL)}5"
    # printed two pages wide at a size that can be read: the risk and the judgment on the first, what the model
    # measures and what to watch on the second, with the number, area and risk repeated
    p.scale, p.col_break = 57, C_DRIVER
    p.title_rows, p.title_cols = "4:4", f"A:{L(C_RISK)}"
    b.register_rows = {"first": first, "last": last, "n": len(reg), "by_area": by_area}
    return p


# ---------------------------------------------------------------- Risk Summary
def summary_sheet(b):
    bw = _bw(b)
    m = b.m
    D = b.rows["DCF"]
    cells, rr = b.risk_cells, b.register_rows
    st = getattr(b, "stress", {})
    reg, stress = p_title(b, "RReg"), p_title(b, "Stress")
    p = Page(b, "RSum", f"RISK SUMMARY: {m['company'].get('name', '')}",
             "Report only: no figure on the risk sheets feeds the valuation, the cost of equity or the rating on "
             "the Cover. Ratings come from the fixed thresholds at the foot of this sheet, so two runs that record "
             "the same facts rate alike.", 8, (34, 13, 13, 13, 13, 13, 46, 62, 14, 4, 4))
    value, price = f"DCF!$B${D['Value per share']}", f"DCF!$B${D['Current price']}"
    J, K = 10, 11                                    # the bands behind the words: measured, register
    # ---- overall
    p.put(4, 1, "Overall risk", font=Font(bold=True, size=12))
    overall = 4
    r = 6
    r = p.section(r, "Risk by area")
    r = p.header(r, ("Area", "Rating", "Score (1 Low to 4 High)", "Measured from the model", "From the register",
                     "Value", "Key measure", "What it reads"), height=44)
    a0 = r
    area_rows = {}
    b.risk_areas = area_rows                         # v2.4: the row of each area, for the tests

    def reg_band(area):
        rows = rr["by_area"].get(area) or []
        if not rows:
            return "=\"\""
        cs = ",".join(f"{reg}${L(C_SCORE)}${i}" for i in rows)
        return (f"=IF(COUNT({cs})=0,\"\",IF(MAX({cs})>={SCORE_CUTS[2]},4,IF(MAX({cs})>={SCORE_CUTS[1]},3,"
                f"IF(MAX({cs})>={SCORE_CUTS[0]},2,1))))")

    def area(key, label, measured=None, register_area=None, val=None, fmt=None, measure="", reads="", reads_fit=None):
        nonlocal r
        area_rows[key] = r
        p.put(r, 1, label, bold=True)
        p.put(r, J, f"={measured}" if measured else "=\"\"", fmt="0", font=Font(color="A6A6A6"))
        p.put(r, K, reg_band(register_area) if register_area else "=\"\"", fmt="0", font=Font(color="A6A6A6"))
        j, k = f"{L(J)}{r}", f"{L(K)}{r}"
        p.put(r, 3, f"=IF(COUNT({j},{k})=0,\"\",MAX({j},{k}))", fmt="0")
        p.word(r, 2, "=" + _word(f"C{r}"), bold=True)
        if measured:
            p.word(r, 4, "=" + _word(j))
        else:
            p.put(r, 4, "not measured", font=QUIET)
        if register_area and rr["by_area"].get(register_area):
            p.word(r, 5, "=" + _word(k))
        elif register_area:
            p.put(r, 5, "no risk recorded", font=QUIET)
        else:
            p.put(r, 5, "not in the register", font=QUIET)
        if val:
            p.put(r, 6, f"={val}", fmt=fmt)
        p.put(r, 7, measure)
        p.put(r, 8, reads)
        p.fit(r, ((1, label), (7, measure), (8, reads_fit or reads)), least=30)
        for c in (2, 3, 4, 5, 6):
            p.ws.cell(r, c).alignment = Alignment(horizontal="center", vertical="top")
        r += 1

    def top_score(area_key):
        rows = rr["by_area"].get(area_key) or []
        if not rows:
            return None
        cs = ",".join(f"{reg}${L(C_SCORE)}${i}" for i in rows)
        return f"IF(COUNT({cs})=0,\"\",MAX({cs}))"

    for key, label, what in (("strategic", "Strategic", "competition, demand, technology, customers, acquisitions"),
                             ("operational", "Operational", "execution, supply chain, people, systems, cyber"),
                             ("legal", "Legal and regulatory", "litigation, regulation, government, tax, "
                              "environment")):
        area(key, label, register_area=key, val=top_score(key), fmt="0",
             measure="Highest score among this area's register risks",
             reads=f"Risk Register: {what}. Likelihood is the run's judgment; impact is the model's bear case "
                   f"where a driver is named.")
    area("credit", "Financial: credit (leverage and cover)", measured=cells.get("credit_band"), register_area="financial",
         val=cells.get("nd_ebitda"), fmt="x", measure=f"Net debt / EBITDA, {b.hist[-1]}",
         reads=f"Credit and Market sheet, credit part: net debt / EBITDA and interest cover, the worse band of {b.hist[-1]} and "
               f"{b.fcst[0]}; beside it, the highest-scored financial risk of the register.")
    area("liquidity", "Financial: liquidity (refinancing)", measured=cells.get("liq_band"), val=cells.get("liq_cover"),
         fmt="x", measure="Cash and undrawn credit lines / debt due within 12 months",
         reads="Credit and Market sheet, credit part: liquidity on hand against the first year of the maturity ladder.")
    area("market", "Market (price behaviour)", measured=cells.get("mkt_band"), register_area="market",
         val=cells.get("vol"), fmt="pct", measure="Annualised volatility of monthly returns, five years",
         reads="Credit and Market sheet, market part (below): volatility and the largest fall from a peak, the worse of the two bands; beside it, "
               "the highest-scored market risk of the register (rates, currencies, commodities, the cycle).")
    # valuation and model risk are measured here, from the DCF sheet
    prem = cells.get("premium")
    a, b_, c = PREMIUM_CUTS
    val_band = (f"IF(AND(ISNUMBER({value}),{value}>0),IF({price}/{value}-1<={a},1,IF({price}/{value}-1<={b_},2,"
                f"IF({price}/{value}-1<={c},3,4))),4)")
    # v2.4 (outside review of the v2.3 runs): the figure is price / value - 1 (Union Pacific 82%), while the words
    # described the fall to value (1 - value / price, 45%). The words now say what the figure is, and give the fall.
    tail = " The further the price sits above the value, the more it rests on outcomes better than the base case."
    reads_f = (f"=IF(AND(ISNUMBER({value}),{value}>0,ISNUMBER({price}),{price}>0),IF({price}>={value},"
               f"\"The price is \"&TEXT({price}/{value}-1,\"0%\")&\" above the model's value; it would have to fall \""
               f"&TEXT(1-{value}/{price},\"0%\")&\" to reach it.{tail}\","
               f"\"The price is \"&TEXT(1-{price}/{value},\"0%\")&\" below the model's value; it would have to rise \""
               f"&TEXT({value}/{price}-1,\"0%\")&\" to reach it.{tail}\"),\"n/a: the model's value is not positive\")")
    area("valuation", "Valuation (price against value)", measured=val_band, val=prem, fmt="pct",
         measure="Price above (below) the model's value per share: price / value - 1",
         reads=reads_f, reads_fit="The price is 82% above the model's value; it would have to fall 45% to reach it."
                                  + tail)
    tv, ks = cells.get("tv"), cells.get("ke_up_chg")
    t1, t2, t3 = TV_CUTS
    k1, k2, k3 = KE_SENS_CUTS
    tvb = f"IF(ISNUMBER({tv}),IF({tv}<{t1},1,IF({tv}<{t2},2,IF({tv}<{t3},3,4))),\"\")"
    ksb = f"IF(ISNUMBER({ks}),IF(-{ks}<{k1},1,IF(-{ks}<{k2},2,IF(-{ks}<{k3},3,4))),\"\")"
    area("model", "Model (how much rests on distant years)", measured=f"IF(COUNT({tvb},{ksb})=0,\"\",MAX({tvb},{ksb}))",
         val=tv, fmt="pct", measure="Terminal value share of the value",
         reads="How much of the value comes after the forecast years, and how far one point of cost of equity "
               "moves it: the larger both are, the more the value depends on inputs nobody can observe.")
    a1 = r - 1
    p.rated(f"B{a0}:B{a1}")
    p.rated(f"D{a0}:E{a1}")
    sc_rng = f"$C${a0}:$C${a1}"
    p.put(overall, J, f"=IF(COUNT({sc_rng})=0,\"\",MAX(ROUND(AVERAGE({sc_rng}),0),MAX({sc_rng})-1))", fmt="0",
          font=Font(color="A6A6A6"))
    p.put(overall, 2, "=" + _word(f"{L(J)}{overall}"), font=Font(bold=True, size=12, color="000000"))
    p.ws.cell(overall, 2).alignment = Alignment(horizontal="center")
    p.rated(f"B{overall}")
    p.put(overall, 3, f"=IF(ISNUMBER({L(J)}{overall}),\"The average of the {a1 - a0 + 1} areas below, and never "
                      f"more than one step under the worst of them. \"&COUNTIF($B${a0}:$B${a1},\"High\")&\" area(s) "
                      f"High, \"&COUNTIF($B${a0}:$B${a1},\"Elevated\")&\" Elevated, \"&COUNTIF($B${a0}:$B${a1},"
                      f"\"Moderate\")&\" Moderate, \"&COUNTIF($B${a0}:$B${a1},\"Low\")&\" Low.\",\"\")", font=QUIET)
    r += 1
    # ---- the risk map
    r = p.section(r, "Risk map: register risks by number (likelihood down, impact across)")
    p.put(r, 1, "Likelihood", bold=True)
    for j, (n, word) in enumerate(IMPACT):
        p.put(r, 2 + j, f"Impact {n}: {word}", bold=True).alignment = CENTRE
    p.headers.append((r, 1, 6))
    p.ws.row_dimensions[r].height = 30
    r += 1
    n_reg = rr["n"]
    for lk, word in reversed(LIKELIHOOD):
        p.put(r, 1, f"{lk}: {word}", bold=True).alignment = Alignment(vertical="center", wrap_text=True)
        for j, (im, _) in enumerate(IMPACT):
            if n_reg:
                parts = [f"IF(AND({reg}${L(C_LIKE)}${i}={lk},{reg}${L(C_IMPACT)}${i}={im}),\"{k} \",\"\")"
                         for k, i in enumerate(range(rr["first"], rr["last"] + 1), start=1)]
                cell = p.put(r, 2 + j, "=TRIM(" + "&".join(parts) + ")", font=Font(bold=True, color="000000"))
            else:
                cell = p.put(r, 2 + j, None)
            cell.fill = _fill(FILL[band_of_score(lk * im)])
            cell.alignment = CENTRE
            edge = Side(style="thin", color="FFFFFF")
            cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
        p.ws.row_dimensions[r].height = 30
        r += 1
    p.put(r, 1, "Colour of a cell: its score band", font=QUIET)
    for j, word in enumerate(BANDS):
        cell = p.put(r, 2 + j, word)
        cell.fill = _fill(FILL[word])
        cell.alignment = Alignment(horizontal="center")
    r += 2
    # ---- top five
    p.row_breaks.append(r - 1)                       # printed: the areas and the map on one page, the rest on the next
    r = p.section(r, "Top five risks by score")
    r = p.header(r, ("Rank", "Risk #", "Score", "Rating", "Likelihood", "Impact", "Risk", "Warning sign to watch",
                     "Value at risk ($ a share)"), height=30)
    t0 = r
    if n_reg:
        rng = lambda c: f"{reg}${L(c)}${rr['first']}:${L(c)}${rr['last']}"    # noqa: E731
        keys = rng(C_KEY)
        for k in range(1, 6):
            idx = f"MATCH(LARGE({keys},{k}),{keys},0)"

            def pick(c, k=k, idx=idx):
                got = f"INDEX({rng(c)},{idx})"
                if c == C_VAR:                       # a typed impact has no dollars a share: say so, not 0
                    got = f"IF({got}=\"\",\"typed impact\",{got})"
                return f"=IFERROR(IF(LARGE({keys},{k})>0,{got},\"\"),\"\")"
            p.put(r, 1, k).alignment = Alignment(horizontal="center", vertical="top")
            for c, src, fm in ((2, C_NUM, "0"), (3, C_SCORE, "0"), (4, C_RATING, None), (5, C_LIKE, "0"),
                               (6, C_IMPACT, "0"), (9, C_VAR, "num2")):
                (p.put(r, c, pick(src), fmt=fm) if fm == "num2" else p.word(r, c, pick(src))).alignment = \
                    Alignment(horizontal="center", vertical="top")
            p.word(r, 7, f"=IFERROR(IF(LARGE({keys},{k})>0,INDEX({rng(C_AREA)},{idx})&\": \"&INDEX({rng(C_RISK)},"
                         f"{idx}),\"\"),\"\")", bold=True)
            p.word(r, 8, pick(C_WARN))
            p.fit(r, ((7, "x" * 60), (8, "x" * 110)))
            r += 1
        p.rated(f"D{t0}:D{r - 1}")
    else:
        r = p.note(r, "No register in this model: see the Risk Register sheet.")
    r += 1
    # ---- stress tests in one view
    r = p.section(r, "Stress tests in one view (Stress Tests sheet)")
    r = p.header(r, ("", "Value per share", "Against the price"), height=30)

    def view(label, cell):
        nonlocal r
        p.put(r, 1, label)
        p.fit(r, ((1, label),))
        p.put(r, 2, cell, fmt="num2").alignment = Alignment(horizontal="center", vertical="top")
        p.put(r, 3, f"=IF(AND(ISNUMBER(B{r}),{price}>0),B{r}/{price}-1,\"\")", fmt="pct").alignment = \
            Alignment(horizontal="center", vertical="top")
        r += 1

    view("Current price", f"={price}")
    view("Base case", f"={stress}$C${st['base']}")
    if "bear" in st:
        view("All drivers at bear (as of build)", f"={stress}$C${st['bear']}")
    view("Cost of equity 1 point higher and growth 0.5 point lower (live)", f"={stress}$C${st['keg']}")
    if "severe" in st:
        view("Severe: all of the above together (as of build)", f"={stress}$C${st['severe']}")
    if "bear" not in st:
        r = p.note(r, "The bear cases are written by the full check (step 5); until then this view shows the live "
                      "rows only.")
    r += 1
    # ---- how the ratings are set
    r = p.section(r, "How the ratings are set (fixed in the skill's code, the same for every company)")
    lv, cv, lq = LEVERAGE_CUTS, COVER_CUTS, LIQUIDITY_CUTS
    for text in (
            "Low: little in this area threatens the value. Moderate: worth watching. Elevated: a real chance of a "
            "loss a shareholder would notice. High: this area alone could change the investment case.",
            f"Register areas (strategic, operational, legal and regulatory; financial and market beside their "
            f"measured rows): the highest score of the area's risks. Score = likelihood (1-5) x impact (1-5); "
            f"under {SCORE_CUTS[0]} Low, under {SCORE_CUTS[1]} Moderate, under {SCORE_CUTS[2]} Elevated, else High. "
            f"Impact bands: value lost under {_pct(IMPACT_CUTS[0])} = 1, under {_pct(IMPACT_CUTS[1])} = 2, under "
            f"{_pct(IMPACT_CUTS[2])} = 3, under {_pct(IMPACT_CUTS[3])} = 4, more = 5.",
            f"Credit: net debt / EBITDA under {lv[0]:g}x Low, under {lv[1]:g}x Moderate, under {lv[2]:g}x Elevated, "
            f"else High; interest cover over {cv[0]:g}x Low, over {cv[1]:g}x Moderate, over {cv[2]:g}x Elevated, "
            f"else High; the worse of the two, in the worse of the last reported year and the first forecast year.",
            f"Liquidity: (cash + undrawn committed credit lines) / debt due within 12 months of at least {lq[0]:g}x "
            f"Low, {lq[1]:g}x Moderate, {lq[2]:g}x Elevated, else High.",
            f"Market: annualised volatility under {_pct(VOL_CUTS[0])} Low, under {_pct(VOL_CUTS[1])} Moderate, under "
            f"{_pct(VOL_CUTS[2])} Elevated, else High; largest fall from a peak smaller than "
            f"{_pct(-DRAWDOWN_CUTS[0])} Low, {_pct(-DRAWDOWN_CUTS[1])} Moderate, {_pct(-DRAWDOWN_CUTS[2])} "
            f"Elevated, else High; the worse of the two.",
            f"Valuation: price at or below the value Low; up to {_pct(PREMIUM_CUTS[1])} above Moderate; up to "
            f"{_pct(PREMIUM_CUTS[2])} above Elevated; more High.",
            f"Model: terminal value under {_pct(TV_CUTS[0])} of the value Low, under {_pct(TV_CUTS[1])} Moderate, "
            f"under {_pct(TV_CUTS[2])} Elevated, else High; value lost for one more point of cost of equity under "
            f"{_pct(KE_SENS_CUTS[0])} Low, under {_pct(KE_SENS_CUTS[1])} Moderate, under {_pct(KE_SENS_CUTS[2])} "
            f"Elevated, else High; the worse of the two.",
            "Overall: the average of the area scores, rounded, and never more than one step below the worst area. "
            "An area with nothing to rate is left out of the average."):
        r = p.note(r, text)
    for c in (J, K):
        p.ws.column_dimensions[L(c)].hidden = True
    p.ws.freeze_panes = "A4"
    p.print_cols = 9                                 # the top five's value at risk is the ninth column
    return p


def p_title(b, key):
    return f"'{_bw(b).TITLES[key]}'!"


# ---------------------------------------------------------------- what the checker reads in a scenario copy
def scenario_facts(b, get):
    """The weakest forecast year of one recalculated copy: highest net debt / EBITDA, lowest interest cover.
    `get(sheet key, row, column)` returns a recalculated value."""
    R = b.rows.get("Credit") or {}
    out = {}

    def series(name):
        if name not in R:
            return []
        return [v for v in (get("Credit", R[name], c) for c in b.fcols)
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
    nd, cv = series("nd_ebitda"), series("cover")
    if nd:
        out["nd_ebitda"] = max(nd)
    if cv:
        out["cover"] = min(cv)
    return out


def severe_cells(b):
    """(value cell, 12-month cell) on the DCF sheet for cost of equity +1 point and growth -0.5 point."""
    D = b.rows["DCF"]
    return (D["cv_grid"] + 7, 5), (D["tm_grid"] + 7, 5)


# ---------------------------------------------------------------- entry point
def add(b):
    """Write the five risk sheets. Called after the charts; changes no cell on any other sheet."""
    if any(k not in b.ws for k in SHEETS):
        return
    b.risk_layout, b.risk_cells = {}, {}
    stress_sheet(b)
    credit_sheet(b)
    market_sheet(b)
    register_sheet(b)
    summary_sheet(b)
