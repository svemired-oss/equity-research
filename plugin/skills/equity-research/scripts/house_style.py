"""House style: the look of Sravan's hand-built models (GD V4, FedEx final), in the company's own colours.

build_workbook.py calls apply() after every sheet is written. It changes formatting only (fonts, fills, borders,
widths, gridlines, tab colours), never a value or a formula, so the checker reads the same numbers.

Colours come from the model file:

    brand:
      primary: "#003366"      # header bars, titles, banner (darkened automatically if white text would not read)
      secondary: "#A8996E"    # accents: forecast-year headers, input tint, the base cell of a sensitivity grid
      logo: brand/logo.png    # PNG or JPG, relative to the model file's folder; optional
      source: "S20"           # where the colours and logo came from (a sources id or a URL)

Without a brand block the model uses a neutral navy and steel blue.
"""
import io
import os
import re
import sys

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break

DEFAULT_PRIMARY, DEFAULT_SECONDARY = "1F3864", "8EA9DB"
FONT_NAME = "Calibri"
BASE_SIZE = 10
INPUT_BLUE = "0000FF"


# ---------------------------------------------------------------- colour helpers
def _hex(c, fallback):
    c = str(c or "").strip().lstrip("#").upper()
    return c if len(c) == 6 and all(ch in "0123456789ABCDEF" for ch in c) else fallback


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _to_hex(rgb):
    return "".join(f"{max(0, min(255, round(v))):02X}" for v in rgb)


def _lum(h):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_with_white(h):
    return 1.05 / (_lum(h) + 0.05)


def darken_for_white_text(h, target=4.5):
    """Darken a colour step by step until white text on it reads (WCAG AA, 4.5:1)."""
    rgb = _rgb(h)
    for _ in range(40):
        if contrast_with_white(_to_hex(rgb)) >= target:
            break
        rgb = tuple(v * 0.9 for v in rgb)
    return _to_hex(rgb)


def tint(h, share):
    """Mix a colour with white: share 0.1 = a pale wash of the colour."""
    return _to_hex(tuple(255 - (255 - v) * share for v in _rgb(h)))


class Palette:
    def __init__(self, brand):
        brand = brand or {}
        given = _hex(brand.get("primary"), DEFAULT_PRIMARY)
        self.primary = darken_for_white_text(given)
        self.adjusted = self.primary != given
        sec = _hex(brand.get("secondary"), DEFAULT_SECONDARY)
        self.secondary = sec
        self.secondary_text = darken_for_white_text(sec)       # forecast headers carry white text too
        self.section = tint(self.primary, 0.14)                 # section bars
        self.history = tint(self.primary, 0.07)                 # history columns
        self.input = tint(sec, 0.16)                            # input cells (blue font on a pale accent)
        self.highlight = tint(sec, 0.35)                        # the base cell of a sensitivity grid


def fill(h):
    return PatternFill("solid", fgColor=h)


THIN = Side(style="thin", color="7F7F7F")
HAIR = Side(style="hair", color="BFBFBF")
BASE_EDGE = Side(style="medium", color="16191D")


# ---------------------------------------------------------------- cell helpers
def restyle_font(cell, size=None, bold=None, color=None, italic=None):
    f = cell.font
    col = color if color is not None else (f.color.rgb if f.color is not None and isinstance(f.color.rgb, str)
                                           else None)
    cell.font = Font(name=FONT_NAME, size=size or (f.sz if f.sz and f.sz != 11 else BASE_SIZE),
                     bold=f.b if bold is None else bold, italic=f.i if italic is None else italic, color=col,
                     underline=f.u)     # v2.3: keeps the Cover guide links underlined


def is_yellow(cell):
    fg = cell.fill.fgColor.rgb if cell.fill is not None and cell.fill.fill_type else None
    return isinstance(fg, str) and fg.upper().endswith("FFF2A8")


def last_col(ws):
    return max(ws.max_column, 2)


def bar(ws, row, c1, c2, colour, font_colour="FFFFFF", size=None, bold=True):
    for c in range(c1, c2 + 1):
        cell = ws.cell(row, c)
        cell.fill = fill(colour)
        restyle_font(cell, size=size, bold=bold, color=font_colour)


# ---------------------------------------------------------------- per-sheet passes
def _hue(h):
    """(hue in degrees, saturation 0-1) of a colour."""
    import colorsys
    hue, _, sat = colorsys.rgb_to_hls(*(v / 255 for v in _rgb(h)))
    return hue * 360, sat


def _apart(a, b):
    """Degrees of hue between two colours (0 to 180); a grey has no hue, so it stands apart from any colour."""
    (ha, sa), (hb, sb) = _hue(a), _hue(b)
    if sa < 0.15 or sb < 0.15:
        return 180.0
    d = abs(ha - hb) % 360
    return min(d, 360 - d)


# v2.4 (look review, Sravan "apply"): the brand colour stays on the Cover only. Every other sheet's headers and the
# tabs use fixed house colours, so a colour means the same thing in every workbook (McDonald's and Adobe red had
# matched the risk tabs, Deere green the analysis tabs); red, amber and green are kept for ratings.
HOUSE_TABS = {"model": DEFAULT_PRIMARY, "analysis": "2E75B6", "risk": "7030A0"}


def tab_colours(pal):
    """Tabs in three fixed colours, so the workbook reads as three groups: the model (navy), the analysis drawn
    from it (Charts and the analysis sheets; blue) and the risk profile (purple). The Cover tab takes the brand's
    primary colour. None is red, amber or green, which mean a rating."""
    return dict(HOUSE_TABS, cover=pal.primary)


def base_pass(ws, pal, tab=None):
    """Fonts to Calibri 10, inputs from yellow to the brand's pale accent, gridlines off, tab colour."""
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = tab or pal.primary
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None and not cell.has_style:
                continue
            restyle_font(cell)
            if is_yellow(cell):
                cell.fill = fill(pal.input)
                restyle_font(cell, color=INPUT_BLUE)


def title_rows(ws, pal, width, top=1):
    """Row 1: the sheet title as a bar in the primary colour. Row 2: units, quiet grey. (v2.3: `top` for a part
    that starts further down a shared sheet.)"""
    bar(ws, top, 1, width, pal.primary, size=14)
    ws.row_dimensions[top].height = 24
    for c in range(1, width + 1):
        cell = ws.cell(top + 1, c)
        if cell.value is not None:
            restyle_font(cell, italic=True, color="595959")


def years_header(ws, pal, row, hcols, fcols, extra_cols):
    """History years on the primary colour, forecast years on the accent, Reason/Source on the primary."""
    bar(ws, row, 1, 1, pal.primary)
    for c in hcols:
        bar(ws, row, c, c, pal.primary)
    for c in fcols:
        bar(ws, row, c, c, pal.secondary_text)
    for c in extra_cols:
        bar(ws, row, c, c, pal.primary)
    for c in hcols + fcols:
        ws.cell(row, c).alignment = Alignment(horizontal="right")


def statement_pass(ws, pal, hcols, fcols, extra_cols, first_row=4):
    """Section headers as pale bars, history columns washed, bold totals with a rule above."""
    width = (extra_cols[-1] if extra_cols else fcols[-1])
    for r in range(first_row, ws.max_row + 1):
        a = ws.cell(r, 1)
        label = a.value
        nums = [ws.cell(r, c).value for c in hcols + fcols]
        has_vals = any(v not in (None, "") for v in nums)
        if label not in (None, "") and not has_vals:
            for c in range(1, width + 1):
                ws.cell(r, c).fill = fill(pal.section)
            restyle_font(a, bold=True, color=pal.primary)
            continue
        if has_vals:
            for c in hcols:
                cell = ws.cell(r, c)
                if cell.value not in (None, "") and not cell.fill.fill_type:
                    cell.fill = fill(pal.history)
            if a.font.b:
                for c in hcols + fcols:
                    ws.cell(r, c).border = Border(top=THIN)
        for c in extra_cols:
            cell = ws.cell(r, c)
            if cell.value is not None:
                restyle_font(cell, color="595959")
                cell.alignment = Alignment(wrap_text=False, vertical="top")


def block_sheet_pass(ws, pal, first_row=3, width=None):
    """DCF, Ke, Sources, Beta Data: bold labels with nothing beside them become section bars."""
    width = width or last_col(ws)
    for r in range(first_row, ws.max_row + 1):
        a = ws.cell(r, 1)
        if a.value is None:
            continue
        if a.font.b and ws.cell(r, 2).value in (None, ""):
            for c in range(1, width + 1):
                ws.cell(r, c).fill = fill(pal.section)
            restyle_font(a, bold=True, color=pal.primary)


def sensitivity_pass(ws, pal):
    """Each 7 x 7 sensitivity grid: header row and column on the accent, the base case highlighted."""
    for r in range(1, ws.max_row + 1):
        v = ws.cell(r, 1).value
        if not (isinstance(v, str) and v.startswith("Sensitivity")):
            continue
        hdr = r + 1
        for c in range(3, 10):
            bar(ws, hdr, c, c, pal.primary)
        for i in range(7):
            cell = ws.cell(hdr + 1 + i, 2)
            cell.fill = fill(pal.primary)
            restyle_font(cell, bold=True, color="FFFFFF")
            for c in range(3, 10):
                ws.cell(hdr + 1 + i, c).border = Border(left=HAIR, right=HAIR, top=HAIR, bottom=HAIR)
        mid = ws.cell(hdr + 4, 6)
        mid.fill = fill(pal.highlight)
        restyle_font(mid, bold=True)
        mid.border = Border(left=BASE_EDGE, right=BASE_EDGE, top=BASE_EDGE, bottom=BASE_EDGE)   # v1.23: the base
        # case keeps an outline, because the grid is now shaded by its distance from the price (charts.py)


def header_row_pass(ws, pal, row, c1, c2):
    for c in range(c1, c2 + 1):
        if ws.cell(row, c).value is not None:
            bar(ws, row, c, c, pal.primary)


# ---------------------------------------------------------------- logo
def logo_image(path, height_px=64, max_width_px=300):
    """A logo resized to a fixed height, as an openpyxl image; None when it cannot be read."""
    try:
        from openpyxl.drawing.image import Image as XLImage
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            im.load()
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA")
            im = trim(im)
            w, h = im.size
            scale = min(height_px / float(h), max_width_px / float(w))
            im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
        buf.seek(0)
        img = XLImage(buf)
        img.width, img.height = im.size
        return img
    except Exception:          # noqa: BLE001 - a bad logo never stops a build
        return None


def trim(im):
    """Cut the empty margin around a logo (white or transparent), so the mark fills its box."""
    from PIL import Image, ImageChops
    rgba = im.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(bg, rgba).convert("RGB")
    box = ImageChops.difference(flat, Image.new("RGB", flat.size, (255, 255, 255))).getbbox()
    if not box:
        return im
    pad = 4
    box = (max(0, box[0] - pad), max(0, box[1] - pad), min(im.width, box[2] + pad), min(im.height, box[3] + pad))
    return im.crop(box)


def find_logo(brand, base_dir):
    p = (brand or {}).get("logo")
    if not p:
        return None
    path = p if os.path.isabs(p) else os.path.join(base_dir or ".", p)
    return path if os.path.exists(path) else None


def part_below(ws, pal, b, page):
    """v2.3: style a part written below another on a shared sheet (Price Implied under the Scenarios, Earnings
    Quality under Returns, Market Risk under Credit and Liquidity): its own title bars, section bars, table headers
    and years row; printed from a new page, inside the sheet's print area."""
    if page is None or not page.r0:
        return
    r0 = page.r0
    title_rows(ws, pal, page.width, top=r0 + 1)
    for r in page.sections:
        for c in range(1, page.width + 1):
            ws.cell(r, c).fill = fill(pal.section)
        restyle_font(ws.cell(r, 1), bold=True, color=pal.primary)
    for r, c1, c2 in page.headers:
        bar(ws, r, c1, c2, pal.primary)
    for r in page.row_breaks:
        ws.row_breaks.append(Break(id=r))
    ws.row_breaks.append(Break(id=r0))
    if page.years_row:
        years_header(ws, pal, page.years_row, b.hcols, b.fcols, [])
    cols = [pg.print_cols or pg.width for pg in getattr(b, "risk_layout", {}).values() if pg.ws is ws]
    ws.print_area = f"A1:{get_column_letter(max(cols))}{ws.max_row}"
    # Excel ignores page breaks on a sheet fitted to the page, so a shared sheet prints at a fixed scale that fits
    # its columns across one page; each part then starts on a page of its own
    if ws.sheet_properties.pageSetUpPr.fitToPage:
        ws.sheet_properties.pageSetUpPr.fitToPage = False
        ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = None
        ws.page_setup.scale = scale_to_width(ws, max(cols))


def scale_to_width(ws, last, page_pt=734.0 * 0.9):
    """The print scale (10-100) at which columns A..last fit across one landscape page (11 in less 0.4 in margins,
    with a tenth kept spare: LibreOffice and Excel measure column widths a little differently)."""
    total = 0.0
    for c in range(1, last + 1):
        w = ws.column_dimensions[get_column_letter(c)].width or 8.43
        total += (w * 7 + 5) * 0.75                      # characters to pixels to points
    return max(10, min(100, int(page_pt / total * 100))) if total else 100


# ---------------------------------------------------------------- entry point
COVER_PRINT_COLS, COVER_CHART_ROWS = 20, 31    # the Cover chart (15.2 x 9.6 cm at K11) ends near column S, row 29


def hide_empty_years(ws, cols, first_row):
    """Hide the history year columns that hold no figure below the years row (Changes in Equity and the Derived
    Cash Flow start with the forecast)."""
    for c in cols:
        if all(ws.cell(r, c).value in (None, "") for r in range(first_row, ws.max_row + 1)):
            ws.column_dimensions[get_column_letter(c)].hidden = True


def print_setup(ws, landscape=True):
    """Fit each sheet to one page wide, so it prints or saves to PDF cleanly."""
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4


def apply(b):
    """Style every sheet a Builder wrote. b is the Builder (rows, columns and sheets are read from it)."""
    brand, pal = b.palette, Palette(None)           # v2.4: the brand on the Cover only, house navy everywhere else
    extra = [b.reason_col, b.source_col]
    tabs, groups = tab_colours(brand), getattr(sys.modules.get(type(b).__module__), "TAB_GROUP", {})
    layout = getattr(b, "risk_layout", {})
    done, fitted = set(), set()
    for key, ws in b.ws.items():
        if ws.title not in b.wb.sheetnames:
            continue
        if id(ws) in done:                  # v2.3: a part written below another on a shared sheet
            part_below(ws, pal, b, layout.get(key))
            continue
        done.add(id(ws))
        base_pass(ws, brand if key == "Cover" else pal, tabs["cover" if key == "Cover" else groups.get(key, "model")])
        print_setup(ws, landscape=key != "Cover" or bool(ws._charts))    # v1.23: the Cover chart sits beside
        if key == "Cover" and ws._charts:   # the dashboard, so the Cover prints sideways, on one page
            ws.page_setup.fitToHeight = 1
        if key == "Cover":                  # the Cover is laid out and styled in write_cover; v2.3: its print
            rows = getattr(b, "cover_print_rows", None)     # stops above the Start here guide (links, for screen)
            if rows:
                ws.print_area = f"A1:{get_column_letter(COVER_PRINT_COLS)}{max(rows, COVER_CHART_ROWS)}"
            continue
        if key in ("Rev", "IS", "BS", "Sch", "RCF", "Eq", "CF"):    # print the numbers; reasons stay on screen
            ws.print_area = f"A1:{get_column_letter(b.fcols[-1])}{ws.max_row}"
        tcol = getattr(b, "cf_terminal_col", None)          # v2.5: the Derived Cash Flow's terminal year column
        if key == "CF" and tcol:
            ws.print_area = f"A1:{get_column_letter(tcol)}{ws.max_row}"
        if key in ("Rev", "IS", "BS", "Sch", "RCF", "Eq", "CF"):      # v2.4 (clean-ups): a year column with no
            hide_empty_years(ws, b.hcols, 3 if key == "CF" else 4)     # figure at all is hidden
        if key in ("Rev", "IS", "BS", "Sch", "RCF", "Eq"):
            title_rows(ws, pal, max(b.source_col, b.reason_col))
            years_header(ws, pal, 3, b.hcols, b.fcols, extra)
            statement_pass(ws, pal, b.hcols, b.fcols, extra)
        elif key == "CF":
            if tcol:                        # v2.5: years, then the terminal year; no Reason or Source columns
                title_rows(ws, pal, tcol)
                years_header(ws, pal, 2, [], b.fcols, [])
                bar(ws, 2, tcol, tcol, pal.primary)
                ws.cell(2, tcol).alignment = Alignment(horizontal="right")
                statement_pass(ws, pal, b.hcols, b.fcols + [tcol], [], first_row=3)
                for r in range(3, ws.max_row + 1):          # the normalised year reads apart from the forecast
                    cell = ws.cell(r, tcol)
                    if cell.value not in (None, "") and not cell.fill.fill_type:
                        cell.fill = fill(pal.history)
            else:
                title_rows(ws, pal, max(b.source_col, b.reason_col))
                years_header(ws, pal, 2, [], b.fcols, extra)
                statement_pass(ws, pal, b.hcols, b.fcols, extra, first_row=3)
        elif key == "DCF":
            title_rows(ws, pal, 9)
            block_sheet_pass(ws, pal, width=9)
            sensitivity_pass(ws, pal)
        elif key == "Ke":
            title_rows(ws, pal, 17)
            for r in range(5, ws.max_row + 1):
                lab = ws.cell(r, 2)
                if lab.value and lab.font.b and ws.cell(r, 4).value in (None, ""):
                    for c in range(2, 7):
                        ws.cell(r, c).fill = fill(pal.section)
                    restyle_font(lab, bold=True, color=pal.primary)
                if ws.cell(r, 10).value == "Company":
                    header_row_pass(ws, pal, r, 10, 17)
                    for c in range(10, 18):
                        ws.cell(r, c).alignment = Alignment(wrap_text=True, vertical="center")
                    ws.row_dimensions[r].height = 30
                if ws.cell(r, 3).value == "Weighted COE":
                    for c in (3, 4):
                        ws.cell(r, c).fill = fill(pal.highlight)
        elif key == "Charts":               # v1.23: charts on the left (printed), the tables they read on the right
            import charts
            title_rows(ws, pal, charts.DATA - 1)
            bar(ws, 1, charts.DATA, charts.DATA + 11, pal.primary, size=14)
            bar(ws, 3, charts.DATA, charts.DATA + 11, pal.secondary_text)
            ws.print_area = f"A1:{get_column_letter(charts.DATA - 1)}{getattr(b, 'charts_last_row', 60)}"
            ws.sheet_properties.pageSetUpPr.fitToPage = False    # a fixed scale, so the page breaks between the
            ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = None      # rows of charts are kept
            ws.page_setup.scale = getattr(b, "charts_scale", 65)      # v2.4: smaller when the last page has
            ws.page_margins.top = ws.page_margins.bottom = 0.5          # three rows of charts
        elif key in getattr(b, "risk_layout", {}):       # v2.1: the five risk sheets (risk.py says where its
            page = b.risk_layout[key]                    # section bars and table headers are); v2.2: and the four
            # analysis sheets, which are laid out with the same Page
            title_rows(ws, pal, page.width)       # v2.4: the note row keeps the height its wrapped text needs
            for r in page.sections:
                for c in range(1, page.width + 1):
                    ws.cell(r, c).fill = fill(pal.section)
                restyle_font(ws.cell(r, 1), bold=True, color=pal.primary)
            for r, c1, c2 in page.headers:
                bar(ws, r, c1, c2, pal.primary)
            # printed: the page's own columns (helper and hidden columns to their right stay off the paper)
            ws.print_area = f"A1:{get_column_letter(page.print_cols or page.width)}{ws.max_row}"
            if page.scale:                               # too wide for one sheet of paper: a fixed scale and a
                ws.sheet_properties.pageSetUpPr.fitToPage = False            # break between two columns
                ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = None
                ws.page_setup.scale = page.scale
                if page.col_break:
                    ws.col_breaks.append(Break(id=page.col_break))
            for r in page.row_breaks:
                ws.row_breaks.append(Break(id=r))
            shared = any(pg.ws is ws and pg is not page for pg in layout.values())
            if page.one_page and not page.scale and not shared:   # a short sheet whose last table would otherwise
                ws.page_setup.fitToHeight = 1                      # be cut in two by the page
            if page.title_rows:
                ws.print_title_rows = page.title_rows
            if page.title_cols:
                ws.print_title_cols = page.title_cols
            if page.years_row:                           # a sheet with one column a year (Credit and Liquidity,
                years_header(ws, pal, page.years_row, b.hcols, b.fcols, [])     # Returns, Earnings Quality)
        elif key == "Src":
            title_rows(ws, pal, 5)
            header_row_pass(ws, pal, 3, 1, 5)
        elif key == "Beta":
            title_rows(ws, pal, 4)
            header_row_pass(ws, pal, 4, 1, 4)
        if ws.freeze_panes is None and key in FREEZE:   # v2.4 (look review, Sravan "apply"): every sheet keeps
            ws.freeze_panes = FREEZE[key]                # its title, years row and labels on screen while scrolling
    c0 = b.m.get("company") or {}                        # v2.4 (clean-ups): the file's own title and author
    b.wb.properties.title = f"{c0.get('name', '')} ({c0.get('ticker', '')}) valuation model"
    b.wb.properties.subject = "FCFE discounted cash flow valuation"
    b.wb.properties.creator = "equity-research skill"
    b.wb.properties.keywords = f"{c0.get('ticker', '')}, DCF, FCFE, equity research"
    for key, ws in b.ws.items():                         # v2.4: no text cut off (after every part is styled)
        if ws.title in b.wb.sheetnames and id(ws) not in fitted:
            fitted.add(id(ws))
            drop_rule_refs_sheet(ws)
            fit_text(ws, wrap=key != "Charts", cap=TEXT_CAP if key != "Charts" else 110)


# v2.4 (look review, Sravan "clean-ups only"): the skill's rule numbers stay in SKILL.md and the checker's report;
# the workbook's own text reads without them ("Terminal-year bridge (policy: constant leverage)")
_RULE_ONLY = re.compile(r"\s*\(rules? 0\.\d+[a-z]?\)")
_RULE_LEAD = re.compile(r"\(rules? 0\.\d+[a-z]?[,;:]?\s*")
_RULE_BARE = re.compile(r"[,;]\s*(?:see |per |under )?rules? 0\.\d+[a-z]?\b")


def drop_rule_refs(text):
    out = _RULE_LEAD.sub("(", _RULE_ONLY.sub("", text))
    return _RULE_BARE.sub("", out)


def drop_rule_refs_sheet(ws):
    for row in ws.iter_rows():
        for cell in row:
            v = cell.value
            if not isinstance(v, str) or "rule" not in v:
                continue
            if v.startswith("="):                       # only the quoted text inside a formula
                new = re.sub(r'"((?:[^"]|"")*)"', lambda m: '"' + drop_rule_refs(m.group(1)) + '"', v)
            else:
                new = drop_rule_refs(v)
            if new != v:
                cell.value = new


# v2.4: the sheets that had no frozen panes; the others set theirs where they are written. The Cover is a
# dashboard and scrolls freely.
FREEZE = {"DCF": "B3", "Ke": "A4", "Eq": "B4", "CF": "B3", "Charts": "A3", "Src": "B4"}


# ---------------------------------------------------------------- text that fits (v2.4)
# v2.4 (look review, Sravan "apply"; each live v2.2 workbook had 111 to 138 cells whose text was cut off by the
# cell beside it): after styling, a column of labels or notes widens up to TEXT_CAP, a narrow column up to
# NARROW_GROW more characters, and text still too long wraps onto more lines in a taller row. The checker reads
# the delivered workbook with the same measure (clipped_cells).
TEXT_CAP, NARROW_GROW, TEXT_COL = 60, 8, 30


def _col_width(ws, c):
    return ws.column_dimensions[get_column_letter(c)].width or 8.43


def text_width(cell, text):
    """About how many column-width units the text needs (Calibri: a character of 10-point text is about 0.9 of the
    width unit, bold about a tenth wider)."""
    f = cell.font
    size = (f.sz if f is not None and f.sz else 11)
    return len(text) * size / 11.0 * (1.1 if f is not None and f.b else 1.0)


def clipped_cells(ws, values=None):
    """[(cell, needed, available)] for text that does not fit: not wrapped, longer than its column (or merged
    range), and stopped by a filled cell before it ends. values: the same sheet read with data_only, so the text a
    formula shows is measured too."""
    merged = {(m.min_row, m.min_col): m for m in ws.merged_cells.ranges}
    inside = {(r, c) for m in ws.merged_cells.ranges for r in range(m.min_row, m.max_row + 1)
              for c in range(m.min_col, m.max_col + 1)}
    out = []
    for row in ws.iter_rows():
        for cell in row:
            v = cell.value
            if isinstance(v, str) and v.startswith("="):
                v = values.cell(cell.row, cell.column).value if values is not None else None
            if not isinstance(v, str) or not v.strip():
                continue
            if cell.alignment is not None and (cell.alignment.wrap_text or cell.alignment.shrink_to_fit):
                continue
            r, c = cell.row, cell.column
            if ws.column_dimensions[get_column_letter(c)].hidden or ws.row_dimensions[r].hidden:
                continue
            if (r, c) in merged:
                m = merged[(r, c)]
                avail, nxt = sum(_col_width(ws, k) for k in range(m.min_col, m.max_col + 1)), m.max_col + 1
            elif (r, c) in inside:
                continue
            else:
                avail, nxt = _col_width(ws, c), c + 1
            need = text_width(cell, v)
            if cell.alignment is not None and cell.alignment.horizontal in ("right", "center", "centerContinuous"):
                if need > avail + 1:           # right-aligned and centred text does not run on to the right
                    out.append((cell, need, avail))
                continue
            k = nxt
            while need > avail + 1 and k <= ws.max_column + 1 and (r, k) not in inside \
                    and ws.cell(r, k).value in (None, ""):
                avail += _col_width(ws, k)
                k += 1
            if need > avail + 1:
                out.append((cell, need, avail))
    return out


def fit_text(ws, wrap=True, cap=TEXT_CAP):
    """Widen, then wrap, until no text is cut off (formatting only; no value moves). wrap=False only widens (the
    Charts sheet: its rows keep one fixed height so the page breaks fall between the charts)."""
    found = clipped_cells(ws)
    if not found:
        return
    grow = {}
    for cell, need, avail in found:
        c = cell.column
        if (cell.row, c) in {(m.min_row, m.min_col) for m in ws.merged_cells.ranges}:
            continue
        w = _col_width(ws, c)
        cap_ = cap if (c == 1 or w >= TEXT_COL) else w + (NARROW_GROW if wrap else cap)
        grow[c] = max(grow.get(c, w), min(cap_, need + 1 - (avail - w)))
    for c, w in grow.items():
        if w > _col_width(ws, c):
            ws.column_dimensions[get_column_letter(c)].width = round(w, 1)
    import math
    if not wrap:
        return
    for cell, need, avail in clipped_cells(ws):
        a = cell.alignment
        cell.alignment = Alignment(horizontal=a.horizontal if a else None, vertical="top", wrap_text=True,
                                   indent=a.indent if a else 0)
        m = next((m for m in ws.merged_cells.ranges if m.min_row == cell.row and m.min_col == cell.column), None)
        room = (sum(_col_width(ws, k) for k in range(m.min_col, m.max_col + 1)) if m else _col_width(ws, cell.column))
        lines = max(1, math.ceil(need / max(room - 1, 1)))
        size = (cell.font.sz if cell.font is not None and cell.font.sz else 11)
        tall = lines * size * 1.35 + 2
        rd = ws.row_dimensions[cell.row]
        if (rd.height or 15) < tall:
            rd.height = round(tall, 1)
