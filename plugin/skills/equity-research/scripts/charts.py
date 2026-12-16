"""Charts inside the workbook (v1.23; Sravan, December 13 2026: "lets include those in v1.23").

build_workbook.py calls add(builder) once every other sheet is written. Nothing here changes a number in the model:
it shades the two sensitivity grids on the DCF sheet, writes a Charts sheet (charts on the left, the small tables
they read on the right) and puts the value range chart on the Cover.

Every chart reads formulas that point at the model's own cells, so it redraws when an assumption changes. Two things
cannot be live, because each needs the whole model recalculated with a switch flipped: the bear-to-bull bars of the
value range chart and the scenario bars of "what moves the value". The checker already makes those runs
(verify_model.scenario_checks); it hands their results to the builder as builder.scenarios, and they are typed into
one table marked "as of build" with a line beside it that says when the model has moved on since.

Rows are always found through the builder's row map (builder.rows[sheet][line name]) and the model's roles, never by
the text of a label. No chart needs a decision from Claude during a run.
"""
import re

from openpyxl.chart import BarChart, LineChart, Reference, Series
from openpyxl.chart.data_source import StrRef
from openpyxl.chart.legend import LegendEntry
from openpyxl.chart.series import DataPoint, SeriesLabel
from openpyxl.chart.text import RichText, Text
from openpyxl.chart.title import Title
from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties, RegularTextRun
from openpyxl.worksheet.pagebreak import Break
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

KEY = "Charts"
UP, DOWN, TOTAL, INK, PRICE = "257DE0", "EC4647", "8A929C", "16191D", "5D6570"
MAIN, LIGHT, SECOND, THIRD = "257DE0", "84B9F3", "F47230", "00B894"
STACK = ("257DE0", "F47230", "00B894", "F2A600", "7E57C2", "26A69A", "B0BEC5")     # revenue lines; the last is Other
HEAT = (("9DC8F7", "More than 5% above the price", ">{p}*1.05"), ("CCE3FD", "Up to 5% above the price", ">={p}"),
        ("EEEFF1", "Up to 10% below the price", ">={p}*0.9"), ("FBDCDC", "10 to 20% below the price", ">={p}*0.8"),
        ("F6B9B9", "More than 20% below the price", "<{p}*0.8"))
W, H = 16.6, 8.4          # one chart, in cm
BAND = 19                 # sheet rows one chart takes on the Charts sheet
ROW_PT = 15               # height of every row on the Charts sheet, in points (see add)
LEFT, RIGHT = 2, 12       # the two chart columns (B and L)
DATA = 23                 # the chart data starts in column W: labels in W, figures from X
PRINT_SCALE = {False: 65, True: 58}    # Charts sheet print scale: two rows of charts a page; three on the last
CHART_CAP = 2             # v2.4: the value-range chart draws a grid bar up to twice the larger of price and value
CUT_NOTE_ROW = 30         # the Cover row under the value-range chart that says when a bar is cut
MAX_LINES = 7             # revenue chart: up to seven lines are drawn as they are; more become six plus Other


def _fill(colour):
    return PatternFill("solid", start_color=colour, end_color=colour)


def _bw(b):
    """The module the Builder lives in (build_workbook, or __main__ when that file is run as a script)."""
    import sys
    return sys.modules[type(b).__module__]


# ---------------------------------------------------------------- sensitivity grids (chart 2)
def shade_grids(b):
    """Shade each cell of the two cost of equity x growth grids by how far it sits from the price, and say what
    the shades mean beside the grid. The rules compare with the price cell, so they follow every change."""
    ws, R = b.ws["DCF"], b.rows["DCF"]
    price = f"$B${R['Current price']}"
    for k in ("cv_grid", "tm_grid"):
        top = R[k]                               # the row of the grid's title; its 7 x 7 values start two rows down
        first, rng = f"C{top + 2}", f"C{top + 2}:I{top + 8}"
        for colour, _, test in HEAT:
            ws.conditional_formatting.add(rng, FormulaRule(
                formula=[f"AND(ISNUMBER({first}),{first}{test.format(p=price)})"], fill=_fill(colour),
                stopIfTrue=True))
        b.put("DCF", top + 1, 12, "Shading: value per share against the current price", bold=True)
        for i, (colour, text, _) in enumerate(HEAT):
            ws.cell(top + 2 + i, 11).fill = _fill(colour)
            b.put("DCF", top + 2 + i, 12, text)
        b.put("DCF", top + 7, 12, "Outlined cell: the base case")
    ws.column_dimensions["K"].width = 4
    ws.column_dimensions["L"].width = 30


# ---------------------------------------------------------------- the chart data
class Data:
    """Writes the tables the charts read, in columns W onward of the Charts sheet, one under another."""

    def __init__(self, b):
        self.b, self.ws, self.r = b, b.ws[KEY], 4
        self.years = [str(y) for y in b.hist + b.fcst]
        self.ycols = list(range(DATA + 1, DATA + 1 + len(self.years)))      # one column per year, history first
        self.hy, self.fy = self.ycols[:b.nh], self.ycols[b.nh:]

    def put(self, r, c, v, fmt=None, bold=False, fill=None, font=None):
        return self.b.put(KEY, r, c, v, fmt=fmt, bold=bold, fill=fill, font=font)

    def head(self, title, cols=()):
        r = self.r
        self.put(r, DATA, title, bold=True)
        for j, t in enumerate(cols):
            self.put(r, DATA + 1 + j, t, bold=True).alignment = Alignment(horizontal="right")
        self.r += 1
        return r

    def years_head(self, title):
        return self.head(title, self.years)

    def gap(self, n=2):
        self.r += n

    def ref(self, r1, c1, r2=None, c2=None):
        return Reference(self.ws, min_col=c1, min_row=r1, max_col=c2 or c1, max_row=r2 or r1)

    def at(self, r, c):
        return f"${L(c)}${r}"

    def model(self, sheet, row, col):
        return f"'{_bw(self.b).TITLES[sheet]}'!${L(col)}${row}"

    def year_row(self, label, sheet, row, hist=True, fcst=True, fmt="num"):
        """One row of links to a model row, in the model's own year columns."""
        r = self.r
        self.put(r, DATA, label)
        for use, mine, theirs in ((hist, self.hy, self.b.hcols), (fcst, self.fy, self.b.fcols)):
            for c, mc in zip(mine, theirs) if use else ():
                self.put(r, c, "=" + self.model(sheet, row, mc), fmt=fmt)
        self.r += 1
        return r


def first_year(values):
    """v2.4 (DE and XOM live: revenue and driver charts opened on blank years when segments start later than the
    history): the index of the first year a typed history holds a figure (0 when it is not a list)."""
    if not isinstance(values, list):
        return 0
    return next((i for i, v in enumerate(values) if isinstance(v, (int, float)) and not isinstance(v, bool)), 0)


# ---------------------------------------------------------------- chart helpers
def _text(size=800, colour="404040", bold=False):
    cp = CharacterProperties(sz=size, b=bold, solidFill=colour)
    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=cp), endParaRPr=cp)])


def _title(text, size=1050):
    cp = CharacterProperties(sz=size, b=True, solidFill=INK)
    return Title(tx=Text(rich=RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=cp),
                                                     r=[RegularTextRun(rPr=cp, t=text)])])), overlay=False)


def _no_legend_entry(ch, *indexes):
    """Leave a helper series (the invisible base of a floating bar) out of the legend."""
    ch.legend.legendEntry = [LegendEntry(idx=i, delete=True) for i in indexes]


def _axes(ch, y_fmt=None, x_title=None, y_title=None):
    ch.x_axis.delete = False
    ch.y_axis.delete = False
    ch.x_axis.txPr, ch.y_axis.txPr = _text(), _text()
    if y_fmt:
        ch.y_axis.numFmt = y_fmt
        ch.y_axis.number_format = y_fmt
    ch.y_axis.majorGridlines.spPr = _line_props("D9DDE2", 6350)
    ch.x_axis.title, ch.y_axis.title = x_title, y_title
    ch.x_axis.tickLblPos = "low"            # year labels stay at the bottom when a value is negative


def _line_props(colour, width=None, dash=None):
    from openpyxl.chart.shapes import GraphicalProperties
    from openpyxl.drawing.line import LineProperties
    ln = LineProperties(solidFill=colour, w=width, prstDash=dash)
    return GraphicalProperties(ln=ln)


def _solid(s, colour):
    s.graphicalProperties.solidFill = colour
    s.graphicalProperties.line.solidFill = colour


def _hidden(s):
    s.graphicalProperties.noFill = True
    s.graphicalProperties.line.noFill = True


def _line(s, colour, width=22225, dash=None, marker=None):
    s.graphicalProperties.line.solidFill = colour
    s.graphicalProperties.line.width = width
    if dash:
        s.graphicalProperties.line.dashStyle = dash
    s.smooth = False
    s.marker.symbol = marker or "none"
    if marker:
        s.marker.size = 6
        s.marker.graphicalProperties.solidFill = colour
        s.marker.graphicalProperties.line.solidFill = colour


def _markers_only(s, colour, symbol="diamond", size=9):
    s.graphicalProperties.line.noFill = True
    s.smooth = False
    s.marker.symbol = symbol
    s.marker.size = size
    s.marker.graphicalProperties.solidFill = colour
    s.marker.graphicalProperties.line.solidFill = "FFFFFF"


def _series(d, title, r1, c1, r2=None, c2=None):
    return Series(d.ref(r1, c1, r2, c2), title=title)


def _live_title(s, d, r, c):
    """A series named by a cell, so the name follows the model."""
    s.tx = SeriesLabel(strRef=StrRef(f"'{KEY}'!{d.at(r, c)}"))


def _size(ch, title, wide=False):
    ch.title = _title(title)
    ch.width, ch.height = (W * 2 + 1.9 if wide else W), H
    ch.legend.position = "b"
    ch.legend.txPr = _text()
    return ch


def _columns(title, stacked=False, horizontal=False):
    ch = BarChart()
    ch.type = "bar" if horizontal else "col"
    if stacked:
        ch.grouping, ch.overlap = "stacked", 100
    ch.gapWidth = 60
    return _size(ch, title)


def _lines(title=None):
    ch = LineChart()
    return _size(ch, title) if title else ch


# ---------------------------------------------------------------- the tables and charts
def scenario_table(d):
    """The checker's scenario runs, typed in (they cannot be formulas). Returns where each value sits."""
    b, sc = d.b, d.b.scenarios
    D = b.rows["DCF"]
    if not sc:
        d.head("Scenario values: not written yet")
        d.put(d.r, DATA, "The checker writes the all-bull, all-bear and one-switch values here when its scenario "
                         "runs finish (the full check). Until then the charts show the grid ranges only.",
              font=Font(italic=True, color="595959"))
        d.gap(3)
        return None
    top = d.head(f"Scenario values as of build ({sc.get('asof', '')})", ("Value per share", "12-month value"))
    d.put(d.r, DATA, "Typed in by the checker from its scenario runs. They do not move when the model changes; "
                     "run the checker again to refresh them.", font=Font(italic=True, color="595959"))
    d.r += 1
    pos = {}

    def row(key, label, value, target=None):
        pos[key] = d.r
        d.put(d.r, DATA, label)
        d.put(d.r, DATA + 1, value, fmt="num2")
        if target is not None:
            d.put(d.r, DATA + 2, target, fmt="num2")
        d.r += 1

    row("base", "Base case at build", sc["base"]["value"], sc["base"]["target"])
    row("bull", "All switches bull", sc["all"]["bull"]["value"], sc["all"]["bull"]["target"])
    row("bear", "All switches bear", sc["all"]["bear"]["value"], sc["all"]["bear"]["target"])
    for i, s in enumerate(sc.get("switches") or []):
        row(("sw", i, "bull"), f"{s['label']}: bull alone", s["bull"])
        row(("sw", i, "bear"), f"{s['label']}: bear alone", s["bear"])
    pos["stale"] = d.r
    live = f"DCF!$B${D['Value per share']}"
    d.put(d.r, DATA, f"=IF({d.b.stale_test(live, d.at(pos['base'], DATA + 1))},"
                     "\"The model has changed since these scenario values were written: run the checker again to "
                     "refresh them.\",\"Current: the base value and the case inputs match the build.\")",
          font=Font(bold=True))
    d.gap(3)
    pos["top"] = top
    return pos


def value_range(d, sc):
    """Chart 1, on the Cover: the range of value against the price."""
    b = d.b
    D, K = b.rows["DCF"], b.rows["Ke"]
    KE_VALUE = _bw(b).KE_VALUE
    price = f"Ke!${L(KE_VALUE)}${K['price']}"
    val, tgt = f"DCF!$B${D['Value per share']}", f"DCF!$B${D['12-month target']}"
    grid = {k: f"DCF!$C${D[k] + 2}:$I${D[k] + 8}" for k in ("cv_grid", "tm_grid")}
    top = d.head("Value range against the price (chart on the Cover)",
                 ("Low", "High", "High less low", "Base case", "Current price", "Grid's own high"))
    # v2.4 (Exxon live, v1.23: at a 6.3% cost of equity the grid's corner, cost of equity 1.5 points lower and
    # growth higher, reached about 525 against a 152 price and flattened every bar): a bar is drawn up to twice
    # the larger of the price and the value, and the Cover says when one is cut; the full grid stays on the DCF sheet
    cap = f"{CHART_CAP}*MAX({price},{val},{tgt})"
    rows = []
    if sc:
        rows.append(("Today: bear to bull (as of build)", "=" + d.at(sc["bear"], DATA + 1),
                     "=" + d.at(sc["bull"], DATA + 1), val, None))
    rows.append(("Today: cost of equity and growth grid", f"=MIN({grid['cv_grid']})",
                 f"=MIN(MAX({grid['cv_grid']}),{cap})", val, f"=MAX({grid['cv_grid']})"))
    if sc:
        rows.append(("In 12 months: bear to bull (as of build)", "=" + d.at(sc["bear"], DATA + 2),
                     "=" + d.at(sc["bull"], DATA + 2), tgt, None))
    rows.append(("In 12 months: cost of equity and growth grid", f"=MIN({grid['tm_grid']})",
                 f"=MIN(MAX({grid['tm_grid']}),{cap})", tgt, f"=MAX({grid['tm_grid']})"))
    r0 = d.r
    cut = []
    for lab, lo, hi, base, own in rows:
        r = d.r
        d.put(r, DATA, lab)
        d.put(r, DATA + 1, lo, fmt="num2")
        d.put(r, DATA + 2, hi, fmt="num2")
        if own:
            d.put(r, DATA + 6, own, fmt="num2")
            here = f"'{_bw(b).TITLES[KEY]}'!"        # the note sits on the Cover, the figures on the Charts sheet
            cut.append(f"{here}{d.at(r, DATA + 6)}>{here}{d.at(r, DATA + 2)}+0.005")
        d.put(r, DATA + 3, f"={d.at(r, DATA + 2)}-{d.at(r, DATA + 1)}", fmt="num2")
        d.put(r, DATA + 4, "=" + base, fmt="num2")
        d.put(r, DATA + 5, "=" + price, fmt="num2")
        d.r += 1
    r1 = d.r - 1
    d.gap()
    bars = _columns("Value per share: the range against the price", stacked=True)
    low, rng = _series(d, "Low", r0, DATA + 1, r1), _series(d, "Range of value per share", r0, DATA + 3, r1)
    _hidden(low)
    _solid(rng, MAIN)
    bars.series += [low, rng]
    bars.set_categories(d.ref(r0, DATA, r1))
    over = _lines()
    base, pr = _series(d, "Base case", r0, DATA + 4, r1), _series(d, "Current price", r0, DATA + 5, r1)
    _markers_only(base, INK)
    _line(pr, PRICE, dash="dash")
    over.series += [base, pr]
    _axes(bars, '#,##0')
    _no_legend_entry(bars, 0)
    bars += over
    bars.width, bars.height = 15.2, 9.6
    b.ws["Cover"].add_chart(bars, "K11")
    note = b.put("Cover", CUT_NOTE_ROW, 11, f"=IF(OR({','.join(cut)}),\"A grid bar is cut at twice the larger of the "
                 f"price and the value; the full grid is on the DCF sheet.\",\"\")",
                 font=Font(italic=True, color="595959", size=8))
    b.value_range_cut = (CUT_NOTE_ROW, 11)
    return top


def tornado(d, sc):
    """Chart 4: one driver changed at a time, the widest swing first, as the change from the base value."""
    b = d.b
    D, K = b.rows["DCF"], b.rows["Ke"]
    KE_VALUE = _bw(b).KE_VALUE
    g0 = D["cv_grid"] + 2                    # first value row of the grid; rows are Ke -1.5pt .. +1.5pt
    val = f"DCF!$B${D['Value per share']}"
    price = f"Ke!${L(KE_VALUE)}${K['price']}"
    items = []
    for i, s in enumerate((b.scenarios or {}).get("switches") or [] if sc else []):
        items.append((f"{s['label']} (as of build)", "=" + d.at(sc[("sw", i, "bear")], DATA + 1),
                      "=" + d.at(sc[("sw", i, "bull")], DATA + 1)))
    ke_pair = f"DCF!$F${g0 + 1},DCF!$F${g0 + 5}"       # cost of equity one point lower and higher, base growth
    g_pair = f"DCF!$E${g0 + 3},DCF!$G${g0 + 3}"        # growth half a point lower and higher, base cost of equity
    items.append(("Cost of equity, one point either way", f"=MIN({ke_pair})", f"=MAX({ke_pair})"))
    items.append(("Terminal growth, half a point either way", f"=MIN({g_pair})", f"=MAX({g_pair})"))
    n = len(items)
    d.head("What moves the value: each driver alone, value per share (as listed)", ("Low", "High", "Sort key"))
    u0 = d.r
    for i, (lab, lo, hi) in enumerate(items):
        r = d.r
        d.put(r, DATA, lab)
        d.put(r, DATA + 1, lo, fmt="num2")
        d.put(r, DATA + 2, hi, fmt="num2")
        d.put(r, DATA + 3, f"={d.at(r, DATA + 2)}-{d.at(r, DATA + 1)}+{(n - i) * 1e-7:.7f}", fmt="num2")
        d.r += 1
    u1 = d.r - 1
    d.gap(1)
    d.head("What moves the value: widest swing first, as the change from the base value (the chart reads these)",
           ("Low", "High", "Base value", "Lower case", "Higher case", "Current price", "Place"))
    keys = f"{d.at(u0, DATA + 3)}:{d.at(u1, DATA + 3)}"
    s0 = d.r
    for k in range(1, n + 1):
        r = d.r
        place = d.at(r, DATA + 7)
        d.put(r, DATA + 7, f"=MATCH(LARGE({keys},{k}),{keys},0)", fmt="0")
        pick = lambda c: f"INDEX({d.at(u0, c)}:{d.at(u1, c)},{place})"
        d.put(r, DATA, "=" + pick(DATA))
        d.put(r, DATA + 1, "=" + pick(DATA + 1), fmt="num2")
        d.put(r, DATA + 2, "=" + pick(DATA + 2), fmt="num2")
        d.put(r, DATA + 3, "=" + val, fmt="num2")
        lo, hi, base = d.at(r, DATA + 1), d.at(r, DATA + 2), d.at(r, DATA + 3)
        d.put(r, DATA + 4, f"=MIN({lo}-{base},0)", fmt="num2")
        d.put(r, DATA + 5, f"=MAX({hi}-{base},0)", fmt="num2")
        d.put(r, DATA + 6, "=0", fmt="num2")
        d.r += 1
    r = d.r                                  # the last bar: where the price sits, on the same scale
    # A price far from the value would stretch the scale until no driver could be read, so the bar is drawn only
    # when the gap is within twice the widest single move; otherwise the label gives the gap as a figure.
    gap = f"({price}-{d.at(r, DATA + 3)})"
    reach = (f"MAX(MAX({d.at(s0, DATA + 5)}:{d.at(r - 1, DATA + 5)}),"
             f"-MIN({d.at(s0, DATA + 4)}:{d.at(r - 1, DATA + 4)}))")
    drawn = f"ABS({gap})<=2*{reach}"
    d.put(r, DATA, f"=IF({drawn},\"Current price, against the base value\",\"Current price: \"&"
                   f"TEXT({gap},\"+#,##0.00;-#,##0.00\")&\" from the base value (off this scale)\")")
    d.put(r, DATA + 3, "=" + val, fmt="num2")
    d.put(r, DATA + 4, "=0", fmt="num2")
    d.put(r, DATA + 5, "=0", fmt="num2")
    d.put(r, DATA + 6, f"=IF({drawn},{gap},0)", fmt="num2")
    s1 = r
    d.r += 1
    d.put(d.r, DATA, "Each bar is the value per share with that one driver at its low and high case, less the base "
                     "value. The last bar is the current price less the base value, so a driver whose bar reaches "
                     "past it could by itself close the gap to the price. When the price is further away than twice "
                     "the widest move, the gap is given as a figure in the label and not drawn.",
          font=Font(italic=True, color="595959"))
    d.gap(3)
    ch = _columns("What moves the value most (change in value per share from the base case)", stacked=True,
                  horizontal=True)
    for c, title, colour in ((DATA + 4, "Lower case", DOWN), (DATA + 5, "Higher case", UP),
                             (DATA + 6, "Current price less the base value", TOTAL)):
        srs = _series(d, title, s0, c, s1)
        _solid(srs, colour)
        ch.series.append(srs)
    ch.set_categories(d.ref(s0, DATA, s1))
    _axes(ch, '+#,##0;-#,##0;0')
    ch.x_axis.scaling.orientation = "maxMin"          # the widest swing at the top
    ch.y_axis.crosses = "max"                          # and the amounts along the bottom
    return ch


def value_sources(d):
    """Chart 3: present value per share of each forecast year and of the terminal value."""
    b = d.b
    D = b.rows["DCF"]
    shares = f"DCF!$B${D['Shares, current (millions)']}"
    d.head("Where the value comes from: present value per share", ("Per share",))
    r0 = d.r
    for i, y in enumerate(b.fcst):
        d.put(d.r, DATA, y)
        d.put(d.r, DATA + 1, f"=DCF!${L(3 + i)}${D['cv_pv']}/{shares}", fmt="num2")
        d.r += 1
    tv = d.r
    d.put(tv, DATA, f"After {b.fcst[-1]} (terminal value)")
    d.put(tv, DATA + 1, f"=DCF!$B${D['cv_pvtv']}/{shares}", fmt="num2")
    d.r += 1
    extra = None
    if "noa_total" in D:
        extra = d.r
        d.put(extra, DATA, "Non-operating assets added")
        d.put(extra, DATA + 1, f"=DCF!$B${D['noa_total']}/{shares}", fmt="num2")
        d.r += 1
    r1 = d.r - 1
    d.put(d.r, DATA, "Value per share (the sum)", bold=True)
    d.put(d.r, DATA + 1, f"=SUM({d.at(r0, DATA + 1)}:{d.at(r1, DATA + 1)})", fmt="num2", bold=True)
    d.gap(3)
    ch = _columns("Where the value comes from (present value per share)")
    s = _series(d, "Present value per share", r0, DATA + 1, r1)
    _solid(s, MAIN)
    for row, colour in ((tv, SECOND), (extra, THIRD)):
        if row:
            pt = DataPoint(idx=row - r0)
            pt.graphicalProperties.solidFill = colour
            pt.graphicalProperties.line.solidFill = colour
            s.dPt.append(pt)
    ch.series.append(s)
    ch.set_categories(d.ref(r0, DATA, r1))
    ch.legend = None
    _axes(ch, '#,##0')
    return ch


def fcfe_history(d):
    """Chart 5: FCFE as reported against the forecast."""
    b = d.b
    rcf = next((ln["name"] for ln in (b.m.get("cash_flow_history") or {}).get("lines", [])
                if ln.get("role") == "fcfe"), None) if "RCF" in b.expr_sheets else None
    top = d.years_head("FCFE: reported history against the forecast")
    rep = d.year_row("Reported", "RCF", b.rows["RCF"][rcf], fcst=False) if rcf else None
    fc = d.year_row("Forecast", "CF", b.rows["CF"]["FCFE"], hist=False)
    d.gap()
    first = d.ycols[0] if rep else d.fy[0]
    ch = _columns("FCFE: reported history against the forecast", stacked=True)
    if rep:
        s = _series(d, "Reported", rep, first, rep, d.ycols[-1])
        _solid(s, MAIN)
        ch.series.append(s)
    s = _series(d, "Forecast", fc, first, fc, d.ycols[-1])
    _solid(s, LIGHT)
    ch.series.append(s)
    ch.set_categories(d.ref(top, first, top, d.ycols[-1]))
    _axes(ch, '#,##0')
    return ch


def bridge(d):
    """Chart 6: from net income to FCFE for one forecast year, chosen in one cell."""
    b = d.b
    R, cf = b.rows["CF"], b.cf_items
    f0, f1 = L(b.fcols[0]), L(b.fcols[-1])
    sch = {ln["name"]: ln.get("role") for ln in (b.m.get("schedules") or {}).get("lines", [])}
    lines = {ln["name"]: ln for ln in b.m["balance_sheet"]["lines"]}

    def tagged(expr, role):
        return any("{Sch:%s}" % n in str(expr) for n, r in sch.items() if r == role)

    da, other_noncash, capex, borrowing = [], [], [], []
    for key, _, kind, payload in cf["operating"]:
        if kind == "split":
            (da if b.cf_section(lines[key[0]]) == "investing" or tagged(payload, "depreciation")
             else other_noncash).append(R[key])
    for key, _, kind, payload in cf["investing"]:
        if kind == "split" and tagged(payload, "capex"):
            capex.append(R[key])
    for key, _, kind, payload in cf["financing"]:
        name = key[0] if isinstance(key, tuple) else key
        if kind in ("split", "rest") and lines.get(name, {}).get("debt") and name != b.credit_line:
            borrowing.append(R[key])
    # the year: the first one the DCF counts in full, when the model's dates say which that is
    pick_default = 1
    try:
        import datetime as dt
        ends = b.m["company"].get("forecast_period_ends") or []
        v = dt.date.fromisoformat(str(b.m["company"]["valuation_date"])[:10])
        for i, e in enumerate(ends):
            if (dt.date.fromisoformat(str(e)[:10]) - v).days >= 365:
                pick_default = i + 1
                break
    except (ValueError, TypeError, KeyError):
        pass
    pick_default = min(max(pick_default, 1), b.nf)
    d.head("From net income to FCFE, one forecast year")
    pr = d.r
    d.put(pr, DATA, f"Forecast year to show (1 = {b.fcst[0]} ... {b.nf} = {b.fcst[-1]}); change this cell")
    YELLOW, TITLES = _bw(b).YELLOW, _bw(b).TITLES
    d.put(pr, DATA + 1, pick_default, fmt="0", fill=YELLOW)
    pick = f"MIN(MAX(ROUND({d.at(pr, DATA + 1)},0),1),{b.nf})"
    yr = pr + 1
    d.put(yr, DATA, "Year shown")
    d.put(yr, DATA + 1, f"=INDEX('{TITLES['CF']}'!${f0}$2:${f1}$2,{pick})")
    d.r += 2

    def at_year(rows):
        return "+".join(f"INDEX('{TITLES['CF']}'!${f0}${r}:${f1}${r},{pick})" for r in rows) if rows else "0"

    d.head("Step", ("Amount", "Before", "After", "Hidden above zero", "Hidden below zero", "Adds, above zero",
                    "Uses, above zero", "Adds, below zero", "Uses, below zero", "Total"))
    ni, cfo, cfi, fcfe = (at_year([R[k]]) for k in ("Net income", "Cash from operating activities",
                                                     "Cash from investing activities", "FCFE"))
    A = lambda r: d.at(r, DATA + 1)
    rows = {}
    plan = [("ni", "Net income", ni, True)]
    if da:
        plan.append(("da", "Depreciation and amortization", at_year(da), False))
    if other_noncash:
        plan.append(("nc", "Other non-cash items", at_year(other_noncash), False))
    plan.append(("wc", "Working capital and other operating items", None, False))
    plan.append(("cfo", "Cash from operations", cfo, True))
    if capex:
        plan.append(("capex", "Capital expenditures", at_year(capex), False))
        if len(cf["investing"]) > len(capex):
            plan.append(("inv", "Other investing", None, False))
    else:
        plan.append(("inv", "Investing", cfi, False))
    if borrowing:
        plan.append(("nb", "Net borrowing", at_year(borrowing), False))
    if (b.m.get("dcf") or {}).get("stock_comp_policy", "cost") == "cost":     # FCFE takes it off as a cost
        er = b.rows["Eq"]["Stock compensation"]
        plan.append(("sbc", "Stock compensation, counted as a cost",
                     f"-INDEX('{TITLES['Eq']}'!${f0}${er}:${f1}${er},{pick})", False))
    plan.append(("oth", "Other equity and financing items", None, False))
    plan.append(("fcfe", "FCFE", fcfe, True))
    r0 = d.r
    for i, (k, lab, f, total) in enumerate(plan):
        rows[k] = r0 + i
    for k, lab, f, total in plan:
        r = rows[k]
        if k == "wc":
            f = f"{A(rows['cfo'])}-{A(rows['ni'])}" + "".join(f"-{A(rows[x])}" for x in ("da", "nc") if x in rows)
        elif k == "inv" and f is None:
            f = f"{cfi}-{A(rows['capex'])}"
        elif k == "oth":
            f = (f"{A(rows['fcfe'])}-{A(rows['cfo'])}" + "".join(f"-{A(rows[x])}" for x in
                                                                 ("capex", "inv", "nb", "sbc") if x in rows))
        d.put(r, DATA, lab, bold=total)
        d.put(r, DATA + 1, "=" + f, fmt="num", bold=total)
        amt, c0, c1 = d.at(r, DATA + 1), d.at(r, DATA + 2), d.at(r, DATA + 3)
        if total:
            d.put(r, DATA + 2, "=0", fmt="num")
            d.put(r, DATA + 3, "=" + amt, fmt="num")
            for c in range(DATA + 4, DATA + 10):
                d.put(r, c, "=0", fmt="num")
            d.put(r, DATA + 10, "=" + amt, fmt="num")
        else:
            d.put(r, DATA + 2, "=" + d.at(r - 1, DATA + 3), fmt="num")
            d.put(r, DATA + 3, f"={c0}+{amt}", fmt="num")
            lo, hi = f"MIN({c0},{c1})", f"MAX({c0},{c1})"
            d.put(r, DATA + 4, f"=MAX({lo},0)", fmt="num")
            d.put(r, DATA + 5, f"=MIN({hi},0)", fmt="num")
            pos, neg = f"(MAX({hi},0)-MAX({lo},0))", f"(MIN({lo},0)-MIN({hi},0))"
            d.put(r, DATA + 6, f"=IF({amt}>=0,{pos},0)", fmt="num")
            d.put(r, DATA + 7, f"=IF({amt}<0,{pos},0)", fmt="num")
            d.put(r, DATA + 8, f"=IF({amt}>=0,{neg},0)", fmt="num")
            d.put(r, DATA + 9, f"=IF({amt}<0,{neg},0)", fmt="num")
            d.put(r, DATA + 10, "=0", fmt="num")
    r1 = r0 + len(plan) - 1
    d.r = r1 + 1
    d.put(d.r, DATA, "Grey bars are totals, blue adds cash, red uses cash. FCFE is the model's own measure (the "
                     "Derived Cash Flow sheet): net cash flow before repurchases and dividends, less option "
                     "exercise proceeds. The last step before it is whatever else moved between those lines.",
          font=Font(italic=True, color="595959"))
    d.gap(3)
    ch = _columns("From net income to FCFE (grey = totals, blue adds cash, red uses cash)", stacked=True,
                  horizontal=True)
    for c, colour in ((DATA + 4, None), (DATA + 5, None), (DATA + 6, UP), (DATA + 7, DOWN), (DATA + 8, UP),
                      (DATA + 9, DOWN), (DATA + 10, TOTAL)):
        s = _series(d, None, r0, c, r1)
        _solid(s, colour) if colour else _hidden(s)
        ch.series.append(s)
    ch.set_categories(d.ref(r0, DATA, r1))
    ch.legend = None
    _axes(ch, '#,##0')
    ch.x_axis.scaling.orientation = "maxMin"          # net income at the top, FCFE at the bottom
    ch.y_axis.crosses = "max"                          # and the amounts along the bottom
    ch.x_axis.tickLblPos = "low"
    return ch


def revenue_lines(d):
    """Chart 7: revenue by line, the lines that add up to total revenue."""
    b = d.b
    lines = (b.m.get("revenue") or {}).get("lines", [])
    total = next((ln for ln in lines if ln.get("role") == "total_revenue"), None)
    if total is None:
        return None
    label = {ln["name"]: ln.get("label", ln["name"]) for ln in lines}
    parts = [n for n in total.get("sum") or [] if n in b.rows["Rev"]]
    if not parts:                  # a total written as a formula that only adds lines: {A} + {B} + {C}
        f = str(total.get("forecast") or "")
        if re.fullmatch(r"\s*\{[^{}]+\}(\s*\+\s*\{[^{}]+\})+\s*", f):
            parts = [n for n in re.findall(r"\{([^{}]+)\}", f) if n in b.rows["Rev"]]
    top = d.years_head("Revenue by line")
    if not parts:
        parts = [total["name"]]
    p0 = d.r
    for n in parts:
        d.year_row(label[n], "Rev", b.rows["Rev"][n])
    p1 = d.r - 1
    s0, s1 = p0, p1
    if len(parts) > MAX_LINES:                 # the six largest in the last reported year, the rest as Other
        keep = MAX_LINES - 1
        kc = d.ycols[-1] + 1
        d.put(top, kc, "Sort key", bold=True)
        last = d.hy[-1]
        for i, r in enumerate(range(p0, p1 + 1)):
            d.put(r, kc, f"=N({d.at(r, last)})+{(len(parts) - i) * 1e-7:.7f}", fmt="num")
        keys = f"{d.at(p0, kc)}:{d.at(p1, kc)}"
        d.gap(1)
        d.years_head("Revenue by line: the six largest and the rest (the chart reads these)")
        s0 = d.r
        for k in range(1, keep + 1):
            r = d.r
            d.put(r, kc, f"=MATCH(LARGE({keys},{k}),{keys},0)", fmt="0")
            d.put(r, DATA, f"=INDEX({d.at(p0, DATA)}:{d.at(p1, DATA)},{d.at(r, kc)})")
            for c in d.ycols:
                d.put(r, c, f"=INDEX({L(c)}${p0}:{L(c)}${p1},{d.at(r, kc)})", fmt="num")
            d.r += 1
        r = d.r
        d.put(r, DATA, "Other")
        for c in d.ycols:
            d.put(r, c, f"=SUM({L(c)}${p0}:{L(c)}${p1})-SUM({L(c)}${s0}:{L(c)}${r - 1})", fmt="num")
        s1 = r
        d.r += 1
    d.gap()
    byname = {ln["name"]: ln for ln in lines}
    start = max([first_year(byname[n].get("history") or byname[n].get("reported")) for n in parts] + [0])
    start = min(start, b.nh - 1)                     # v2.4: from the first year every line has a figure
    c0 = d.ycols[start]
    ch = _columns("Revenue by line", stacked=True)
    for i, r in enumerate(range(s0, s1 + 1)):
        s = _series(d, None, r, c0, r, d.ycols[-1])
        _live_title(s, d, r, DATA)
        _solid(s, STACK[-1] if (len(parts) > MAX_LINES and r == s1) else STACK[i % (len(STACK) - 1)])
        ch.series.append(s)
    ch.set_categories(d.ref(top, c0, top, d.ycols[-1]))
    _axes(ch, '#,##0')
    return ch


def debt_and_cash(d):
    """Chart 9: total debt against cash."""
    b = d.b
    bs = b.m["balance_sheet"]["lines"]
    debt = [b.rows["BS"][ln["name"]] for ln in bs if ln.get("debt")]
    cash = next((ln["name"] for ln in bs if ln.get("role") == "cash"), None)
    if cash is None:
        return None
    top = d.years_head("Debt and cash")
    dr = None
    if debt:
        dr = d.r
        d.put(dr, DATA, "Total debt (every borrowing line)")
        for c, mc in zip(d.ycols, b.hcols + b.fcols):
            d.put(dr, c, "=" + "+".join(d.model("BS", r, mc) for r in debt), fmt="num")
        d.r += 1
    cr = d.year_row("Cash", "BS", b.rows["BS"][cash])
    d.gap()
    ch = _lines("Debt and cash")
    for r, title, colour in ((dr, "Total debt", MAIN), (cr, "Cash", SECOND)):
        if r:
            s = _series(d, title, r, d.ycols[0], r, d.ycols[-1])
            _line(s, colour, marker="circle")
            ch.series.append(s)
    ch.set_categories(d.ref(top, d.ycols[0], top, d.ycols[-1]))
    _axes(ch, '#,##0')
    return ch


def cost_of_equity(d):
    """Chart 10: each cost of equity estimate as the risk-free rate plus beta x the premium."""
    b = d.b
    KE_VALUE = _bw(b).KE_VALUE
    K = b.rows["Ke"]
    V, Wt = L(KE_VALUE), L(KE_VALUE + 1)
    ke = lambda name: f"Ke!${V}${K[name]}"
    wt = lambda name: f"Ke!${Wt}${K[name]}"
    rf = ke("rf")
    fw_on = (b.m["cost_of_equity"].get("forward_beta") or {}).get("available", True)
    est = ([("Forward beta", "beta_forward", "ke_forward")] if fw_on else []) + [
        ("Comparable beta", "beta_comparable", "ke_comparable"), ("Historical beta", "beta_historical",
                                                                  "ke_historical")]
    d.head("How the cost of equity is built", ("Risk-free rate", "Beta x equity premium", "Cost of equity"))
    r0 = d.r
    for lab, bk, kk in est:
        r, w = d.r, wt(kk)
        d.put(r, DATA, f"=\"{lab} \"&TEXT({ke(bk)},\"0.00\")&IF(N({w})>0,\" (weight \"&TEXT({w},\"0%\")&\")\","
                       "\" (left out)\")")
        d.put(r, DATA + 1, f"=IF(N({w})>0,{rf},0)", fmt="pct2")
        d.put(r, DATA + 2, f"=IF(N({w})>0,{ke(kk)}-{rf},0)", fmt="pct2")
        d.put(r, DATA + 3, f"={d.at(r, DATA + 1)}+{d.at(r, DATA + 2)}", fmt="pct2")
        d.r += 1
    for lab, prem in (("Cost of equity used in the model", f"{ke('Ke')}-{rf}"),
                      ("The market as a whole (beta 1.00), for reference", ke("erp"))):
        r = d.r
        d.put(r, DATA, lab, bold=lab.startswith("Cost"))
        d.put(r, DATA + 1, "=" + rf, fmt="pct2")
        d.put(r, DATA + 2, "=" + prem, fmt="pct2")
        d.put(r, DATA + 3, f"={d.at(r, DATA + 1)}+{d.at(r, DATA + 2)}", fmt="pct2")
        d.r += 1
    r1 = d.r - 1
    d.gap()
    ch = _columns("How the cost of equity is built", stacked=True, horizontal=True)
    for c, title, colour in ((DATA + 1, "Risk-free rate", TOTAL), (DATA + 2, "Beta x equity risk premium", MAIN)):
        s = _series(d, title, r0, c, r1)
        _solid(s, colour)
        ch.series.append(s)
    ch.set_categories(d.ref(r0, DATA, r1))
    _axes(ch, '0.0%')
    ch.x_axis.scaling.orientation = "maxMin"
    ch.y_axis.crosses = "max"
    return ch


def driver_charts(d):
    """Chart 8: one chart per switched driver: its history, the base case, and the bull and bear cases."""
    b = d.b
    FMT, key_section = _bw(b).FMT, _bw(b).key_section
    out = []
    for sk, name, short in b.switches:
        ln = next(x for x in b.m[key_section(sk)]["lines"] if x["name"] == name)
        p, R = ln["param"], b.rows[sk]
        fmt = p.get("format", "pct")
        title = f"{ln.get('label', name)}: {p['label']}"
        if p.get("history"):                       # the driver's own history row (a growth rate has no first year)
            hist, skip = R[("param", name)], 1 if "@prev" in str(p["history"]) else 0
        elif str(ln.get("forecast", "")).strip() == "{param}" and ("history" in ln or ln.get("history_formula")):
            hist, skip = R[name], 0                # the line is the driver: its reported values are the history
        else:
            hist, skip = None, 0
        top = d.years_head(f"{title} (switch: {short})")
        base = d.r
        d.put(base, DATA, "Reported, then the base case")
        if hist:
            for c, mc in list(zip(d.hy, b.hcols))[skip:]:
                d.put(base, c, "=" + d.model(sk, hist, mc), fmt=fmt)
        for c, mc in zip(d.fy, b.fcols):
            d.put(base, c, "=" + d.model(sk, R[("base", name)], mc), fmt=fmt)
        d.r += 1
        bull = d.year_row("Bull case", sk, R[("bull", name)], hist=False, fmt=fmt)
        bear = d.year_row("Bear case", sk, R[("bear", name)], hist=False, fmt=fmt)
        d.gap()
        own = p.get("history") if isinstance(p.get("history"), list) else None
        lead = first_year(own) if own is not None else first_year(ln.get("history")) + skip
        lead = max(skip, lead)                     # v2.4: no blank years before the driver's first figure
        first = (d.hy[lead] if hist and b.nh > lead else d.fy[0])
        ch = _lines(title)
        for r, t, colour, dash in ((bull, "Bull case", THIRD, "dash"), (bear, "Bear case", DOWN, "dash"),
                                   (base, "Reported, then the base case", MAIN, None)):
            s = _series(d, t, r, first, r, d.ycols[-1])
            _line(s, colour, dash=dash, marker=None if dash else "circle")
            ch.series.append(s)
        ch.set_categories(d.ref(top, first, top, d.ycols[-1]))
        _axes(ch, FMT.get(fmt, fmt).split(";")[0])
        out.append(ch)
    return out


# ---------------------------------------------------------------- entry point
def page_breaks(n):
    """The rows after which a new printed page starts, for n charts two to a row, and whether the last page took a
    third row of charts so that no page holds one chart alone."""
    bands = (n + 1) // 2
    lonely = n % 4 == 1 and n > 1
    return [3 + k * BAND for k in range(2, bands, 2) if not (lonely and k == bands - 1)], lonely


def add(b):
    """Write the Charts sheet, the Cover chart and the grid shading. b is the Builder, every sheet written."""
    shade_grids(b)
    ws, d = b.ws[KEY], Data(b)
    b.put(KEY, 1, 1, "CHARTS", font=Font(bold=True, size=13))
    b.put(KEY, 2, 1, "Each chart reads the model's own cells and redraws when an assumption changes. Scenario bars "
                     "marked \"as of build\" are the checker's runs; the note beside the chart data says when they "
                     "are out of date. The tables the charts read are to the right, from column W.",
          font=Font(italic=True))
    d.put(3, DATA, "CHART DATA (formulas that read the model; change the model, not these cells)", bold=True)
    sc = scenario_table(d)
    value_range(d, sc)
    charts = [value_sources(d)]
    charts.append(tornado(d, sc))
    charts.append(fcfe_history(d))
    charts.append(bridge(d))
    charts.append(revenue_lines(d))
    charts.append(debt_and_cash(d))
    charts.append(cost_of_equity(d))
    charts += driver_charts(d)
    charts = [c for c in charts if c is not None]
    for i, ch in enumerate(charts):
        ws.add_chart(ch, f"{L(RIGHT if i % 2 else LEFT)}{5 + (i // 2) * BAND}")
    bands = (len(charts) + 1) // 2
    b.charts_last_row = 3 + bands * BAND
    # v2.4 (v1.23 runs: the last printed page could hold one chart alone): two rows of charts to a printed page,
    # and when the last page would carry a single chart, it joins the page above, printed a little smaller
    rows, lonely = page_breaks(len(charts))
    for r in rows:
        ws.row_breaks.append(Break(id=r))
    b.charts_scale = PRINT_SCALE[lonely]
    b.chart_count = len(charts) + 1               # the Cover chart is the one more
    # every row the same fixed height: a row that grows to fit its text (a wrapped heading in a chart table) moves
    # the rows under it, and the page breaks between the rows of charts no longer fall between the charts
    for r in range(2, max(ws.max_row, b.charts_last_row) + 1):
        ws.row_dimensions[r].height = ROW_PT
    ws.column_dimensions["A"].width = 2
    for c in range(2, DATA):
        ws.column_dimensions[L(c)].width = 9.6
    ws.column_dimensions[L(DATA)].width = 52
    for c in range(DATA + 1, DATA + 1 + max(len(d.years) + 1, 11)):
        ws.column_dimensions[L(c)].width = 13
