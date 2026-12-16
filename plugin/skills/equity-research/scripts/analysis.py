"""The four analysis sheets of the workbook (v2.2; Sravan, December 14 2026, who asked for them as separate sheets:
"lets keep the sheets as individual as possible").

build_workbook.py calls add(builder) once every other sheet, the charts and the risk sheets are written. Four sheets
follow the Charts sheet, in the "analysis" group of tabs: Scenarios, Price Implied, Returns and Earnings Quality.
(v2.3: on two sheets, Price Implied below the Scenarios and Earnings Quality below Returns, on "Returns and
Quality".)

Report only (rule 0.31). Nothing here feeds the valuation: no cell of the model reads one of these sheets, so the
value per share, the cost of equity and the Cover rating are what they were.

Three kinds of figure, and each sheet says which is which:
  live          formulas over the model's own cells: every ratio on Returns and Earnings Quality, every figure on
                Price Implied (the two solves are worked in cells, beside the sheet), and the weighting on Scenarios.
  as of build   the bear and bull values on Scenarios. They need the whole model recalculated with the Cover switches
                moved, which only the checker can do; it hands them to the builder as builder.scenarios, and they
                are typed in beside a line that says when the model has moved on since.
  typed         the three probabilities on Scenarios: the run's judgment, written with its reason in the model
                file's `scenarios:` section. They are input cells; change them and the weighted figures follow.

The readings (Clear / Watch / Flag, and the sentences beside the implied figures) come from the thresholds below and
nowhere else, so two runs that reach the same figures read alike. They are screens, not verdicts: a flag says where
to look in the filings, not what is there.

Rows are found through the builder's row map, the model's roles and the links the Reported Cash Flow sheet already
carries to the model. Three balance sheet groups have no role and are found by name, and each sheet names the
lines it used: receivables, inventories and payables.
"""
import re

from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter as L

import risk
from risk import QUIET, Page

SHEETS = ("Scen", "Implied", "Returns", "EQ")
CASES = (("bear", "Bear", 3), ("base", "Base", 2), ("bull", "Bull", 1))
START = {"bear": 0.25, "base": 0.50, "bull": 0.25}       # the weights shown until the run gives its own
# the reverse DCF: the two solves bracket the answer the way verify_model.reverse_dcf does, and halve it STEPS times
STEPS = 40
G_LOW, G_GAP = -0.10, 0.0005          # terminal growth is searched from -10% to the cost of equity less 0.05 point
KE_GAP, KE_HIGH = 0.0005, 0.60        # the cost of equity from terminal growth plus 0.05 point to 60%
ROE_GAP = 0.05                        # a terminal return this far above the company's own record is called out
LEV_MAX = 10                          # v2.3 (McDonald's live): equity under a tenth of assets is too thin for a
#                                       return on equity to mean anything; the ratio reads n/a
VERDICTS = ("Clear", "Watch", "Flag")
VERDICT_FILL = {"Clear": risk.FILL["Low"], "Watch": risk.FILL["Moderate"], "Flag": risk.FILL["High"]}
# Earnings quality scan: (name, a higher figure is worse?, Clear up to, Flag from). Fixed here, shown on the sheet.
SCAN = (("conv", False, 0.90, 0.60), ("accr", True, 0.05, 0.10), ("fcf", False, 0.70, 0.40),
        ("rec", True, 0.10, 0.25), ("inv", True, 0.10, 0.25), ("sbc", True, 0.10, 0.25), ("dil", True, 0.01, 0.03),
        ("capdep", False, 0.80, 0.50), ("fc_conv", True, 0.15, 0.30), ("fc_fcfe", True, 0.15, 0.30))
RIGHT = Alignment(horizontal="right", vertical="top")
LABEL_FITS = 76                       # characters a label column of the year tables shows on one line
NA = '"n/a"'


def _n(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---------------------------------------------------------------- the scenarios section of the model file
def scenario_section(m):
    s = m.get("scenarios")
    return s if isinstance(s, dict) else {}


def weights(m):
    """(the three probabilities, True when the run gave them). The starting point stands in until it does."""
    p = scenario_section(m).get("probabilities")
    if isinstance(p, dict) and all(_n(p.get(k)) for k in START) and sum(p[k] for k in START) > 0:
        return {k: float(p[k]) for k in START}, True
    return dict(START), False


def problems(m):
    """What is wrong or missing in the model's `scenarios:` section, as (hard, soft): hard items are format errors
    the compiler stops on and the checker fails; soft items are what is still to give (a warning: the sheet then
    shows the starting weights and says so). A model with no switched driver has no bear or bull case to weight."""
    hard, soft = [], []
    if not risk.switch_labels(m):
        return hard, soft
    start = " / ".join(f"{k} {START[k]:.0%}" for k in ("bull", "base", "bear"))
    s = m.get("scenarios")
    if s is None:
        return hard, [f"scenarios: no probabilities for the three cases (probabilities: {{bull, base, bear}} and "
                      f"reason); the Scenarios sheet shows the starting point {start}"]
    if not isinstance(s, dict):
        return ["scenarios: expected a mapping (probabilities: {bull, base, bear}, reason)"], soft
    p = s.get("probabilities")
    if p is None:
        soft.append(f"scenarios.probabilities: {{bull, base, bear}}, adding to 1; the sheet shows the starting "
                    f"point {start}")
    elif not isinstance(p, dict) or set(map(str, p)) != set(START) or not all(_n(v) for v in p.values()):
        hard.append("scenarios.probabilities: expected three numbers, {bull: 0.25, base: 0.50, bear: 0.25}")
    else:
        if any(v < 0 or v > 1 for v in p.values()):
            hard.append("scenarios.probabilities: each is a share between 0 and 1 (write 0.25 for 25%)")
        elif abs(sum(p.values()) - 1) > 0.001:
            hard.append(f"scenarios.probabilities: bull + base + bear is {sum(p.values()):.3f}; they must add to 1")
    if p is not None and not str(s.get("reason") or "").strip():
        soft.append("scenarios.reason: why these probabilities (what makes the bear or the bull case more or less "
                    "likely for this company today)")
    return hard, soft


def expected(values, w):
    """The probability-weighted figure of three cases ({bear, base, bull} each), or None."""
    if not all(_n(values.get(k)) for k in START) or sum(w.values()) <= 0:
        return None
    return sum(values[k] * w[k] for k in START) / sum(w.values())


# ---------------------------------------------------------------- where things sit in the model
def _tail(ln):
    return str(ln.get("concept") or "").split(":")[-1]


def _norm(s):
    return re.sub(r"\s+", "", str(s or ""))


def equity_rows(b):
    """Balance sheet rows of shareholders' equity (every equity line, noncontrolling interests aside) and of the
    noncontrolling interests.

    v2.4 (Philip Morris live, Dec 14): a line the company shows positive and subtracts inside its equity total
    ("Less: cost of repurchased stock") reaches the model as a contra line of kind asset. It is returned as a negative
    row number, so the sum is the company's own total (Sravan: "do as the company did in previous years")."""
    own, nci = [], []
    lines = b.m["balance_sheet"]["lines"]
    first_eq = next((i for i, ln in enumerate(lines) if ln.get("kind") == "equity"), None)
    tle = b.m["balance_sheet"].get("total_liabilities_and_equity_line")
    for i, ln in enumerate(lines):
        if ln["name"] not in b.rows["BS"] or ln.get("header"):
            continue
        if ln.get("kind") == "equity":
            nm = ln["name"].lower()
            minority = any(w in nm for w in ("noncontrolling", "non-controlling", "minority")) or \
                "minorityinterest" in _tail(ln).lower()
            (nci if minority else own).append(b.rows["BS"][ln["name"]])
        elif ln.get("kind") == "asset" and first_eq is not None and i > first_eq and ln["name"] != tle:
            own.append(-b.rows["BS"][ln["name"]])           # contra equity: shown positive, subtracted
    return own, nci


def signed_sum(refs_of, rows):
    """(plain refs, the signed sum) of rows where a negative row number is subtracted (see equity_rows)."""
    plus = [refs_of(r) for r in rows if r > 0]
    minus = [refs_of(-r) for r in rows if r < 0]
    total = (f"SUM({','.join(plus)})" if plus else "0") + (f"-SUM({','.join(minus)})" if minus else "")
    return plus + minus, total


def bs_group(b, kind, words, concepts=(), avoid=()):
    """(rows, names) of the balance sheet lines of one kind whose name holds one of the words, or whose tag is one
    of the concepts. These groups have no role in the model file, so the sheet lists the names it used."""
    rows, names = [], []
    for ln in b.m["balance_sheet"]["lines"]:
        if ln.get("kind") != kind or ln.get("header") or ln["name"] not in b.rows["BS"]:
            continue
        nm = ln["name"].lower()
        if any(a in nm for a in avoid):
            continue
        if _tail(ln) in concepts or any(w in nm for w in words):
            rows.append(b.rows["BS"][ln["name"]])
            names.append(ln["name"])
    return rows, names


def receivables(b):
    return bs_group(b, "asset", ("receivable",), ("AccountsReceivableNetCurrent", "ReceivablesNetCurrent"),
                    avoid=("financ", "tax", "long-term", "noncurrent", "non-current"))


def inventories(b):
    return bs_group(b, "asset", ("inventor",), ("InventoryNet",))


def payables(b):
    return bs_group(b, "liability", ("accounts payable", "trade payable", "payables"),
                    ("AccountsPayableCurrent", "AccountsPayableTradeCurrent",
                     "AccountsPayableAndAccruedLiabilitiesCurrent"),
                    avoid=("tax", "dividend", "financ", "interest", "long-term", "noncurrent", "non-current"))


def rcf_row(b, links=(), concepts=(), pattern=None, role=None, before=None):
    """(row, name) of one line of the Reported Cash Flow sheet, or None: by role, else by the model cell its
    forecast shows, else by its tag, else by its name. `before`: only lines above that row (the operating section
    ends at the cash from operations line)."""
    if "RCF" not in b.ws:
        return None
    lines = [ln for ln in risk._lines(b, "RCF") if not ln.get("header") and ln["name"] in b.rows["RCF"]
             and (before is None or b.rows["RCF"][ln["name"]] < before)]
    want = {_norm(x) for x in links}
    tests = ((lambda ln: bool(role) and ln.get("role") == role),
             (lambda ln: bool(want) and _norm(ln.get("forecast")) in want),
             (lambda ln: bool(concepts) and _tail(ln) in concepts),
             (lambda ln: bool(pattern) and re.search(pattern, ln["name"].lower()) is not None))
    for test in tests:
        for ln in lines:
            if test(ln):
                return b.rows["RCF"][ln["name"]], ln["name"]
    return None


def cash_rows(b):
    """Lines of the Reported Cash Flow sheet the two ratio sheets read in the history years."""
    cfo = rcf_row(b, ("{CF:Cash from operating activities}",),
                  ("NetCashProvidedByUsedInOperatingActivities",
                   "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"), r"^(net )?cash .*operat")
    return {
        "cfo": cfo,
        "div": rcf_row(b, ("-{Eq:Dividends}",), ("PaymentsOfDividends", "PaymentsOfDividendsCommonStock",
                                                 "PaymentsOfOrdinaryDividends"), r"dividends? paid|^dividends$"),
        "buy": rcf_row(b, ("{CF:Repurchases}",), ("PaymentsForRepurchaseOfCommonStock",),
                       r"repurchase|purchases? of (common|treasury) stock|stock for treasury"),
        # share-based pay is an add-back in the operating section; a line of that name further down is the cash
        # from share plans, a financing item
        "sbc": rcf_row(b, (), ("ShareBasedCompensation",), r"(stock|share|equity)[- ]based comp|stock compensation",
                       before=cfo[0]) if cfo else None,
        "fcfe": rcf_row(b, role="fcfe_comparable") or rcf_row(b, role="fcfe"),
    }


def role_label(b, key, role, word):
    """`word`, with the model's own name for the line when it says more (\"Depreciation and amortization\")."""
    for ln in risk._lines(b, key):
        if ln.get("role") == role:
            nm = str(ln.get("label") or ln["name"]).strip()
            return word if nm.lower() == word.lower() else f"{word} (Schedules: {nm})"
    return word


def case_figures(b, get):
    """What the Scenarios sheet shows of one recalculated copy beside its value: the last forecast year's revenue,
    operating income and net income, and the forecast's FCFE added up. `get(sheet key, row, column)` returns a
    recalculated value."""
    out, last = {}, b.fcols[-1]
    for name, row in (("revenue", risk._role_row(b, "IS", "revenue")),
                      ("operating_income", risk._role_row(b, "IS", "operating_income")),
                      ("net_income", b.rows["IS"].get(b.m["income_statement"].get("net_income_line")))):
        v = get("IS", row, last) if row else None
        if _n(v):
            out[name] = v
    f = [get("CF", b.rows["CF"]["FCFE"], c) for c in b.fcols]
    if all(_n(v) for v in f):
        out["fcfe"] = sum(f)
    return out


# ---------------------------------------------------------------- formulas shared by the sheets
def _ratio(a, d):
    return f"=IF(AND(ISNUMBER({a}),ISNUMBER({d})),IF({d}>0,{a}/{d},{NA}),{NA})"


def _less(a, c):
    return f"=IF(AND(ISNUMBER({a}),ISNUMBER({c})),{a}-{c},{NA})"


def _grow(cur, prev):
    return f"=IF(AND(ISNUMBER({cur}),ISNUMBER({prev})),IF({prev}>0,{cur}/{prev}-1,{NA}),{NA})"


def _times(*cells):
    return "=IF(AND(" + ",".join(f"ISNUMBER({c})" for c in cells) + ")," + "*".join(cells) + f",{NA})"


def _average(cur, prev):
    """The average of a year-end balance and the one before it; the first year stands on its own balance."""
    return f"=IF(ISNUMBER({cur}),IF(ISNUMBER({prev}),({prev}+{cur})/2,{cur}),{NA})"


def value_formula(b, k, g):
    """The DCF sheet's value per share as one expression, at a trial cost of equity k and terminal growth g (cell
    references). It is the expression that fills the DCF sheet's own sensitivity grid, read from another sheet."""
    D, d = b.rows["DCF"], "DCF!"
    c1, c2 = L(3), L(2 + b.nf)
    w, t = D["cv_w"], D["cv_t"]
    tf = b.terminal_fcfe_expr(g)         # v2.5: the Derived Cash Flow's terminal year, worked out at g
    noa = f"+{d}$B${D['noa_total']}" if "noa_total" in D else ""
    return (f"(SUMPRODUCT({d}${c1}${w}:${c2}${w}/(1+{k})^{d}${c1}${t}:${c2}${t})+({tf})/({k}-{g})/(1+{k})^"
            f"{d}${c2}${t}{noa})/{d}$B${D['Shares, current (millions)']}")


def _tops(p, first=3):
    """Every filled cell of a page sits at the top of its row (a row grows when one of its texts wraps), table
    headers aside."""
    heads = {(r, c) for r, c1, c2 in p.headers for c in range(c1, c2 + 1)}
    for row in p.ws.iter_rows(min_row=first):
        for cell in row:
            if cell.value is None or (cell.row, cell.column) in heads:
                continue
            a = cell.alignment
            cell.alignment = Alignment(horizontal=a.horizontal, vertical="top", wrap_text=a.wrap_text,
                                       indent=a.indent)


INDENT = Alignment(wrap_text=True, vertical="top", indent=1)


class Years:
    """A sheet whose columns are the model's years. Rows are declared first and placed before any is written, so a
    ratio near the top can read a figure that sits further down ("the figures behind the ratios")."""

    def __init__(self, b, key, title, note, first_row=4, years_row=3, r0=None):
        self.b, self.cols = b, b.hcols + b.fcols
        lastc = max(self.cols + [8])
        self.p = Page(b, key, title, note, lastc, [62] + [13] * (lastc - 1), r0=r0)
        self.p.years_row = self.years_row = years_row
        self.p.title_rows = f"${years_row}:${years_row}"       # printed: the years head every later page too
        self.R, self.items, self.first_row = b.rows[key], [], first_row

    def section(self, text):
        self.items.append(("section", text))

    def gap(self):
        self.items.append(("gap",))

    def line(self, name, label, make, fmt="num", bold=False):
        """make(x, c): the cell of column letter x (index c), or None to leave it empty."""
        self.items.append(("line", name, label, make, fmt, bold))

    def has(self, *names):
        return all(any(it[0] == "line" and it[1] == n for it in self.items) for n in names)

    def place(self):
        r = self.first_row
        for it in self.items:
            if it[0] == "line":
                self.R[it[1]] = r
            r += 1
        self.end = r
        return r

    def at(self, name, x):
        return f"{x}{self.R[name]}"

    def span(self, name, cols):
        return f"{L(cols[0])}{self.R[name]}:{L(cols[-1])}{self.R[name]}"

    def write(self):
        p, b, r = self.p, self.b, self.first_row
        for c, y in zip(self.cols, b.hist + b.fcst):
            p.put(self.years_row, c, y, bold=True).alignment = Alignment(horizontal="right")
        for it in self.items:
            if it[0] == "section":
                p.section(r, it[1])
            elif it[0] == "line":
                _, _name, label, make, fmt, bold = it
                p.put(r, 1, label, bold=bold)
                tall = len(label) > LABEL_FITS      # a label the column cannot show on one line is wrapped, not
                if tall:                            # cut off by the first year's figure
                    p.fit(r, ((1, label),))
                for c in self.cols:
                    v = make(L(c), c)
                    if v is not None:
                        p.put(r, c, v, fmt=fmt, bold=bold).alignment = RIGHT if tall else \
                            Alignment(horizontal="right")
            r += 1


def _source(b, p, hist, fcst):
    """A row that reads the model: `hist` and `fcst` are (sheet key, rows, absolute?) for the history and the
    forecast years, or None where the model has no such figure (the cell then reads n/a)."""
    def make(x, c):
        spec = hist if c in b.hcols else fcst
        if not spec or not spec[1]:
            return "n/a"
        if spec[0] == "TYPED":                       # v2.3: figures typed from a source, one per history year
            v = spec[1][b.hcols.index(c)] if b.hcols.index(c) < len(spec[1]) else None
            return v if isinstance(v, (int, float)) else "n/a"
        key, rows, absolute = spec
        if any(r < 0 for r in rows):                 # v2.4: a contra line subtracted (equity_rows)
            refs, total = signed_sum(lambda r: f"{p.title(key)}{x}{r}", rows)
            return f"=IF(COUNT({','.join(refs)})=0,{NA},{total})"
        refs = [f"{p.title(key)}{x}{r}" for r in rows]
        if len(refs) == 1:
            return f"=IF(ISNUMBER({refs[0]}),{'ABS(' + refs[0] + ')' if absolute else refs[0]},{NA})"
        return f"=IF(COUNT({','.join(refs)})=0,{NA},SUM({','.join(refs)}))"
    return make


def _both(key, rows, absolute=False):
    spec = (key, [r for r in rows if r], absolute)
    return spec, spec


def property_dep(b):
    """v2.3 (Adobe and Deere live): the draft's `property_depreciation` of the schedule's depreciation line, when it
    still belongs to the line's history (a run that retyped the history makes it stale, and it is then not used).
    Returns (label, history spec, forecast spec, format) for a figures row, or None."""
    dep = next((ln for ln in b.m.get("schedules", {}).get("lines", []) if ln.get("role") == "depreciation"), None)
    pd_ = (dep or {}).get("property_depreciation") or {}
    hist = [abs(v) if isinstance(v, (int, float)) else None for v in (dep or {}).get("history") or []]
    vals = pd_.get("history") or []
    if not pd_ or [abs(v) if isinstance(v, (int, float)) else None for v in pd_.get("of") or []] != hist \
            or len(vals) != len(hist) or dep["name"] not in b.rows["Sch"]:
        return None
    vals = vals[-b.nh:] if len(vals) >= b.nh else [None] * (b.nh - len(vals)) + list(vals)
    label = (f"Property depreciation (history: {pd_.get('basis', '')}"
             + (f", {pd_['source']}" if pd_.get("source") else "") + "; forecast: the model's depreciation)")
    return (label, ("TYPED", vals, False), ("Sch", [b.rows["Sch"][dep["name"]]], True), "num")


# ---------------------------------------------------------------- Scenarios
def scenarios_sheet(b):
    bw = risk._bw(b)
    m, sc, D = b.m, b.scenarios or None, b.rows["DCF"]
    w, given = weights(m)
    reason = str(scenario_section(m).get("reason") or "").strip()
    p = Page(b, "Scen", "SCENARIOS: bear, base and bull, weighted by probability",
             "Report only: nothing on this sheet feeds the valuation or the Cover rating. The bear and bull values "
             "are the checker's own runs with the Cover switches moved; the probabilities are input cells.", 6,
             (50, 15, 15, 15, 19, 78))
    p.lead("bear and bull move every switched driver to the low or high end the run gave it; the weighted value is "
           "a second opinion on the price, not the rating, and the probabilities are yours to change.")
    value, target = f"DCF!$B${D['Value per share']}", f"DCF!$B${D['12-month target']}"
    price = f"DCF!$B${D['Current price']}"
    r = p.header(4, ("", "Bear", "Base", "Bull", "Probability-weighted", "Basis"), height=30)
    pos = {}

    def row(key, label, cells, fmt, basis, weighted=None, bold=False):
        nonlocal r
        pos[key] = r
        p.put(r, 1, label, bold=bold)
        for j, v in enumerate(cells):
            if v is not None:
                fill = bw.YELLOW if key == "p" else None
                p.put(r, 2 + j, v, fmt=fmt, bold=bold, fill=fill).alignment = RIGHT
        if weighted is not None:
            p.put(r, 5, weighted, fmt=fmt, bold=True).alignment = RIGHT
        p.put(r, 6, basis, font=QUIET)
        p.fit(r, ((6, basis),))
        r += 1
        return r - 1

    row("sw", "Cover switches", ("all at 3", "all at 2", "all at 1"), None,
        "The switchboard on the Cover: 1 = bull, 2 = base, 3 = bear, for every switched driver at once")
    rp = r
    row("p", "Probability", [w[k] for k, _, _ in CASES], "pct",
        ("The run's judgment: " + reason) if given and reason else
        "The run's judgment (no reason was recorded)" if given else
        "Starting point, not a judgment: this model gives no probabilities (scenarios.probabilities in the model "
        "file). Type your own in the three input cells.", weighted=f"=SUM(B{r}:D{r})")
    wts = f"$B${rp}:$D${rp}"

    def weighted(rr):
        return (f"=IF(AND(COUNT(B{rr}:D{rr})=3,SUM({wts})>0),SUMPRODUCT({wts},B{rr}:D{rr})/SUM({wts}),{NA})")

    if sc:
        asof = f"As of build ({sc.get('asof', '')}): the checker's three runs"
        vals = [sc["all"]["bear"]["value"], sc["base"]["value"], sc["all"]["bull"]["value"]]
        tgts = [sc["all"]["bear"]["target"], sc["base"]["target"], sc["all"]["bull"]["target"]]
    else:
        wait = risk.NOT_YET if b.switches else "no switched driver"
        asof = ("Base: live. Bear and bull are written by the full check (step 5), which recalculates the model "
                "once per case." if b.switches else
                "Base: live. This model has no switched driver, so there is no bear or bull case to weight.")
        vals, tgts = [wait, f"={value}", wait], [wait, f"={target}", wait]
    rv = r
    row("v", "Value per share", vals, "num2", asof, weighted=weighted(r), bold=True)
    rt = r
    row("t", "12-month value per share", tgts, "num2", asof, weighted=weighted(r))

    def against(rr, ref):
        return [f"=IF(AND(ISNUMBER({x}{rr}),ISNUMBER({ref})),IF({ref}>0,{x}{rr}/{ref}-1,{NA}),{NA})" for x in "BCDE"]

    a = against(rv, price)
    row("vp", "Value against the price", a[:3], "pct", "Live: the current price is read from the DCF sheet",
        weighted=a[3])
    a = against(rt, price)
    row("tp", "12-month value against the price", a[:3], "pct", "", weighted=a[3])
    a = against(rv, f"$C${rv}")
    row("vb", "Value against the base case", a[:3], "pct", "", weighted=a[3])
    r += 1
    P, three = price, f"COUNT(B{rv}:D{rv})=3"
    B_, C_, D_ = f"$B${rv}", f"$C${rv}", f"$D${rv}"
    pB, pC, pD = f"$B${rp}", f"$C${rp}", f"$D${rp}"
    r = p.section(r, "What the weights say")

    def say(key, label, formula, fmt, text, bold=False):
        """One figure of the section, with what it means beside it (a text, or a formula that returns one)."""
        nonlocal r
        pos[key] = r
        p.put(r, 1, label, bold=bold)
        (p.word(r, 2, formula, bold=bold) if fmt is None else p.put(r, 2, formula, fmt=fmt, bold=bold)
         ).alignment = Alignment(horizontal="left" if fmt is None else "right", vertical="top")
        if text.startswith("="):
            p.word(r, 3, text).font = Font(italic=True, color="595959")
            p.ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=6)
        elif text:
            p.wide(r, 3, 6, text, font=QUIET)
        if text:
            p.ws.cell(r, 3).alignment = INDENT
        if not text or text.startswith("="):
            p.ws.row_dimensions[r].height = 15
        r += 1

    say("ev", "Probability-weighted value per share", f"=E{rv}", "num2",
        "Bear, base and bull, each times its probability", bold=True)
    say("evp", "Probability-weighted value against the price", f"=E{pos['vp']}", "pct", "")
    say("up", "Gain where a case is above the price, weighted",
        f"=IF(AND({three},SUM({wts})>0),SUMPRODUCT({wts},(B{rv}:D{rv}>{P})*(B{rv}:D{rv}-{P}))/SUM({wts}),{NA})",
        "num2", "Dollars a share: each case above the price, times its probability")
    say("down", "Loss where a case is below the price, weighted",
        f"=IF(AND({three},SUM({wts})>0),SUMPRODUCT({wts},(B{rv}:D{rv}<{P})*({P}-B{rv}:D{rv}))/SUM({wts}),{NA})",
        "num2", "Dollars a share: each case below the price, times its probability")
    say("ratio", "Weighted gain for each dollar of weighted loss",
        f"=IF(AND(ISNUMBER(B{pos['up']}),ISNUMBER(B{pos['down']})),IF(B{pos['down']}>0,B{pos['up']}/B{pos['down']},"
        f"{NA}),{NA})", "num2", "Above 1: at today's price the cases gain more where they are above it than they "
        "lose where they are below it. n/a when no case is below the price")
    say("above", "Probability that the value is above the price",
        f"=IF(AND({three},SUM({wts})>0),SUMPRODUCT({wts},(B{rv}:D{rv}>{P})*1)/SUM({wts}),{NA})", "pct",
        "The probabilities of the cases whose value is above the price, added up")
    # the two break-even probabilities are numbers only where one exists; the text beside each says why not
    U = f"(({pC}*{C_}+{pD}*{D_})/({pC}+{pD}))"
    say("be_bear", "Bear probability at which the weighted value equals the price",
        f"=IF(NOT({three}),{NA},IF({pC}+{pD}<=0,{NA},IF(OR({U}<={P},{B_}>={P}),{NA},({U}-{P})/({U}-{B_}))))", "pct",
        f"=IF(NOT({three}),\"\",IF({pC}+{pD}<=0,\"\",IF({U}<={P},\"None: the weighted value is below the price even "
        f"with no bear case\",IF({B_}>={P},\"Any: even the bear case covers the price\",\"Base and bull keep their "
        f"proportion to each other. Is the bear case more or less likely than this?\"))))")
    Dn = f"(({pB}*{B_}+{pC}*{C_})/({pB}+{pC}))"
    say("be_bull", "Bull probability at which the weighted value equals the price",
        f"=IF(NOT({three}),{NA},IF({pB}+{pC}<=0,{NA},IF(OR({Dn}>={P},{D_}<={P}),{NA},({P}-{Dn})/({D_}-{Dn}))))", "pct",
        f"=IF(NOT({three}),\"\",IF({pB}+{pC}<=0,\"\",IF({Dn}>={P},\"None needed: the weighted value covers the "
        f"price without a bull case\",IF({D_}<={P},\"None: even the bull case is below the price\",\"Bear and base "
        f"keep their proportion to each other. Is the bull case more or less likely than this?\"))))")
    say("read", "Reading",
        f"=IF(ISNUMBER(E{rv}),IF(E{rv}>={P},\"The probability-weighted value covers the price\",\"The "
        f"probability-weighted value is below the price\")&\" (\"&TEXT(E{rv},\"#,##0.00\")&\" against \"&"
        f"TEXT({P},\"#,##0.00\")&\")\",\"Written once the bear and bull cases exist\")", None, "", bold=True)
    pos["sum_note"] = r
    p.word(r, 1, f"=IF(ABS(SUM({wts})-1)>0.0005,\"The probabilities add to \"&TEXT(SUM({wts}),\"0.0%\")&\", not "
                 f"100%: the weighted figures divide by that total.\",\"\")", bold=True)
    r += 2
    cases = (sc or {}).get("cases") or {}
    if sc and all(isinstance(cases.get(k), dict) and cases.get(k) for k in START):
        final, nf = b.fcst[-1], b.nf
        rev_last = risk._role_row(b, "IS", "revenue")
        r = p.section(r, f"What each case looks like (as of build, {sc.get('asof', '')})")
        r = p.header(r, ("", "Bear", "Base", "Bull"), height=18)
        shown = {}
        for key, label, fmt in (("revenue", f"Revenue, {final}", "num"),
                                ("operating_income", f"Operating income, {final}", "num"),
                                ("net_income", f"Net income, {final}", "num"),
                                ("fcfe", f"FCFE, {b.fcst[0]} to {final} added up", "num")):
            if not all(_n(cases[k].get(key)) for k in START):
                continue
            shown[key] = r
            p.put(r, 1, label)
            for j, (k, _, _) in enumerate(CASES):
                p.put(r, 2 + j, cases[k][key], fmt=fmt).alignment = RIGHT
            r += 1
            if key == "revenue" and rev_last:
                ref = f"{p.title('IS')}${L(b.last_h)}${rev_last}"
                p.put(r, 1, f"Revenue growth a year, {b.hist[-1]} to {final}")
                for j in range(3):
                    x = "BCD"[j]
                    p.put(r, 2 + j, f"=IF(AND(ISNUMBER({x}{r - 1}),ISNUMBER({ref})),IF(AND({x}{r - 1}>0,{ref}>0),"
                                    f"({x}{r - 1}/{ref})^(1/{nf})-1,{NA}),{NA})", fmt="pct").alignment = RIGHT
                r += 1
            if key == "operating_income" and "revenue" in shown:
                p.put(r, 1, f"Operating margin, {final}")
                for j in range(3):
                    x = "BCD"[j]
                    p.put(r, 2 + j, f"=IF({x}{shown['revenue']}>0,{x}{r - 1}/{x}{shown['revenue']},{NA})",
                          fmt="pct").alignment = RIGHT
                r += 1
        pos["cases"] = shown
        r += 1
    sw = (sc or {}).get("switches") or []
    if sw:
        r = p.section(r, f"Each switched driver on its own, the others at base (as of build, {sc.get('asof', '')})")
        r = p.header(r, ("Driver", "Bear", "Base", "Bull", "Bull less bear", "Bull less bear, as a share of the "
                         "base value"), height=18)
        p.ws.cell(r - 1, 6).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        pos["drivers"] = {}
        for s in sw:
            pos["drivers"][s["label"]] = r
            p.put(r, 1, s["label"])
            p.put(r, 2, s["bear"], fmt="num2").alignment = RIGHT
            p.put(r, 3, f"=$C${rv}", fmt="num2").alignment = RIGHT
            p.put(r, 4, s["bull"], fmt="num2").alignment = RIGHT
            p.put(r, 5, f"=D{r}-B{r}", fmt="num2").alignment = RIGHT
            p.put(r, 6, f"=IF(C{r}>0,E{r}/C{r},{NA})", fmt="pct").alignment = \
                Alignment(horizontal="left", vertical="top", indent=1)
            r += 1
        r += 1
    if sc:
        pos["stale"] = r
        p.put(r, 1, f"=IF({b.stale_test(value, f'$C${rv}')},\"The model has changed since the as-of-build figures "
                    f"were written ({sc.get('asof', '')}): run the checker again to refresh them.\",\"Current: the "
                    f"base value and the case inputs match the build of {sc.get('asof', '')}.\")",
              font=Font(bold=True))
        r += 2
    r = p.section(r, "More on reading this sheet")
    for text in (
            "The three cases are the Cover's switchboard: bear puts every switched driver at the low end the run "
            "gave it, bull at the high end, each with its reason on the driver's own assumption row. All drivers "
            "missing together is rarer than any one of them missing, which is why the two ends carry less weight "
            "than the base.",
            "The probabilities are a judgment, not a measurement. They are the three input cells in the "
            "Probability row; type your own and every weighted figure on this sheet follows. The case values do "
            "not move until the checker runs again.",
            "The weighted value is a second opinion on the price, not the rating: the Cover still rates on the "
            "base case's 12-month return against the cost of equity.",
            "The Stress Tests sheet shows the same bear case with what it does to debt, interest cover and cash."):
        r = p.note(r, text, 6)
    for rr in range(5, pos["vb"] + 1):
        p.ws.cell(rr, 6).alignment = INDENT
    _tops(p)
    p.ws.freeze_panes = "B5"
    p.one_page = True                # printed: the driver table is not cut in two by the page
    b.scen = pos
    return p


# ---------------------------------------------------------------- Price Implied
def implied_sheet(b):
    m, D, K = b.m, b.rows["DCF"], b.rows["Ke"]
    p = Page(b, "Implied", "PRICE IMPLIED: what today's price assumes",
             "Report only. Live formulas: the model's own cash flows, with one assumption at a time solved so that "
             "the value equals the price (the working is in the columns to the right). Nothing on this sheet feeds "
             "the valuation.", 6, (64, 15, 15, 15, 19, 78))
    p.lead("the price is taken as right and one assumption at a time is solved for: what would you have to "
           "believe for today's price to be fair?")
    r0 = p.r0                                               # v2.3: written below the Scenarios, on their sheet
    TXT = 97.0                                              # the reading column: E and F together

    def fit_text(r, text):
        p.ws.cell(r, 5).alignment = risk.WRAP
        p.ws.row_dimensions[r].height = max(15.0, 12.6 * p.lines_of(text, TXT) + 3)
    W = 7                                                   # first column of the working tables
    for c, wd in zip(range(W, W + 5), (10, 13, 13, 13, 17)):
        p.ws.column_dimensions[L(c)].width = wd
    kv = L(risk._bw(b).KE_VALUE)
    ke, g = f"DCF!$B${D['Cost of equity']}", f"DCF!$B${D['Terminal growth rate']}"
    shares = f"DCF!$B${D['Shares, current (millions)']}"
    rf = f"Ke!${kv}${K['rf']}"
    pos = {}
    r = p.section(r0 + 4, "The price against the model")

    def fig(key, label, formula, fmt, text="", bold=False):
        nonlocal r
        pos[key] = r
        p.put(r, 1, label, bold=bold)
        p.put(r, 2, formula, fmt=fmt, bold=bold).alignment = RIGHT
        if text:
            p.put(r, 5, text, font=QUIET)
            fit_text(r, text)
        r += 1
        return r - 1

    fig("price", "Current price", f"=DCF!$B${D['Current price']}", "num2")
    fig("value", "Model value per share", f"=DCF!$B${D['Value per share']}", "num2", bold=True)
    fig("premium", "Price above (below) the model's value", f"=IF(B{pos['value']}>0,B{pos['price']}/B{pos['value']}-1,"
        f"{NA})", "pct")
    fig("target", "Model 12-month value per share", f"=DCF!$B${D['12-month target']}", "num2")
    P, V = f"$B${pos['price']}", f"$B${pos['value']}"
    pos["tie"] = r
    p.put(r, 1, "Check: the formula used for the solves, at the model's own inputs")
    p.put(r, 2, f"=IFERROR({value_formula(b, ke, g)},{NA})", fmt="num2").alignment = RIGHT
    p.word(r, 5, f"=IF(ISNUMBER(B{r}),IF(ABS(B{r}-{V})<=0.005,\"Ties to the model's value\",\"Does not tie to the "
                 f"model's value: the figures below cannot be relied on\"),\"n/a\")")
    r += 2
    # ---- the working: two bisection tables beside the sheet
    def solve(top, title, low, high, trial_value):
        """A bisection in cells. Returns the cell that holds the answer."""
        p.put(top, W, title, bold=True)
        for j, t in enumerate(("Step", "Low", "High", "Middle", "Value at middle")):
            p.put(top + 1, W + j, t, bold=True).alignment = Alignment(horizontal="center")
        p.headers.append((top + 1, W, W + 4))
        lo, hi, mid, val = (L(W + j) for j in (1, 2, 3, 4))
        a, z = top + 2, top + 3                              # the two ends of the range
        p.put(a, W, "low end")
        p.put(a, W + 1, low, fmt="0.0000%")
        p.put(a, W + 4, f"=IFERROR({trial_value(f'{lo}{a}')},{NA})", fmt="num2")
        p.put(z, W, "high end")
        p.put(z, W + 2, high, fmt="0.0000%")
        p.put(z, W + 4, f"=IFERROR({trial_value(f'{hi}{z}')},{NA})", fmt="num2")
        first = z + 1
        for i in range(STEPS):
            rr = first + i
            p.put(rr, W, i + 1, font=risk._bw(b).BLACK)
            if i == 0:
                p.put(rr, W + 1, f"={lo}{a}", fmt="0.0000%")
                p.put(rr, W + 2, f"={hi}{z}", fmt="0.0000%")
            else:
                same = f"({val}{rr - 1}>{P})=({val}${a}>{P})"       # the middle is on the low end's side
                p.put(rr, W + 1, f"=IF({same},{mid}{rr - 1},{lo}{rr - 1})", fmt="0.0000%")
                p.put(rr, W + 2, f"=IF({same},{hi}{rr - 1},{mid}{rr - 1})", fmt="0.0000%")
            p.put(rr, W + 3, f"=({lo}{rr}+{hi}{rr})/2", fmt="0.0000%")
            p.put(rr, W + 4, f"=IFERROR({trial_value(f'{mid}{rr}')},{NA})", fmt="num2")
        end = first + STEPS
        p.put(end, W, "answer", bold=True)
        p.put(end, W + 3, f"=IF(AND(ISNUMBER({val}{a}),ISNUMBER({val}{z}),ISNUMBER({P})),IF(({val}{a}-{P})*"
                          f"({val}{z}-{P})>0,{NA},{mid}{end - 1}),{NA})", fmt="0.0000%", bold=True)
        return f"${mid}${end}", end

    g_cell, g_end = solve(r0 + 4, "Terminal growth that gives the price (cost of equity held)", G_LOW,
                          f"={ke}-{G_GAP}", lambda x: value_formula(b, ke, x))
    k_cell, k_end = solve(g_end + 3, "Cost of equity that gives the price (terminal growth held)",
                          f"={g}+{KE_GAP}", KE_HIGH, lambda x: value_formula(b, x, g))
    p.put(k_end + 2, W, "Each step halves the range that holds the answer; the value at the middle decides which "
                        "half to keep.", font=QUIET)
    # ---- what the price implies
    r = p.section(r, "What the price implies (reverse DCF)")
    r = p.header(r, ("One assumption solved, the rest as the model has them", "The price implies", "The model uses",
                     "Gap (points)", "Reading"), height=30)
    # the range of the model's own cost of equity estimates (those that carry weight)
    est = [K[k] for k in ("ke_forward", "ke_comparable", "ke_historical") if k in K]
    wc = L(risk._bw(b).KE_VALUE + 1)
    low = "MIN(" + ",".join(f"IF(N(Ke!${wc}${i})>0,Ke!${kv}${i},9)" for i in est) + ")"
    high = "MAX(" + ",".join(f"IF(N(Ke!${wc}${i})>0,Ke!${kv}${i},-9)" for i in est) + ")"

    def solved(key, label, cell, uses, reading, fmt="pct2"):
        nonlocal r
        pos[key] = r
        p.put(r, 1, label)
        p.put(r, 2, f"={cell}", fmt=fmt, bold=True).alignment = RIGHT
        if uses is not None:
            p.put(r, 3, f"={uses}", fmt=fmt).alignment = RIGHT
            p.put(r, 4, f"=IF(ISNUMBER(B{r}),(B{r}-C{r})*100,{NA})", fmt='0.00;(0.00);"-"').alignment = RIGHT
        p.word(r, 5, reading)
        p.ws.cell(r, 1).alignment = Alignment(wrap_text=True, vertical="top")
        p.ws.row_dimensions[r].height = 28
        r += 1

    rg = r
    solved("g", "Terminal growth, with the cost of equity held", g_cell, g,
           f"=IF(NOT(ISNUMBER(B{rg})),\"No terminal growth below the cost of equity gives this price\","
           f"IF(B{rg}<=C{rg},\"The price asks for no more growth than the model assumes\","
           f"IF(B{rg}<={rf},\"More growth than the model assumes, still below the risk-free rate (\"&"
           f"TEXT({rf},\"0.00%\")&\")\",\"Growth above the risk-free rate (\"&TEXT({rf},\"0.00%\")&\") for ever: "
           f"more than an economy can give a company\")))")
    rk = r
    solved("ke", "Cost of equity, with terminal growth held (the return a buyer at this price earns if the "
           "forecast comes true)", k_cell, ke,
           f"=IF(NOT(ISNUMBER(B{rk})),\"No cost of equity between terminal growth and {KE_HIGH:.0%} gives this "
           f"price\",IF(B{rk}<{low},\"Below the lowest of the model's weighted estimates (\"&TEXT({low},\"0.00%\")&"
           f"\"): the price accepts a lower return than any of them\",IF(B{rk}>{high},\"Above the highest of the "
           f"model's weighted estimates (\"&TEXT({high},\"0.00%\")&\"): the price offers more than any of them "
           f"asks\",\"Inside the range of the model's weighted estimates (\"&TEXT({low},\"0.00%\")&\" to \"&"
           f"TEXT({high},\"0.00%\")&\")\")))")
    noa = f"DCF!$B${D['noa_total']}" if "noa_total" in D else "0"
    ru = r
    solved("uplift", "Every year's FCFE and the terminal year's, scaled by one factor",
           f"IF(AND(ISNUMBER({P}),{V}*{shares}-{noa}>0),({P}*{shares}-{noa})/({V}*{shares}-{noa})-1,{NA})", None,
           f"=IF(NOT(ISNUMBER(B{ru})),\"n/a\",IF(B{ru}>0,\"The price needs every forecast cash flow to be \"&"
           f"TEXT(B{ru},\"0.0%\")&\" higher than the model's\",\"The price is met with every forecast cash flow \"&"
           f"TEXT(-B{ru},\"0.0%\")&\" lower than the model's\"))", fmt="pct")
    r += 1
    # ---- multiples
    ni = b.rows["IS"].get(m["income_statement"].get("net_income_line"))
    IS, BS, CF, EQ = p.title("IS"), p.title("BS"), p.title("CF"), p.title("Eq")
    lh, f0 = L(b.last_h), L(b.fcols[0])
    r = p.section(r, "Multiples at the price and at the model's value")
    r = p.header(r, ("Per share figures use the current share count", "At the price", "At the model's value", None,
                     "What it is"), height=30)

    def multiple(key, label, per_share, text, invert=False, fmt="x"):
        """per_share: an expression for the per-share figure. invert: a yield (figure / price) instead of a
        multiple (price / figure)."""
        nonlocal r
        pos[key] = r
        p.put(r, 1, label)
        for c, ref in ((2, P), (3, V)):
            f = (f"=IFERROR(IF(AND(ISNUMBER({ref}),{ref}>0),({per_share})/{ref},{NA}),{NA})" if invert else
                 f"=IFERROR(IF(({per_share})>0,{ref}/({per_share}),{NA}),{NA})")
            p.put(r, c, f, fmt=fmt).alignment = RIGHT
        p.put(r, 5, text, font=QUIET)
        fit_text(r, text)
        r += 1

    if ni:
        multiple("pe_last", f"Price / earnings, {b.hist[-1]} (reported)", f"{IS}{lh}{ni}/{shares}",
                 "Price over the last reported year's net income a share")
        multiple("pe_f0", f"Price / earnings, {b.fcst[0]} (forecast)", f"{IS}{f0}{ni}/{shares}",
                 "Price over the first forecast year's net income a share")
        if b.nf > 1:
            multiple("pe_f1", f"Price / earnings, {b.fcst[1]} (forecast)", f"{IS}{L(b.fcols[1])}{ni}/{shares}",
                     "Price over the second forecast year's net income a share")
    own, _nci = equity_rows(b)
    if own:
        multiple("pb", f"Price / book value, {b.hist[-1]}",
                 "(" + signed_sum(lambda i: f"{BS}{lh}{i}", own)[1] + f")/{shares}",
                 "Price over shareholders' equity a share; n/a when equity is negative")
    multiple("fcfe_yield", f"FCFE yield, {b.fcst[0]} (forecast)", f"{CF}{f0}{b.rows['CF']['FCFE']}/{shares}",
             "The first forecast year's free cash flow to equity a share, over the price", invert=True, fmt="pct")
    multiple("div_yield", f"Dividend yield, {b.fcst[0]} (forecast)",
             f"{EQ}{f0}{b.rows['Eq']['Dividend per share']}", "The first forecast year's dividend a share, over the "
             "price", invert=True, fmt="pct")
    r += 1
    # ---- the terminal value
    final, lf = b.fcst[-1], L(b.fcols[-1])
    tv = f"DCF!$B${D['cv_pvtv'] - 1}"
    r = p.section(r, "What the terminal value assumes")
    fig("tv", f"Terminal value at the end of {final} ({m['company'].get('units', '')})", f"={tv}", "num")
    if ni:
        fig("exit_pe", f"Terminal value / net income of {final} (the exit multiple)",
            f"=IFERROR(IF({IS}{lf}{ni}>0,{tv}/{IS}{lf}{ni},{NA}),{NA})", "x",
            "What the model says the equity is worth at the horizon, as a multiple of that year's earnings")
        if "pe_last" in pos:
            fig("exit_vs", "The exit multiple against today's multiple at the price",
                f"=IF(AND(ISNUMBER(B{pos['exit_pe']}),ISNUMBER(B{pos['pe_last']})),B{pos['exit_pe']}/"
                f"B{pos['pe_last']}-1,{NA})", "pct")
            p.word(r - 1, 5, f"=IF(ISNUMBER(B{r - 1}),IF(B{r - 1}>0,\"The terminal value pays a higher multiple "
                             f"than the market pays today: the model assumes the multiple widens\",\"The terminal "
                             f"value pays a lower multiple than the market pays today\"),\"n/a\")")
    fig("tv_fcfe", "Terminal value / terminal-year FCFE (1 / (cost of equity less growth))",
        f"=IFERROR(IF({b.terminal['fcfe']}>0,{tv}/{b.terminal['fcfe']},{NA}),{NA})", "x")
    fig("tv_share", "Terminal value share of today's value", f"=DCF!$B${D['TV share']}", "pct",
        "The share of the value that rests on the years after the forecast")
    r += 1
    r = p.section(r, "More on reading this sheet")
    for text in (
            "A reverse DCF turns the model round: the price is taken as right, and one assumption is solved for. "
            "Each figure answers the question: what would I have to believe for today's price to be fair?",
            "The cost of equity the price implies is the return a buyer earns at today's price if the forecast "
            "comes true. When it is below what the model asks, the price is above the model's value; the gap is "
            "the same disagreement, measured in return instead of dollars.",
            "Multiples are a cross-check on the result, never an input: no peer multiple enters this model."):
        r = p.note(r, text, 6)
    heads = {hr for hr, c1, _ in p.headers if c1 == 1}
    for rr in range(r0 + 4, r):
        if p.ws.cell(rr, 5).value is not None and rr not in p.notes:
            p.ws.merge_cells(start_row=rr, start_column=5, end_row=rr, end_column=6)    # the reading spans E:F
            if rr not in heads:
                p.ws.cell(rr, 5).alignment = INDENT
    p.headers = [(hr, c1, 6 if c2 == 5 else c2) for hr, c1, c2 in p.headers]
    _tops(p, first=r0 + 3)
    if not r0:
        p.ws.freeze_panes = "B4"
    p.print_cols = 6
    b.implied = pos
    return p


# ---------------------------------------------------------------- Returns
def returns_sheet(b):
    m = b.m
    y = Years(b, "Returns", "RETURNS: what the company earns on its capital and where the earnings go",
              f"{m['company'].get('units', '')}. Report only. Every figure is a formula over the model's own "
              "lines, history and forecast; nothing on this sheet feeds the valuation.")
    p, R, at = y.p, y.R, y.at
    p.lead("returns use the average of each year's opening and closing balance; a ratio reads n/a where its base is "
           "zero or negative, or where equity is negative or very thin.")
    ni = b.rows["IS"].get(m["income_statement"].get("net_income_line"))
    role = lambda key, name: risk._role_row(b, key, name)                      # noqa: E731
    own, nci = equity_rows(b)
    debt = [b.rows["BS"][ln["name"]] for ln in m["balance_sheet"]["lines"]
            if ln.get("debt") and ln["name"] in b.rows["BS"]]
    cash = role("BS", "cash")
    ta = b.rows["BS"].get(m["balance_sheet"].get("total_assets_line"))
    cr = cash_rows(b)
    hist = lambda k, absolute=True: ("RCF", [cr[k][0]], absolute) if cr.get(k) else None      # noqa: E731
    src = {      # name: (label, history spec, forecast spec, format)
        "rev": ("Revenue",) + _both("IS", [role("IS", "revenue")]) + ("num",),
        "oi": ("Operating income",) + _both("IS", [role("IS", "operating_income")]) + ("num",),
        "pretax": ("Pretax income",) + _both("IS", [role("IS", "pretax_income")]) + ("num",),
        "tax": ("Income tax (shown as a positive charge)",) + _both("IS", [role("IS", "tax")], True) + ("num",),
        "ni": ("Net income",) + _both("IS", [ni]) + ("num",),
        "equity": ("Shareholders' equity (every equity line of the balance sheet"
                   + (", less the lines it shows as deductions" if any(r < 0 for r in own) else "")
                   + (", noncontrolling interests aside)" if nci else ")"),) + _both("BS", own) + ("num",),
        "nci": ("Noncontrolling interests",) + _both("BS", nci) + ("num",),
        "debt": ("Total debt (every borrowing line of the balance sheet)",) + _both("BS", debt) + ("num",),
        "cash": ("Cash",) + _both("BS", [cash]) + ("num",),
        "assets": ("Total assets",) + _both("BS", [ta]) + ("num",),
        "capex": (role_label(b, "Sch", "capex", "Capital spending"),) + _both("Sch", [role("Sch", "capex")], True)
        + ("num",),
        "dep": (role_label(b, "Sch", "depreciation", "Depreciation"),)
        + _both("Sch", [role("Sch", "depreciation")], True) + ("num",),
        "pdep": property_dep(b),
        "div": ("Dividends paid" + (f" (history: {cr['div'][1]})" if cr.get("div") else ""), hist("div"),
                ("Eq", [b.rows["Eq"]["Dividends"]], True), "num"),
        "buy": ("Share repurchases" + (f" (history: {cr['buy'][1]})" if cr.get("buy") else ""), hist("buy"),
                ("Eq", [b.rows["Eq"]["Repurchase value"]], True), "num"),
        "fcfe": ("Free cash flow to equity" + (f" (history: {cr['fcfe'][1]})" if cr.get("fcfe") else ""),
                 hist("fcfe", False), ("CF", [b.rows["CF"]["FCFE"]], False), "num"),
        "shares": ("Shares at the year end (millions)",) + _both("Eq", [b.rows["Eq"]["Share count"]]) + ("num2",),
        "eps": ("Diluted earnings per share",) + _both("IS", [role("IS", "eps_diluted")]) + ("num2",),
        "dps": ("Dividend per share",) + _both("Eq", [b.rows["Eq"]["Dividend per share"]]) + ("num2",),
    }
    src = {k: v for k, v in src.items() if v and ((v[1] and v[1][1]) or (v[2] and v[2][1]))}
    have = lambda *names: all(n in src for n in names)                           # noqa: E731
    prev = lambda c: L(c - 1)                                                    # noqa: E731
    kv = L(risk._bw(b).KE_VALUE)
    ke = f"Ke!${kv}${b.rows['Ke']['Ke']}"

    y.section("Margins")
    if have("oi", "rev"):
        y.line("op_margin", "Operating margin", lambda x, c: _ratio(at("oi", x), at("rev", x)), "pct")
    if have("pretax", "rev"):
        y.line("pretax_margin", "Pretax margin", lambda x, c: _ratio(at("pretax", x), at("rev", x)), "pct")
    if have("ni", "rev"):
        y.line("net_margin", "Net margin", lambda x, c: _ratio(at("ni", x), at("rev", x)), "pct")
    if have("tax", "pretax"):
        y.line("tax_rate", "Effective tax rate (income tax / pretax income)",
               lambda x, c: _ratio(at("tax", x), at("pretax", x)), "pct")
    y.gap()
    y.section("Returns on capital (on the average of the year's opening and closing balance)")
    def on_equity(num, x, c):
        """num / average equity, n/a when equity is negative at either end of the year or under a tenth of the
        assets (McDonald's: equity that turns barely positive gave a return on equity of 2,900%)."""
        e1, e0, ae = at("equity", x), at("equity", prev(c)), at("avg_equity", x)
        ok = f"ISNUMBER({e1}),{e1}>0,OR(NOT(ISNUMBER({e0})),{e0}>0)"
        if have("assets"):
            aa = at("avg_assets", x)
            ok += f",OR(NOT(ISNUMBER({aa})),{aa}<={LEV_MAX}*{ae})"
        return f"=IF(AND(ISNUMBER({num}),ISNUMBER({ae})),IF(AND({ok}),{num}/{ae},{NA}),{NA})"

    if have("ni", "equity"):
        y.line("roe", "Return on equity (net income / shareholders' equity)",
               lambda x, c: on_equity(at("ni", x), x, c), "pct", bold=True)
    if have("ni", "assets"):
        y.line("roa", "Return on assets (net income / total assets)",
               lambda x, c: _ratio(at("ni", x), at("avg_assets", x)), "pct")
    roic = have("oi", "tax", "pretax", "equity", "debt")
    if roic:
        y.line("roic", "Return on invested capital (operating income after tax / equity plus debt less cash)",
               lambda x, c: (f"=IF(AND(ISNUMBER({at('oi', x)}),ISNUMBER({at('tax_rate', x)}),"
                             f"ISNUMBER({at('avg_cap', x)})),IF({at('avg_cap', x)}>0,{at('oi', x)}*"
                             f"(1-MIN(MAX({at('tax_rate', x)},0),1))/{at('avg_cap', x)},{NA}),{NA})"), "pct")
    if have("ni", "equity"):
        y.line("ke", "Cost of equity (the model's, today; shown for every year as the yardstick)",
               lambda x, c: f"={ke}", "pct")
        y.line("roe_spread", "Return on equity less the cost of equity (points of return)",
               lambda x, c: _less(at("roe", x), at("ke", x)), "pct")
    dupont = have("ni", "rev", "assets", "equity")
    if dupont:
        y.gap()
        y.section("What drives the return on equity (net margin x asset turnover x leverage)")
        y.line("dp_margin", "Net margin", lambda x, c: f"={at('net_margin', x)}", "pct")
        y.line("dp_turn", "Asset turnover (revenue / total assets)",
               lambda x, c: _ratio(at("rev", x), at("avg_assets", x)), "num2")
        y.line("dp_lev", "Leverage (total assets / shareholders' equity)",
               lambda x, c: on_equity(at("avg_assets", x), x, c), "num2")
        y.line("dp_roe", "The three multiplied (equals the return on equity above)",
               lambda x, c: _times(at("dp_margin", x), at("dp_turn", x), at("dp_lev", x)), "pct")
    y.gap()
    y.section("Growth on the year before")
    for name, label in (("rev", "Revenue"), ("oi", "Operating income"), ("ni", "Net income"),
                        ("eps", "Diluted earnings per share")):
        if have(name):
            y.line("g_" + name, label, (lambda n: lambda x, c: _grow(at(n, x), at(n, prev(c))))(name), "pct")
    y.gap()
    y.section("Reinvestment")
    if have("capex", "rev"):
        y.line("capex_rev", "Capital spending / revenue", lambda x, c: _ratio(at("capex", x), at("rev", x)), "pct")
    if have("capex", "pdep"):
        y.line("capex_dep", "Capital spending / property depreciation (above 1: the asset base is growing)",
               lambda x, c: _ratio(at("capex", x), at("pdep", x)), "num2")
    elif have("capex", "dep"):
        y.line("capex_dep", "Capital spending / depreciation (above 1: the asset base is growing)",
               lambda x, c: _ratio(at("capex", x), at("dep", x)), "num2")
    y.gap()
    y.section("Where the earnings go")
    if have("div", "ni"):
        y.line("div_ni", "Dividends / net income", lambda x, c: _ratio(at("div", x), at("ni", x)), "pct")
    if have("buy", "ni"):
        y.line("buy_ni", "Share repurchases / net income", lambda x, c: _ratio(at("buy", x), at("ni", x)), "pct")
    if have("div", "buy", "ni"):
        y.line("payout", "Dividends and repurchases / net income",
               lambda x, c: (f"=IF(AND(ISNUMBER({at('ni', x)}),COUNT({at('div', x)},{at('buy', x)})>0),"
                             f"IF({at('ni', x)}>0,SUM({at('div', x)},{at('buy', x)})/{at('ni', x)},{NA}),{NA})"),
               "pct", bold=True)
        if have("equity"):
            y.line("funded", "Growth the earnings kept can fund (return on equity x the share of earnings not "
                   "paid out)", lambda x, c: (f"=IF(AND(ISNUMBER({at('roe', x)}),ISNUMBER({at('payout', x)})),"
                                              f"{at('roe', x)}*(1-{at('payout', x)}),{NA})"), "pct")
    if have("fcfe", "ni"):
        y.line("fcfe_ni", "Free cash flow to equity / net income",
               lambda x, c: _ratio(at("fcfe", x), at("ni", x)), "pct")
    per_share = [n for n in ("eps", "dps") if have(n)]
    if per_share or have("equity", "shares"):
        y.gap()
        y.section("Per share")
        for n in per_share:
            y.line("ps_" + n, src[n][0], (lambda k: lambda x, c: f"={at(k, x)}")(n), "num2")
        if have("equity", "shares"):
            y.line("bvps", "Book value per share (shareholders' equity / shares at the year end)",
                   lambda x, c: _ratio(at("equity", x), at("shares", x)), "num2")
    y.gap()
    y.section("The figures behind the ratios (read from the model's own sheets)")
    for name, (label, hs, fs, fmt) in src.items():
        y.line(name, label, _source(b, p, hs, fs), fmt)
        if name == "equity":
            y.line("avg_equity", "Shareholders' equity, average of the year",
                   lambda x, c: _average(at("equity", x), at("equity", prev(c))))
        if name == "assets":
            y.line("avg_assets", "Total assets, average of the year",
                   lambda x, c: _average(at("assets", x), at("assets", prev(c))))
        if name == "cash" and roic:
            def capital(x, c):
                parts = at("equity", x) + (f"+IF(ISNUMBER({at('nci', x)}),{at('nci', x)},0)" if have("nci") else "")
                parts += f"+{at('debt', x)}" + (f"-IF(ISNUMBER({at('cash', x)}),{at('cash', x)},0)"
                                               if have("cash") else "")
                return f"=IF(AND(ISNUMBER({at('equity', x)}),ISNUMBER({at('debt', x)})),{parts},{NA})"
            y.line("cap", "Invested capital (equity"
                   + (", noncontrolling interests" if have("nci") else "") + " and debt, less cash)", capital)
            y.line("avg_cap", "Invested capital, average of the year",
                   lambda x, c: _average(at("cap", x), at("cap", prev(c))))
    if roic and "cap" not in [it[1] for it in y.items if it[0] == "line"]:      # a model with no cash line
        y.line("cap", "Invested capital (equity and debt)",
               lambda x, c: f"=IF(AND(ISNUMBER({at('equity', x)}),ISNUMBER({at('debt', x)})),"
                            f"{at('equity', x)}+{at('debt', x)},{NA})")
        y.line("avg_cap", "Invested capital, average of the year",
               lambda x, c: _average(at("cap", x), at("cap", prev(c))))
    r = y.place()
    y.write()
    r += 1
    # ---- growth a year, the record against the forecast
    nh, nf = b.nh, b.nf
    h1 = b.hcols[-4] if nh >= 4 else b.hcols[0]
    hy = b.hcols[-1] - h1
    pos = {}

    def cagr(name, c1, c2, years):
        a, z = f"{L(c1)}{R[name]}", f"{L(c2)}{R[name]}"
        return (f"=IF(AND(ISNUMBER({a}),ISNUMBER({z})),IF(AND({a}>0,{z}>0),({z}/{a})^(1/{years})-1,{NA}),{NA})")

    if hy >= 1:
        r = p.section(r, "Growth a year: the record against the forecast (compound)")
        r = p.header(r, ("", f"{b.hist[h1 - 2]} to {b.hist[-1]}", f"{b.hist[-1]} to {b.fcst[-1]}",
                         "Forecast less record (points)"), height=30)
        for name, label in (("rev", "Revenue"), ("oi", "Operating income"), ("ni", "Net income"),
                            ("eps", "Diluted earnings per share")):
            if name not in R:
                continue
            pos["cagr_" + name] = r
            p.put(r, 1, label)
            p.put(r, 2, cagr(name, h1, b.last_h, hy), fmt="pct").alignment = RIGHT
            p.put(r, 3, cagr(name, b.last_h, b.fcols[-1], nf), fmt="pct").alignment = RIGHT
            p.put(r, 4, f"=IF(AND(ISNUMBER(B{r}),ISNUMBER(C{r})),(C{r}-B{r})*100,{NA})", fmt='0.0;(0.0);"-"').alignment = RIGHT
            r += 1
        r += 1
    # ---- the terminal value's return against the record
    D = b.rows["DCF"]
    if "roe" in R:
        r = p.section(r, "The return the terminal value assumes, against the record")
        lf = L(b.fcols[-1])
        h3 = b.hcols[-min(3, nh):]
        rows = []
        if "Return on new equity" in D:
            rows.append(("t_roe", "Return on new equity in the terminal period (DCF sheet, cited there)",
                         f"=DCF!$B${D['Return on new equity']}"))
        rows += [("t_final", f"Return on equity, {b.fcst[-1]} (the last forecast year)", f"={lf}{R['roe']}"),
                 ("t_hist", f"Return on equity, average of {b.hist[-len(h3)]} to {b.hist[-1]}",
                  f"=IF(COUNT({y.span('roe', h3)})>0,AVERAGE({y.span('roe', h3)}),{NA})"),
                 ("t_ke", "Cost of equity", f"={ke}")]
        for key, label, f in rows:
            pos[key] = r
            p.put(r, 1, label)
            p.put(r, 2, f, fmt="pct").alignment = RIGHT
            r += 1
        if "t_roe" in pos:
            t, k, h = f"B{pos['t_roe']}", f"B{pos['t_ke']}", f"B{pos['t_hist']}"
            pos["t_read1"] = r
            p.put(r, 1, "Against the cost of equity")
            p.word(r, 2, f"=IF(AND(ISNUMBER({t}),ISNUMBER({k})),IF({t}>{k},\"Above the cost of equity: growth in "
                         f"the terminal period adds value\",IF({t}<{k},\"Below the cost of equity: growth in the "
                         f"terminal period takes value away\",\"Equal to the cost of equity: growth in the terminal "
                         f"period adds nothing\")),\"n/a\")")
            r += 1
            pos["t_read2"] = r
            p.put(r, 1, "Against the company's record")
            p.word(r, 2, f"=IF(AND(ISNUMBER({t}),ISNUMBER({h})),IF({t}>{h}+{ROE_GAP},\"More than {ROE_GAP * 100:.0f} "
                         f"points above what the company earned on its equity in those years\",\"Within "
                         f"{ROE_GAP * 100:.0f} points of, or below, what the company earned on its equity in those "
                         f"years\"),\"n/a: no return on equity in the record (negative equity?)\")")
            r += 1
        else:
            r = p.note(r, "This model's terminal year grows the final year's cash flow (terminal_method: cash_flow), "
                          "not a return on new equity, so there is no terminal return to compare.")
        r += 1
    r = p.section(r, "More on reading this sheet")
    for text in (
            "A ratio reads n/a where the model has no figure for the year or where its base is zero or negative. "
            f"Return on equity and leverage also read n/a when equity is negative at either end of the year or is "
            f"less than a tenth of total assets (leverage above {LEV_MAX}x): a company that has bought back about "
            "as much as its book equity has no meaningful return on equity.",
            "Returns use the average of the year's opening and closing balance; the first year shown stands on "
            "its closing balance alone.",
            "Dividends and repurchases in the history years are the lines of the Reported Cash Flow sheet; in the "
            "forecast years they are the model's own (Changes in Equity sheet)."):
        r = p.note(r, text, min(p.width, 8))
    p.ws.freeze_panes = "B4"
    b.returns = pos
    return p


# ---------------------------------------------------------------- Earnings Quality
SCAN_TEXT = {
    "conv": ("Cash from operations / net income, last three reported years",
             "Earnings that do not turn into cash: revenue booked ahead of collection, costs put off, or working "
             "capital that keeps absorbing it"),
    "accr": ("Accruals (net income less cash from operations) / average total assets, last reported year",
             "A large share of the earnings is accrual, not cash; accrual-heavy earnings last less well than cash "
             "earnings"),
    "fcf": ("Free cash flow (cash from operations less capital spending) / net income, last three reported years",
            "Little of the earnings is left once capital spending is paid for"),
    "rec": ("Receivables growth less revenue growth, last reported year",
            "Receivables growing much faster than sales: looser credit terms, or revenue booked early"),
    "inv": ("Inventories growth less revenue growth, last reported year",
            "Inventories growing much faster than sales: demand slowing, or a write-down ahead"),
    "sbc": ("Share-based pay / cash from operations, last reported year",
            "Cash from operations leans on paying staff in shares, a cost the cash flow statement adds back"),
    "dil": ("Diluted share count, change in the last reported year",
            "Owners are being diluted: each share's claim on the earnings shrinks"),
    "capdep": ("Capital spending / depreciation, last three reported years",
               "Spending less than the assets wear out flatters free cash flow now and has to be caught up later"),
    "fc_conv": ("Forecast cash from operations / net income, less the same ratio in the record",
                "The forecast turns more of its earnings into cash than the company has: check working capital and "
                "the non-cash items of the forecast"),
    "fc_fcfe": ("Forecast FCFE / net income, less the same ratio in the record",
                "The forecast leaves owners a larger share of the earnings than the record: check capital "
                "spending, working capital and borrowing in the forecast"),
}


POINTS = ("rec", "inv", "fc_conv", "fc_fcfe")      # tests whose figure is a difference between two percentages


def _cuts_text(name, worse_high, clear, flag):
    if name in POINTS:
        return f"under {clear * 100:.0f} points", f"{clear * 100:.0f} to {flag * 100:.0f}", f"{flag * 100:.0f} or more"
    if worse_high:
        return f"under {clear:.0%}", f"{clear:.0%} to {flag:.0%}", f"{flag:.0%} or more"
    return f"{clear:.0%} or more", f"{flag:.0%} to {clear:.0%}", f"under {flag:.0%}"


def quality_sheet(b):
    m = b.m
    n_tests = len(SCAN)
    r0 = risk.stack_row(b, "EQ")                             # v2.3: written below Returns, on its sheet
    top = r0 + 7                                             # first row of the scan table
    years_row = top + n_tests + 2
    y = Years(b, "EQ", "EARNINGS QUALITY: do the earnings turn into cash, and can the record be trusted",
              f"{m['company'].get('units', '')}. Report only. A scan of ten tests with fixed thresholds, then the "
              "figures behind them, year by year. A flag says where to look in the filings, not what is there.",
              first_row=years_row + 1, years_row=years_row, r0=r0)
    p, R, at = y.p, y.R, y.at
    p.lead("ten screens with fixed thresholds on the reported years (the last two test the forecast against them); "
           "the result counts the tests measured.")
    ni = b.rows["IS"].get(m["income_statement"].get("net_income_line"))
    role = lambda key, name: risk._role_row(b, key, name)                      # noqa: E731
    ta = b.rows["BS"].get(m["balance_sheet"].get("total_assets_line"))
    cr = cash_rows(b)
    rec, rec_names = receivables(b)
    inv, inv_names = inventories(b)
    pay, pay_names = payables(b)
    hist = lambda k, absolute=False: ("RCF", [cr[k][0]], absolute) if cr.get(k) else None     # noqa: E731
    src = {
        "ni": ("Net income",) + _both("IS", [ni]) + ("num",),
        "cfo": ("Cash from operations" + (f" (history: {cr['cfo'][1]}; forecast: Derived Cash Flow)"
                                          if cr.get("cfo") else " (forecast: Derived Cash Flow)"),
                hist("cfo"), ("CF", [b.rows["CF"]["Cash from operating activities"]], False), "num"),
        "capex": (role_label(b, "Sch", "capex", "Capital spending"),) + _both("Sch", [role("Sch", "capex")], True)
        + ("num",),
        "dep": (role_label(b, "Sch", "depreciation", "Depreciation"),)
        + _both("Sch", [role("Sch", "depreciation")], True) + ("num",),
        "pdep": property_dep(b),
        "fcfe": ("Free cash flow to equity" + (f" (history: {cr['fcfe'][1]})" if cr.get("fcfe") else ""),
                 hist("fcfe"), ("CF", [b.rows["CF"]["FCFE"]], False), "num"),
        "rev": ("Revenue",) + _both("IS", [role("IS", "revenue")]) + ("num",),
        "assets": ("Total assets",) + _both("BS", [ta]) + ("num",),
        "rec": ("Receivables (" + ", ".join(rec_names) + ")",) + _both("BS", rec) + ("num",),
        "inv": ("Inventories (" + ", ".join(inv_names) + ")",) + _both("BS", inv) + ("num",),
        "pay": ("Payables (" + ", ".join(pay_names) + ")",) + _both("BS", pay) + ("num",),
        "sbc": ("Share-based pay" + (f" (history: {cr['sbc'][1]}; forecast: Changes in Equity)"
                                     if cr.get("sbc") else " (forecast: Changes in Equity)"),
                hist("sbc", True), ("Eq", [b.rows["Eq"]["Stock compensation"]], True), "num"),
        "dil": ("Diluted shares (millions)",) + _both("IS", [role("IS", "shares_diluted")]) + ("num2",),
    }
    src = {k: v for k, v in src.items() if v and ((v[1] and v[1][1]) or (v[2] and v[2][1]))}
    have = lambda *names: all(n in src for n in names)                           # noqa: E731
    prev = lambda c: L(c - 1)                                                    # noqa: E731

    def gap_of(name):
        def make(x, c):
            a, a0, s, s0 = at(name, x), at(name, prev(c)), at("rev", x), at("rev", prev(c))
            return (f"=IF(AND(ISNUMBER({a}),ISNUMBER({a0}),ISNUMBER({s}),ISNUMBER({s0})),IF(AND({a0}>0,{s0}>0),"
                    f"({a}/{a0}-1)-({s}/{s0}-1),{NA}),{NA})")
        return make

    def days_of(name):
        return lambda x, c: (f"=IF(AND(ISNUMBER({at(name, x)}),ISNUMBER({at('rev', x)})),IF({at('rev', x)}>0,"
                             f"{at(name, x)}/{at('rev', x)}*365,{NA}),{NA})")

    y.section("Cash against earnings")
    if have("cfo", "ni"):
        y.line("cfo_ni", "Cash from operations / net income", lambda x, c: _ratio(at("cfo", x), at("ni", x)), "pct",
               bold=True)
    if have("cfo", "capex"):
        y.line("fcf", "Free cash flow (cash from operations less capital spending)",
               lambda x, c: _less(at("cfo", x), at("capex", x)))
        if have("ni"):
            y.line("fcf_ni", "Free cash flow / net income", lambda x, c: _ratio(at("fcf", x), at("ni", x)), "pct")
    if have("fcfe", "ni"):
        y.line("fcfe_ni", "Free cash flow to equity / net income",
               lambda x, c: _ratio(at("fcfe", x), at("ni", x)), "pct")
    if have("cfo", "ni"):
        y.gap()
        y.section("Accruals")
        y.line("accr", "Accruals (net income less cash from operations)",
               lambda x, c: _less(at("ni", x), at("cfo", x)))
        if have("assets"):
            y.line("accr_ratio", "Accruals / average total assets",
                   lambda x, c: _ratio(at("accr", x), at("avg_assets", x)), "pct")
    groups = [n for n in ("rec", "inv", "pay") if have(n, "rev")]
    if groups:
        y.gap()
        y.section("Working capital, in days of revenue")
        for n, label in (("rec", "Receivables"), ("inv", "Inventories"), ("pay", "Payables")):
            if n in groups:
                y.line(n + "_days", f"{label}, days of revenue", days_of(n), "num1")
        if len(groups) > 1:
            def net_days(x, c):
                cells = [at(n + "_days", x) for n in groups]
                signed = "".join(("-" if n == "pay" else "+") + at(n + "_days", x) for n in groups).lstrip("+")
                return "=IF(AND(" + ",".join(f"ISNUMBER({k})" for k in cells) + f"),{signed},{NA})"
            y.line("nwc_days", "Receivables and inventories less payables, days of revenue", net_days, "num1",
                   bold=True)
        if "rec" in groups:
            y.line("rec_gap", "Receivables growth less revenue growth (points of growth)", gap_of("rec"), "pct")
        if "inv" in groups:
            y.line("inv_gap", "Inventories growth less revenue growth (points of growth)", gap_of("inv"), "pct")
    if have("sbc") or have("dil"):
        y.gap()
        y.section("Share-based pay and dilution")
        if have("sbc", "cfo"):
            y.line("sbc_cfo", "Share-based pay / cash from operations",
                   lambda x, c: _ratio(at("sbc", x), at("cfo", x)), "pct")
        if have("sbc", "rev"):
            y.line("sbc_rev", "Share-based pay / revenue", lambda x, c: _ratio(at("sbc", x), at("rev", x)), "pct")
        if have("dil"):
            y.line("dilution", "Diluted share count, change on the year before",
                   lambda x, c: _grow(at("dil", x), at("dil", prev(c))), "pct")
    if have("capex", "dep"):
        y.gap()
        y.section("Reinvestment")
        y.line("capex_dep", "Capital spending / depreciation", lambda x, c: _ratio(at("capex", x), at("dep", x)),
               "num2")
        if have("pdep"):
            y.line("capex_pdep", "Capital spending / property depreciation (the scan reads this)",
                   lambda x, c: _ratio(at("capex", x), at("pdep", x)), "num2")
    y.gap()
    y.section("The figures behind the ratios (read from the model's own sheets)")
    for name, (label, hs, fs, fmt) in src.items():
        y.line(name, label, _source(b, p, hs, fs), fmt)
        if name == "assets":
            y.line("avg_assets", "Total assets, average of the year",
                   lambda x, c: _average(at("assets", x), at("assets", prev(c))))
    r = y.place()
    y.write()
    # ---- the scan, above the yearly figures
    h3 = b.hcols[-min(3, b.nh):]
    lh, F = L(b.last_h), b.fcols

    def pooled(num_name, den_name, cols):
        """Several years added up, top and bottom, when every year has both figures."""
        if num_name not in R or den_name not in R:
            return None
        a, d, n = y.span(num_name, cols), y.span(den_name, cols), len(cols)
        return f"IF(AND(COUNT({a})={n},COUNT({d})={n}),IF(SUM({d})>0,SUM({a})/SUM({d}),{NA}),{NA})"

    def last(name):
        return f"IF(ISNUMBER({lh}{R[name]}),{lh}{R[name]},{NA})" if name in R else None

    def ahead(num_name, den_name):
        rec_, fut = pooled(num_name, den_name, h3), pooled(num_name, den_name, F)
        if not rec_ or not fut:
            return None
        return f"IF(AND(ISNUMBER({fut}),ISNUMBER({rec_})),{fut}-{rec_},{NA})"

    figure = {"conv": pooled("cfo", "ni", h3), "accr": last("accr_ratio"), "fcf": pooled("fcf", "ni", h3),
              "rec": last("rec_gap"), "inv": last("inv_gap"), "sbc": last("sbc_cfo"), "dil": last("dilution"),
              "capdep": pooled("capex", "pdep" if "pdep" in R else "dep", h3), "fc_conv": ahead("cfo", "ni"),
              "fc_fcfe": ahead("fcfe", "ni")}
    missing = {"rec": "the balance sheet has no receivables line", "inv": "the balance sheet has no inventories line",
               "sbc": "no share-based pay line in the reported cash flow", "dil": "no diluted share count",
               "capdep": "no capital spending or depreciation line"}
    p.section(r0 + 4, "The scan: ten tests, thresholds fixed in the skill")
    p.header(top - 1, ("Test", "Figure", "Clear", "Watch", "Flag", "Result"), height=18)
    wide_to = p.width
    p.put(top - 1, 7, "What a flag would point to", bold=True)
    p.ws.merge_cells(start_row=top - 1, start_column=7, end_row=top - 1, end_column=wide_to)
    p.ws.cell(top - 1, 7).alignment = Alignment(horizontal="left", vertical="center", indent=1)
    p.headers[-1] = (top - 1, 1, wide_to)
    scan = {}
    for i, (name, worse_high, clear, flag) in enumerate(SCAN):
        rr = top + i
        scan[name] = rr
        label, meaning = SCAN_TEXT[name]
        if name == "capdep" and "pdep" in R:
            label = label.replace("depreciation", "property depreciation", 1)
        p.put(rr, 1, label)
        f = figure.get(name)
        if f:
            p.put(rr, 2, "=" + f, fmt="pct").alignment = RIGHT
        else:
            p.put(rr, 2, "n/a").alignment = RIGHT
            meaning = "Not measured: " + missing.get(name, "the model has no figure for it") + "."
        for j, t in enumerate(_cuts_text(name, worse_high, clear, flag)):
            p.put(rr, 3 + j, t).alignment = Alignment(horizontal="center", vertical="top")
        word = (f"=IF(ISNUMBER(B{rr}),IF(B{rr}<{clear},\"Clear\",IF(B{rr}<{flag},\"Watch\",\"Flag\")),\"n/a\")"
                if worse_high else
                f"=IF(ISNUMBER(B{rr}),IF(B{rr}>={clear},\"Clear\",IF(B{rr}>={flag},\"Watch\",\"Flag\")),\"n/a\")")
        p.word(rr, 6, word, bold=True).alignment = Alignment(horizontal="center", vertical="top")
        p.wide(rr, 7, wide_to, meaning, font=QUIET)
        p.ws.cell(rr, 7).alignment = INDENT
        p.ws.row_dimensions[rr].height = max(p.ws.row_dimensions[rr].height or 15,
                                             12.6 * p.lines_of(label, p.w[1]) + 3)
        p.ws.cell(rr, 1).alignment = Alignment(wrap_text=True, vertical="top")
    res = f"$F${top}:$F${top + n_tests - 1}"
    ov = r0 + 5
    p.put(ov, 1, "Overall", bold=True)
    # v2.4 (outside review: Philip Morris read "Clear" with four of its ten tests not measured; Sravan "show the
    # count only"): the result says how many tests it rests on, "Clear, 6 of 10 measured"
    measured = f"COUNTIF({res},\"<>n/a\")"
    p.word(ov, 2, f"=IF(COUNTIF({res},\"n/a\")={n_tests},\"n/a, none measured\",IF(COUNTIF({res},\"Flag\")>=2,"
                 f"\"Flag\",IF(COUNTIF({res},\"Flag\")+COUNTIF({res},\"Watch\")/2>=1,\"Watch\",\"Clear\"))"
                 f"&\", \"&{measured}&\" of {n_tests} measured\")",
           bold=True).alignment = Alignment(horizontal="center")
    p.ws.merge_cells(start_row=ov, start_column=2, end_row=ov, end_column=3)
    p.word(ov, 4, f"=COUNTIF({res},\"Flag\")&\" flag, \"&COUNTIF({res},\"Watch\")&\" watch, \"&COUNTIF({res},"
                 f"\"Clear\")&\" clear, \"&COUNTIF({res},\"n/a\")&\" not measured. Two or more flags: Flag. One "
                 f"flag, or two or more watches: Watch. Otherwise Clear.\"")
    for word in VERDICTS:
        p.ws.conditional_formatting.add(res, CellIsRule(operator="equal", formula=[f'"{word}"'],
                                                       fill=risk._fill(VERDICT_FILL[word])))
        p.ws.conditional_formatting.add(f"$B${ov}", FormulaRule(formula=[f'LEFT($B${ov},{len(word)})="{word}"'],
                                                               fill=risk._fill(VERDICT_FILL[word])))
    p.put(years_row, 1, "Year by year", bold=True)
    r += 1
    r = p.section(r, "More on reading this sheet")
    for text in (
            "The scan reads the reported years, where the company's own accounting is on show. The last two tests "
            "read the forecast against that record: they test the model, not the company.",
            "Thresholds are fixed, so the same figures always read the same way. They are screens: a capital-light "
            "software company and a shipbuilder sit in different places on most of them for honest reasons. Read a "
            "flag against the notes to the accounts before drawing a conclusion.",
            "A ratio reads n/a where the model has no figure for the year or where its base is zero or negative. "
            "Working capital is shown in days of revenue for every line, so that the three can be added."):
        r = p.note(r, text, min(p.width, 8))
    b.eq_scan = {"first": top, "n": n_tests, "overall": (ov, 2), "rows": scan}
    return p


# ---------------------------------------------------------------- entry point
def add(b):
    """Write the four analysis sheets. Called after the charts and the risk sheets; changes no cell on any other
    sheet."""
    if any(k not in b.ws for k in SHEETS):
        return
    if getattr(b, "risk_layout", None) is None:
        b.risk_layout = {}
    scenarios_sheet(b)
    implied_sheet(b)
    returns_sheet(b)
    quality_sheet(b)
