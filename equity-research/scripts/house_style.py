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

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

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


# ---------------------------------------------------------------- cell helpers
def restyle_font(cell, size=None, bold=None, color=None, italic=None):
    f = cell.font
    col = color if color is not None else (f.color.rgb if f.color is not None and isinstance(f.color.rgb, str)
                                           else None)
    cell.font = Font(name=FONT_NAME, size=size or (f.sz if f.sz and f.sz != 11 else BASE_SIZE),
                     bold=f.b if bold is None else bold, italic=f.i if italic is None else italic, color=col)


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
def base_pass(ws, pal):
    """Fonts to Calibri 10, inputs from yellow to the brand's pale accent, gridlines off, tab colour."""
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = pal.primary
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None and not cell.has_style:
                continue
            restyle_font(cell)
            if is_yellow(cell):
                cell.fill = fill(pal.input)
                restyle_font(cell, color=INPUT_BLUE)


def title_rows(ws, pal, width):
    """Row 1: the sheet title as a bar in the primary colour. Row 2: units, quiet grey."""
    bar(ws, 1, 1, width, pal.primary, size=14)
    ws.row_dimensions[1].height = 24
    for c in range(1, width + 1):
        cell = ws.cell(2, c)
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


# ---------------------------------------------------------------- entry point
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
    pal = b.palette
    extra = [b.reason_col, b.source_col]
    for key, ws in b.ws.items():
        if ws.title not in b.wb.sheetnames:
            continue
        base_pass(ws, pal)
        print_setup(ws, landscape=key != "Cover")
        if key == "Cover":
            continue                        # the Cover is laid out and styled in write_cover
        if key in ("Rev", "IS", "BS", "Sch", "RCF", "Eq", "CF"):    # print the numbers; reasons stay on screen
            ws.print_area = f"A1:{get_column_letter(b.fcols[-1])}{ws.max_row}"
        if key in ("Rev", "IS", "BS", "Sch", "RCF", "Eq"):
            title_rows(ws, pal, b.source_col)
            years_header(ws, pal, 3, b.hcols, b.fcols, extra)
            statement_pass(ws, pal, b.hcols, b.fcols, extra)
        elif key == "CF":
            title_rows(ws, pal, b.source_col)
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
        elif key == "Src":
            title_rows(ws, pal, 5)
            header_row_pass(ws, pal, 3, 1, 5)
        elif key == "Beta":
            title_rows(ws, pal, 4)
            header_row_pass(ws, pal, 4, 1, 4)
