"""Build a GD V4-layout workbook from one model file.

    python scripts/build_workbook.py MODEL.yaml OUT.xlsx [--stop1]

--stop1 writes only the Revenue Model sheet and its switchboard, for the first review.

The model file holds the history and every assumption (see references/assumptions.yaml). Claude writes the model file;
this script writes the workbook. Nothing in the workbook is typed by hand: history values are inputs (blue),
assumptions are inputs on yellow, and every forecast cell is a formula.

Expression lines use {Name} for a line on the same sheet, {IS:Name} for another sheet, {Name@prev} for the prior
year, {Name@next} for the next year, {prev} for this line's prior year, and {param} for this line's assumption row.
Sheet keys: Rev, IS, BS, Sch, Eq, CF, RCF, Ke.

The optional cash_flow_history section writes the 10-K cash flow statement as a history sheet (Reported Cash Flow).
Its lines need no forecast; a line given one shows the model's forecast next to the reported history.
"""
import datetime as dt
import re
import os
import sys

import yaml
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter as L

import house_style

TITLES = {"Cover": "Cover", "DCF": "DCF", "Ke": "Ke", "Rev": "Revenue Model", "IS": "Income Statement",
          "BS": "Balance Sheet", "Eq": "Changes in Equity", "CF": "Derived Cash Flow", "RCF": "Reported Cash Flow",
          "Sch": "Schedules", "Beta": "Beta Data", "Src": "Sources"}
EXPR_SHEETS = ("Rev", "IS", "BS", "Sch")
OPTIONAL_EXPR_SHEETS = ("RCF",)       # written only when the model file has the section
HISTORY_ONLY = ("RCF",)               # lines on these sheets may have no forecast


def expr_sheet_keys(model):
    return list(EXPR_SHEETS) + [k for k in OPTIONAL_EXPR_SHEETS if model.get(key_section(k))]

BLUE, BLACK, GREEN = Font(color="0000FF"), Font(color="000000"), Font(color="008000")
BOLD, TITLE = Font(bold=True), Font(bold=True, size=13)
RED_BOLD = Font(bold=True, color="C00000")
YELLOW = PatternFill("solid", fgColor="FFF2A8")
FMT = {"num": '#,##0;(#,##0);"-"', "num1": '#,##0.0;(#,##0.0);"-"', "num2": '#,##0.00;(#,##0.00);"-"',
       "pct": '0.0%;(0.0%);"-"', "pct2": '0.00%', "x": '0.0"x"', "date": "yyyy-mm-dd", "num3": '#,##0.000'}
TOKEN = re.compile(r"\{([^{}]+)\}")
# Cover layout (GD V4 / FedEx final): dashboard labels in D, values in E; switchboard labels in H, switches in I
COVER_LABEL, COVER_VALUE, SW_LABEL, SW_COL = 4, 5, 8, 9
SW_FIRST_ROW = 13
KE_VALUE = 4          # Ke sheet (GD V4): labels in C, values in D, weights in E, sources in F
RATING_WORDS = ("BUY", "DO NOT BUY")    # rule 0.6; cover.rating_words can change the labels
RANGE_WORD_MAIN = "BUY ONLY AT THE 6.5% PREMIUM"  # rare: today's premium is above 6.5% and only the main line clears
RANGE_WORD = "BUY ONLY AT TODAY'S PREMIUM"   # v1.14: clears its hurdle at today's premium, not at 6.5%


LEAD_W = (0.6, 0.3, 0.1)   # rule 0.2b: lead beta, the other beta, forward cross-check
OUT_W = 0.5      # rule 0.2b: weight of a Ke estimate more than 2 points from the median (1 = equal thirds)

class ModelError(Exception):
    pass


class Builder:
    def __init__(self, model):
        self.m = model
        c = model["company"]
        if str(c.get("valuation_date", "today")).lower() in ("today", "none", ""):
            c["valuation_date"] = dt.date.today().isoformat()   # the model is built on today's date
        self.hist = [str(y) for y in c["history_years"]]
        self.fcst = [str(y) for y in c["forecast_years"]]
        self.nh, self.nf = len(self.hist), len(self.fcst)
        self.hcols = list(range(2, 2 + self.nh))
        self.fcols = list(range(2 + self.nh, 2 + self.nh + self.nf))
        self.last_h = self.hcols[-1]
        self.reason_col = self.fcols[-1] + 1
        self.source_col = self.reason_col + 1
        self.rows = {k: {} for k in TITLES}
        self.switches = []          # (sheet key, line name, short label)
        self.flags = {}
        self.wb = Workbook()
        self.ws = {}
        self.expr_sheets = expr_sheet_keys(model)
        self.beta = model.get("cost_of_equity", {}).get("beta_data")
        self.palette = house_style.Palette(model.get("brand"))
        self.base_dir = None        # set by build(): the folder of the output (and the model file), for the logo
        for key in ("Cover", "DCF", "Ke", "Rev", "IS", "BS", "Eq", "CF", "RCF", "Sch", "Beta", "Src"):
            if key in OPTIONAL_EXPR_SHEETS and key not in self.expr_sheets:
                continue
            if key == "Beta" and not self.beta:
                continue
            ws = self.wb.active if key == "Cover" else self.wb.create_sheet()
            ws.title = TITLES[key]
            self.ws[key] = ws

    # ---------- references ----------
    def ref(self, sheet, key, col, here, absolute=False):
        try:
            row = self.rows[sheet][key]
        except KeyError:
            raise ModelError(f"{TITLES[here]}: no line {key!r} on {TITLES[sheet]}")
        if sheet == "Ke":
            return f"Ke!${L(KE_VALUE)}${row}"
        addr = f"${L(col)}${row}" if absolute else f"{L(col)}{row}"
        return addr if sheet == here else f"'{TITLES[sheet]}'!{addr}"

    def expr(self, text, here, line, col):
        def sub(m):
            tok = m.group(1).strip()
            prev, nxt = tok.endswith("@prev"), tok.endswith("@next")
            if prev or nxt:
                tok = tok[:-5]
            c = col - 1 if prev else col + 1 if nxt else col
            if tok == "param":
                return self.ref(here, ("param", line), c, here)
            if tok == "prev":
                return self.ref(here, line, col - 1, here)
            sheet, name = here, tok
            if ":" in tok and tok.split(":", 1)[0] in TITLES:
                sheet, name = tok.split(":", 1)
            return self.ref(sheet, name, c, here)
        return "=" + TOKEN.sub(sub, str(text))

    def put(self, sheet, row, col, value, fmt=None, font=None, fill=None, bold=False):
        cell = self.ws[sheet].cell(row=row, column=col, value=value)
        if font is None:
            if isinstance(value, str) and value.startswith("="):
                font = GREEN if "!" in value else BLACK
            elif isinstance(value, (int, float)):
                font = BLUE
        if font is not None:
            cell.font = Font(color=font.color, bold=bold or font.bold, size=font.sz, italic=font.i)
        elif bold:
            cell.font = BOLD
        if fmt:
            cell.number_format = FMT.get(fmt, fmt)
        if fill:
            cell.fill = fill
        return cell

    def years_row(self, sheet, row, history=True):
        if history:
            for c, y in zip(self.hcols, self.hist):
                self.put(sheet, row, c, y, bold=True).alignment = Alignment(horizontal="right")
        for c, y in zip(self.fcols, self.fcst):
            self.put(sheet, row, c, y, bold=True).alignment = Alignment(horizontal="right")
        self.put(sheet, row, self.reason_col, "Reason", bold=True)
        self.put(sheet, row, self.source_col, "Source", bold=True)

    def check_len(self, values, what, n):
        if len(values) != n:
            raise ModelError(f"{what}: expected {n} values, got {len(values)}")

    # ---------- layout ----------
    def layout_expr_sheet(self, key):
        spec = self.m.get(key_section(key), {})
        lines = spec.get("lines", [])
        row = 4
        for ln in lines:
            if ln.get("blank_before"):
                row += 1
            self.rows[key][ln["name"]] = row
            row += 1
        row += 1
        self.rows[key]["__assumptions_header"] = row
        row += 1
        for ln in lines:
            p = ln.get("param")
            if not p:
                continue
            if p.get("switch"):
                self.rows[key][("param", ln["name"])] = row
                self.rows[key][("bull", ln["name"])] = row + 1
                self.rows[key][("base", ln["name"])] = row + 2
                self.rows[key][("bear", ln["name"])] = row + 3
                self.switches.append((key, ln["name"], p["switch"]))
                row += 4
            else:
                self.rows[key][("param", ln["name"])] = row
                row += 1
        self.rows[key]["__end"] = row

    def layout(self):
        for key in self.expr_sheets:
            self.layout_expr_sheet(key)
        eq = ["Opening retained earnings", "Net income", "Dividends", "Other changes in retained earnings",
              "Closing retained earnings", None,
              "Dividend per share", ("param", "Dividend per share"), None, "Repurchase value", "Price per share",
              ("param", "Price per share"), "Shares repurchased", None, "Share count",
              ("param", "Share count"), None, "Treasury stock", "Treasury shares reissued", None,
              "Additional paid-in capital", ("param", "Additional paid-in capital"), "Stock compensation",
              "Option exercise proceeds"]
        r = 4
        for k in eq:
            if k is not None:
                self.rows["Eq"][k] = r
            r += 1
        for k in ("Repurchase value", "Treasury shares reissued", "Stock compensation", "Option exercise proceeds",
                  "Other changes in retained earnings"):
            self.rows["Eq"][("param", k)] = self.rows["Eq"][k]
        self.layout_cash_flow()

    def cf_section(self, ln):
        """Where a balance-sheet line's change goes on the cash flow statement."""
        if ln.get("cf_section"):
            return ln["cf_section"]
        if ln.get("debt") or ln.get("kind") == "equity":
            return "financing"
        return "operating"

    def cf_splits(self, ln):
        """Parts of a line's change shown separately (depreciation, capex, stock compensation...); the rest stays."""
        splits = [tuple(x) for x in ln.get("cf_split", [])]
        if ln.get("role") == "apic":
            splits += [("Stock compensation (non-cash)", "operating", "{Eq:Stock compensation}"),
                       ("Option exercise proceeds", "financing", "{Eq:Option exercise proceeds}"),
                       ("Treasury shares reissued: APIC side (non-cash)", "financing",
                        "-{Eq:Treasury shares reissued}")]
        return splits

    def layout_cash_flow(self):
        bs = self.m["balance_sheet"]
        self.cf_lines = [ln for ln in bs["lines"] if "history" in ln
                         and ln.get("role") not in ("cash", "retained_earnings", "treasury_stock")]
        R = self.rows["CF"]
        self.cf_items = {"operating": [], "investing": [], "financing": []}   # (row key, label, kind, payload)
        self.cf_items["operating"].append(("Net income", "Net income", "ni", None))
        for ln in self.cf_lines:
            for label, sec, expr in self.cf_splits(ln):
                self.cf_items[sec].append(((ln["name"], label), "  " + label, "split", expr))
            rest = "  " + (f"Other change in {ln.get('label', ln['name']).lower()}" if self.cf_splits(ln)
                           else f"Change in {ln.get('label', ln['name']).lower()}")
            self.cf_items[self.cf_section(ln)].append((ln["name"], rest, "rest", ln))
        reo = self.m.get("equity", {}).get("retained_earnings_other")
        if reo:   # a retained-earnings change outside net income and dividends (e.g. a spin-off of net liabilities)
            self.cf_items[reo.get("cf_section", "financing")].append(
                ("RE other", "  " + reo.get("label", "Other changes in retained earnings"), "reo", None))
        self.cf_items["financing"] += [("Repurchases", "  Share repurchases (cash)", "rep", None),
                                       ("Treasury reissued", "  Treasury shares reissued: treasury side (non-cash)",
                                        "reiss", None),
                                       ("Dividends", "  Dividends paid", "div", None)]
        r = 3
        for sec, total in (("operating", "Cash from operating activities"),
                           ("investing", "Cash from investing activities"),
                           ("financing", "Cash from financing activities")):
            R[("header", sec)] = r
            r += 1
            R[("first", sec)] = r
            for key, *_ in self.cf_items[sec]:
                R[key] = r
                r += 1
            R[("last", sec)] = r - 1
            R[total] = r
            r += 2
        for k in ("Net cash flow", None, "Opening cash", "Closing cash", None, "FCFE", None, "Balance check"):
            if k:
                R[k] = r
            r += 1
        # a credit line that draws only when cash would fall below a minimum needs the cash flow without it
        self.credit_line = next((ln["name"] for ln in bs["lines"] if ln.get("role") == "credit_line"), None)
        if self.credit_line:
            R["Net cash flow before the credit line"] = r + 1

    # ---------- expression sheets ----------
    def write_expr_sheet(self, key):
        spec = self.m.get(key_section(key), {})
        ws = self.ws[key]
        self.put(key, 1, 1, spec.get("title", TITLES[key]).upper(), font=TITLE)
        self.put(key, 2, 1, f"{self.m['company']['units']}", font=Font(italic=True))
        self.years_row(key, 3)
        for ln in spec.get("lines", []):
            name, row = ln["name"], self.rows[key][ln["name"]]
            fmt = ln.get("format", "num")
            bold = bool(ln.get("bold"))
            self.put(key, row, 1, ln.get("label", name), bold=bold)
            if ln.get("header"):
                continue
            both = ln.get("formula") or (" + ".join("{%s}" % n for n in ln["sum"]) if "sum" in ln else None)
            if "history" in ln:
                vals = ln["history"]
                self.check_len(vals, f"{TITLES[key]} {name} history", self.nh)
                for c, v in zip(self.hcols, vals):
                    if v is None:
                        continue
                    cell = self.put(key, row, c, v, fmt=fmt, bold=bold)
                    if ln.get("history_source") and c == self.last_h:
                        cell.comment = Comment(f"Source: {ln['history_source']}", "model")
            elif both or ln.get("history_formula"):
                h = ln.get("history_formula") or both
                for c in self.hcols:
                    self.put(key, row, c, self.expr(h, key, name, c), fmt=fmt, bold=bold)
            history_only = key in HISTORY_ONLY or ln.get("history_only")
            f = ln.get("forecast") or (None if history_only else both)
            if ln.get("role") == "cash" and key == "BS":
                f = "{CF:Closing cash}"
            if f is None and not history_only:
                raise ModelError(f"{TITLES[key]} {name}: no forecast")
            for c in self.fcols if f else ():
                self.put(key, row, c, self.expr(f, key, name, c), fmt=fmt, bold=bold)
            if ln.get("reason"):
                self.put(key, row, self.reason_col, ln["reason"])
            if ln.get("source"):
                self.put(key, row, self.source_col, ln["source"])
        # assumptions block
        r0 = self.rows[key]["__assumptions_header"]
        if any(ln.get("param") for ln in spec.get("lines", [])):
            self.put(key, r0, 1, "ASSUMPTIONS", bold=True)
        for ln in spec.get("lines", []):
            p = ln.get("param")
            if not p:
                continue
            name = ln["name"]
            fmt = p.get("format", "pct")
            row = self.rows[key][("param", name)]
            self.put(key, row, 1, f"{ln.get('label', name)}: {p['label']}")
            if p.get("history"):
                for c in self.hcols:
                    self.put(key, row, c, f"=IFERROR({self.expr(p['history'], key, name, c)[1:]},\"\")", fmt=fmt)
            if p.get("switch"):
                sw = self.cover_switch_row[(key, name)]
                for i, c in enumerate(self.fcols):
                    b, m_, s = (f"{L(c)}{self.rows[key][(k, name)]}" for k in ("bull", "base", "bear"))
                    self.put(key, row, c, f"=CHOOSE(Cover!${L(SW_COL)}${sw},{b},{m_},{s})", fmt=fmt)
                for k in ("bull", "base", "bear"):
                    vals = p.get(k)
                    if vals is None:
                        raise ModelError(f"{name}: switched driver needs {k}")
                    self.check_len(vals, f"{name} {k}", self.nf)
                    rr = self.rows[key][(k, name)]
                    self.put(key, rr, 1, f"    {k.capitalize()}")
                    for c, v in zip(self.fcols, vals):
                        self.put(key, rr, c, v, fmt=fmt, fill=YELLOW)
            else:
                self.check_len(p["base"], f"{name} base", self.nf)
                for c, v in zip(self.fcols, p["base"]):
                    self.put(key, row, c, v, fmt=fmt, fill=YELLOW)
            if p.get("reason"):
                self.put(key, row, self.reason_col, p["reason"])
            if p.get("source"):
                self.put(key, row, self.source_col, p["source"])
        ws.column_dimensions["A"].width = 46
        for c in self.hcols + self.fcols:
            ws.column_dimensions[L(c)].width = 12
        ws.column_dimensions[L(self.reason_col)].width = 70
        ws.freeze_panes = "B4"

    # ---------- changes in equity ----------
    def write_equity(self):
        e, key, R = self.m["equity"], "Eq", self.rows["Eq"]
        bs_role = {ln.get("role"): ln["name"] for ln in self.m["balance_sheet"]["lines"] if ln.get("role")}
        for need in ("retained_earnings", "treasury_stock", "apic"):
            if need not in bs_role:
                raise ModelError(f"Balance sheet needs a line with role: {need}")
        self.put(key, 1, 1, "CHANGES IN EQUITY", font=TITLE)
        self.put(key, 2, 1, self.m["company"]["units"] + "; shares in millions, prices per share",
                 font=Font(italic=True))
        self.years_row(key, 3)
        labels = {"Repurchase value": "Share repurchases (cash)",
                  "Treasury shares reissued": "Treasury shares reissued for equity awards (at cost)",
                  "Stock compensation": "Stock compensation expense (non-cash, into APIC)",
                  "Option exercise proceeds": "Option exercise proceeds (cash, into APIC)",
                  "Other changes in retained earnings": (self.m["equity"].get("retained_earnings_other") or {}).get(
                      "label", "Other changes in retained earnings")}
        for k, r in R.items():
            if isinstance(k, str):
                self.put(key, r, 1, labels.get(k, k), bold=k in ("Closing retained earnings", "Share count"))
        F, ni = self.fcols, self.m["income_statement"]["net_income_line"]
        price_start = e["buyback_price_growth"].get("start") == "current_price"
        ke_price = f"Ke!${L(KE_VALUE)}${self.rows['Ke']['price']}"
        for i, c in enumerate(F):
            first = i == 0
            p = L(c - 1)
            col = L(c)
            self.put(key, R["Opening retained earnings"], c,
                     f"='{TITLES['BS']}'!{p}{self.rows['BS'][bs_role['retained_earnings']]}" if first
                     else f"={p}{R['Closing retained earnings']}", fmt="num")
            self.put(key, R["Net income"], c, f"='{TITLES['IS']}'!{col}{self.rows['IS'][ni]}", fmt="num")
            self.put(key, R["Dividends"], c, f"={col}{R['Dividend per share']}*{col}{R['Share count']}", fmt="num")
            self.put(key, R["Closing retained earnings"], c,
                     f"={col}{R['Opening retained earnings']}+{col}{R['Net income']}-{col}{R['Dividends']}"
                     f"+{col}{R['Other changes in retained earnings']}",
                     fmt="num", bold=True)
            self.put(key, R["Dividend per share"], c,
                     f"={p}{R['Dividend per share']}*(1+{col}{R[('param', 'Dividend per share')]})", fmt="num2")
            self.put(key, R["Price per share"], c,
                     f"={ke_price}" if first and price_start else
                     f"={p}{R['Price per share']}*(1+{col}{R[('param', 'Price per share')]})", fmt="num2")
            self.put(key, R["Shares repurchased"], c, f"={col}{R['Repurchase value']}/{col}{R['Price per share']}",
                     fmt="num2")
            self.put(key, R["Share count"], c,
                     f"={p}{R['Share count']}-{col}{R['Shares repurchased']}+{col}{R[('param', 'Share count')]}",
                     fmt="num2", bold=True)
            self.put(key, R["Treasury stock"], c,
                     f"={p}{R['Treasury stock']}-{col}{R['Repurchase value']}+{col}{R['Treasury shares reissued']}",
                     fmt="num")
            self.put(key, R["Additional paid-in capital"], c,
                     f"={p}{R['Additional paid-in capital']}+{col}{R[('param', 'Additional paid-in capital')]}"
                     f"+{col}{R['Stock compensation']}+{col}{R['Option exercise proceeds']}"
                     f"-{col}{R['Treasury shares reissued']}", fmt="num")
        h = self.last_h
        self.put(key, R["Dividend per share"], h, e["last_dividend_per_share"], fmt="num2")
        self.put(key, R["Price per share"], h, e["last_buyback_price"], fmt="num2")
        self.put(key, R["Share count"], h, e["last_share_count"], fmt="num3")
        for name, role in (("Treasury stock", "treasury_stock"), ("Additional paid-in capital", "apic")):
            self.put(key, R[name], h, f"='{TITLES['BS']}'!{L(h)}{self.rows['BS'][bs_role[role]]}", fmt="num")
        params = [("Dividend per share", "dividend_growth", "Dividend growth", "pct"),
                  ("Repurchase value", "repurchase_value", None, "num"),
                  ("Price per share", "buyback_price_growth", "Buyback price growth", "pct"),
                  ("Share count", "shares_issued", "Shares issued (equity awards)", "num2"),
                  ("Treasury shares reissued", "treasury_reissued", None, "num"),
                  ("Additional paid-in capital", "apic_change", "APIC change (other)", "num"),
                  ("Stock compensation", "stock_compensation", None, "num"),
                  ("Option exercise proceeds", "option_proceeds", None, "num"),
                  ("Other changes in retained earnings", "retained_earnings_other", None, "num")]
        for line, field, label, fmt in params:
            p = e.get(field) or {"base": [0] * self.nf, "reason": "not modeled (zero)"}
            row = R[("param", line)]
            if label:
                self.put(key, row, 1, f"    {label}")
            cols = F[1:] if (field == "buyback_price_growth" and price_start) else F
            if p.get("base") == "ke":
                for c in cols:
                    self.put(key, row, c, f"=Ke!${L(KE_VALUE)}${self.rows['Ke']['Ke']}", fmt=fmt)
            else:
                self.check_len(p["base"], f"equity {field}", self.nf)
                for c, v in zip(F, p["base"]):
                    if c in cols:
                        self.put(key, row, c, v, fmt=fmt, fill=YELLOW)
            self.put(key, row, self.reason_col, p.get("reason", ""))
            self.put(key, row, self.source_col, p.get("source", ""))
        self.ws[key].column_dimensions["A"].width = 48
        self.ws[key].column_dimensions[L(self.reason_col)].width = 70

    # ---------- derived cash flow ----------
    def write_cash_flow(self):
        key, R = "CF", self.rows["CF"]
        bs, bsr = self.m["balance_sheet"], self.rows["BS"]
        roles = {ln.get("role"): ln["name"] for ln in bs["lines"] if ln.get("role")}
        self.put(key, 1, 1, "DERIVED CASH FLOW (from balance sheet changes)", font=TITLE)
        self.years_row(key, 2, history=False)
        bsn, eqn = f"'{TITLES['BS']}'!", f"'{TITLES['Eq']}'!"
        titles = {"operating": "OPERATING ACTIVITIES", "investing": "INVESTING ACTIVITIES",
                  "financing": "FINANCING ACTIVITIES"}
        totals = {"operating": "Cash from operating activities", "investing": "Cash from investing activities",
                  "financing": "Cash from financing activities"}
        for sec in titles:
            self.put(key, R[("header", sec)], 1, titles[sec], bold=True)
            for rk, label, kind, _ in self.cf_items[sec]:
                self.put(key, R[rk], 1, label, bold=kind == "ni")
            self.put(key, R[totals[sec]], 1, totals[sec], bold=True)
        for k in ("Net cash flow", "Opening cash", "Closing cash", "FCFE", "Balance check"):
            self.put(key, R[k], 1, k, bold=k in ("Net cash flow", "Closing cash", "FCFE"))
        sbc_cost = (self.m.get("dcf") or {}).get("stock_comp_policy", "cost") == "cost"
        self.put(key, R["FCFE"] + 1, 1, "FCFE = net cash flow before repurchases and dividends, less option "
                                        "exercise proceeds (cash from new shareholders)"
                 + (", less stock compensation (a cost to today's owners: Sravan, Dec 6 2026)" if sbc_cost else "")
                 + (", excluding credit-line draws (a liquidity backstop, not cash for owners)"
                    if self.credit_line else ""),
                 font=Font(italic=True))
        for i, c in enumerate(self.fcols):
            col, p = L(c), L(c - 1)
            for sec in titles:
                for rk, label, kind, payload in self.cf_items[sec]:
                    if kind == "ni":
                        f = f"='{TITLES['IS']}'!{col}{self.rows['IS'][self.m['income_statement']['net_income_line']]}"
                    elif kind == "split":
                        f = self.expr(payload, key, None, c)
                    elif kind == "rest":
                        ln, r = payload, bsr[payload["name"]]
                        if ln["kind"] == "asset":
                            f = f"={bsn}{p}{r}-{bsn}{col}{r}"
                        elif ln["kind"] in ("liability", "equity"):
                            f = f"={bsn}{col}{r}-{bsn}{p}{r}"
                        else:
                            raise ModelError(f"Balance sheet {ln['name']}: kind must be asset, liability or equity")
                        parts = [R[(ln["name"], lab)] for lab, *_ in self.cf_splits(ln)]
                        if parts:
                            f += "-(" + "+".join(f"{col}{x}" for x in parts) + ")"
                    elif kind == "rep":
                        f = f"=-{eqn}{col}{self.rows['Eq']['Repurchase value']}"
                    elif kind == "reo":
                        f = f"={eqn}{col}{self.rows['Eq']['Other changes in retained earnings']}"
                    elif kind == "reiss":
                        f = f"={eqn}{col}{self.rows['Eq']['Treasury shares reissued']}"
                    else:
                        f = f"=-{eqn}{col}{self.rows['Eq']['Dividends']}"
                    self.put(key, R[rk], c, f, fmt="num", bold=kind == "ni")
                empty = R[("last", sec)] < R[("first", sec)]
                self.put(key, R[totals[sec]], c, "=0" if empty else
                         f"=SUM({col}{R[('first', sec)]}:{col}{R[('last', sec)]})", fmt="num", bold=True)
            self.put(key, R["Net cash flow"], c, "=" + "+".join(f"{col}{R[t]}" for t in totals.values()),
                     fmt="num", bold=True)
            self.put(key, R["Opening cash"], c,
                     f"={bsn}{p}{bsr[roles['cash']]}" if i == 0 else f"={p}{R['Closing cash']}", fmt="num")
            self.put(key, R["Closing cash"], c, f"={col}{R['Opening cash']}+{col}{R['Net cash flow']}", fmt="num",
                     bold=True)
            self.put(key, R["FCFE"], c,
                     f"={col}{R['Net cash flow']}-{col}{R['Repurchases']}-{col}{R['Dividends']}"
                     f"-{eqn}{col}{self.rows['Eq']['Option exercise proceeds']}"
                     + (f"-{eqn}{col}{self.rows['Eq']['Stock compensation']}" if sbc_cost else "")
                     + (f"-{col}{R[self.credit_line]}" if self.credit_line else ""),
                     fmt="num", bold=True)
            ta, tle = bsr[bs["total_assets_line"]], bsr[bs["total_liabilities_and_equity_line"]]
            self.put(key, R["Balance check"], c, f"={bsn}{col}{ta}-{bsn}{col}{tle}", fmt="num2")
            if self.credit_line:
                items = [R[k] for sec in titles for k, *_ in self.cf_items[sec] if k != self.credit_line]
                self.put(key, R["Net cash flow before the credit line"], c,
                         "=" + "+".join(f"{col}{x}" for x in items), fmt="num")
        if self.credit_line:
            self.put(key, R["Net cash flow before the credit line"], 1,
                     "Net cash flow before the credit line (sets the draw)", font=Font(italic=True))
        self.ws[key].column_dimensions["A"].width = 58

    # ---------- cost of equity ----------
    def write_ke(self):
        """Cost of equity in the layout of GD V4: labels in C, values in D, weights in E, sources in F; the peer
        re-levering table to the right in J:Q."""
        k, key = self.m["cost_of_equity"], "Ke"
        ws, R = self.ws[key], self.rows["Ke"]
        VC, WC, SC = KE_VALUE, KE_VALUE + 1, KE_VALUE + 2
        V = L(VC)
        state = {"r": 7}

        def line(label, value=None, fmt=None, source=None, name=None, bold=False, weight=None, section=False):
            r = state["r"]
            state["r"] += 1
            if section:
                self.put(key, r, 2, label, bold=True)
                return r
            self.put(key, r, 3, label, bold=bold)
            if value is not None:
                self.put(key, r, VC, value, fmt=fmt, bold=bold,
                         fill=YELLOW if isinstance(value, (int, float)) else None)
            if weight is not None:
                self.put(key, r, WC, weight, fmt="pct", fill=YELLOW)
            if source:
                self.put(key, r, SC, source)
            if name:
                R[name] = r
            return r

        c0 = self.m["company"]
        self.put(key, 1, 1, "COST OF EQUITY", font=TITLE)
        self.put(key, 2, 2, "Company name", bold=True)
        self.put(key, 2, 4, "Company ticker", bold=True)
        self.put(key, 3, 2, c0["name"])
        self.put(key, 3, 4, c0["ticker"])
        self.put(key, 4, 2, "(Blue = input, Black = calculation; column E = weight, column F = source)",
                 font=Font(italic=True))
        self.put(key, 6, SC, "Source", bold=True)
        line("S&P 500 data", section=True)
        sp = k["sp500"]
        r_pe = line("S&P 500 Forward P/E", sp["forward_pe"], "num2", sp.get("source"))
        r_g = line("Projected EPS growth rate (g S&P)", sp["eps_growth"], "pct2", sp.get("source"))
        r_rf = line("Risk-free rate (Rf)", k["risk_free_rate"], "pct2", k.get("risk_free_source"), name="rf")
        # v1.9 (rule 0.2b): market growth above 15% is not growth forever, the same cap the company's growth has
        # (AAPL v1.8: 21.9% gave a 27.6% market return and a forward beta of 0.34). Replays set growth_cap: none.
        cap = sp.get("growth_cap", 0.15)
        if isinstance(cap, (int, float)) and not isinstance(cap, bool):
            r_rm = line(f"Implied required return on equity (Rs&p500) = 1 / forward P/E + g (g capped at {cap:.0%})",
                        f"=(1/{V}{r_pe})+MIN({V}{r_g},{cap})", "pct2")
        else:
            r_rm = line("Implied required return on equity (Rs&p500) = 1 / forward P/E + g",
                        f"=(1/{V}{r_pe})+{V}{r_g}", "pct2")
        r_ierp = line("Implied equity risk premium (Rm), reference", f"={V}{r_rm}-{V}{r_rf}", "pct2")
        state["r"] += 1
        line("Beta", section=True)
        line(c0["name"], bold=True)
        beta_top = state["r"]
        fw = k["forward_beta"]
        r_p = line("Current Price (P)", k["current_price"], "num2", k.get("price_source"), name="price")
        if fw.get("available", True):
            r_e = line("Forward EPS (E)", fw["forward_eps"], "num2", fw.get("source"))
            r_fpe = line("P/E ratio", f"={V}{r_p}/{V}{r_e}", "num2")
            r_fg = line("Projected EPS growth rate (g)", fw["eps_growth"], "pct2", fw.get("source"))
            r_re = line("Implied required return on equity (Re) = 1 / forward P/E + g", f"=(1/{V}{r_fpe})+{V}{r_fg}", "pct2")
            r_bf = line("Forward (Bf)", f"=({V}{r_re}-{V}{r_rf})/{V}{r_ierp}", "num2", name="beta_forward")
        else:
            r_bf = line("Forward (Bf)", "unavailable", None, fw.get("reason", "no consensus estimate could be cited"),
                        name="beta_forward")
        tk = c0["ticker"]
        hist_val = (f"='{TITLES['Beta']}'!$B${self.beta_rows[tk]}" if self.beta and tk in self.beta_rows
                    else k["historical_beta"]["value"])
        r_bh = line("Historical (Bh), 5-year monthly vs the S&P 500", hist_val, "num3",
                    k["historical_beta"].get("source"), name="beta_historical")
        r_bc_slot = line("Comparable Beta (mean of relevered peers)")
        # peer table, J:Q, beside the beta block (GD V4)
        PJ = 10
        heads = ("Company", "Market beta", "D/E Ratio", "Tax Rate", "bU = bL / (1+(1-t)D/E)",
                 "bL = bU (1+(1-t)D/E)", "Source", "Why this peer", "Weight")
        # v1.9 (rule 0.2b, Sravan Dec 8 2026): each peer beta is judged. A relevered beta more than 0.3 from the
        # peer median gets half weight unless the peer carries its own `weight` (with `weight_reason`).
        peer_auto = k.get("peer_weights", "auto") == "auto"
        hdr = beta_top - 1
        for j, h in enumerate(heads):
            self.put(key, hdr, PJ + j, h, bold=True)
        co = k["company_capital_structure"]
        n_peers = len(k["comparable_peers"])
        co_row = hdr + 1 + n_peers + 1
        J, Kc, Lc, M, N, O = (L(PJ + i) for i in range(6))
        peer_rows = []
        for i, pr in enumerate(k["comparable_peers"]):
            r = hdr + 1 + i
            peer_rows.append(r)
            self.put(key, r, PJ, pr["ticker"])
            if self.beta and pr["ticker"] in self.beta_rows:
                self.put(key, r, PJ + 1, f"='{TITLES['Beta']}'!$B${self.beta_rows[pr['ticker']]}", fmt="num3")
            else:
                self.put(key, r, PJ + 1, pr["levered_beta"], fmt="num2", fill=YELLOW)
            self.put(key, r, PJ + 2, pr["debt_to_equity"], fmt="num2", fill=YELLOW)
            self.put(key, r, PJ + 3, pr["tax_rate"], fmt="pct", fill=YELLOW)
            self.put(key, r, PJ + 4, f"={Kc}{r}/(1+(1-{M}{r})*{Lc}{r})", fmt="num3")
            self.put(key, r, PJ + 5, f"={N}{r}*(1+(1-${M}${co_row})*${Lc}${co_row})", fmt="num3")
            self.put(key, r, PJ + 6, pr.get("source", ""))
            if pr.get("reason") or pr.get("weight_reason"):
                self.put(key, r, PJ + 7, " ".join(x for x in (pr.get("reason"), pr.get("weight_reason") and
                                                               f"Weight: {pr['weight_reason']}") if x))
            rng = f"${O}${hdr + 1}:${O}${hdr + n_peers}"
            if isinstance(pr.get("weight"), (int, float)) and not isinstance(pr.get("weight"), bool):
                self.put(key, r, PJ + 8, pr["weight"], fmt="num2", fill=YELLOW)
            elif peer_auto and n_peers >= 3:
                self.put(key, r, PJ + 8, f"=IF(ABS({O}{r}-MEDIAN({rng}))>0.3,0.5,1)", fmt="num2")
            else:
                self.put(key, r, PJ + 8, 1, fmt="num2")
        Wc = L(PJ + 8)
        self.put(key, co_row - 1, PJ + 4, "Relevered average", bold=True)
        self.put(key, co_row - 1, PJ + 5,
                 f"=SUMPRODUCT({O}{peer_rows[0]}:{O}{peer_rows[-1]},{Wc}{peer_rows[0]}:{Wc}{peer_rows[-1]})"
                 f"/SUM({Wc}{peer_rows[0]}:{Wc}{peer_rows[-1]})", fmt="num3", bold=True)
        self.put(key, co_row, PJ, f"{tk} (company)", bold=True)
        self.put(key, co_row, PJ + 2, co["debt_to_equity"], fmt="num2", fill=YELLOW)
        self.put(key, co_row, PJ + 3, co["tax_rate"], fmt="pct", fill=YELLOW)
        self.put(key, co_row, PJ + 6, co.get("source", ""))
        self.put(key, r_bc_slot, VC, f"={O}{co_row - 1}", fmt="num3")
        R["beta_comparable"] = r_bc_slot
        state["r"] = max(state["r"], co_row + 1) + 1
        line("Cost of Equity", section=True)
        erp_lbl = "Historic equity risk premium"
        r_erp = line(erp_lbl, k["erp"], "pct2", k.get("erp_source"), name="erp")
        auto = k["weights"] == "auto"
        w = {"forward": None, "comparable": None, "historical": None} if auto else k["weights"]
        if fw.get("available", True):
            r1 = line("Using Forward Beta", f"={V}{r_rf}+{V}{r_bf}*{V}{r_erp}", "pct2", weight=w["forward"],
                      name="ke_forward")
        else:
            r1 = line("Using Forward Beta (unavailable)", 0, "pct2", weight=0, name="ke_forward")
        line("Using Comparable Beta", f"={V}{r_rf}+{V}{r_bc_slot}*{V}{r_erp}", "pct2", weight=w["comparable"],
             name="ke_comparable")
        r3 = line("Using Historic Beta", f"={V}{r_rf}+{V}{r_bh}*{V}{r_erp}", "pct2", weight=w["historical"],
                  name="ke_historical")
        line("Weighted COE", f"=SUMPRODUCT({V}{r1}:{V}{r3},{L(WC)}{r1}:{L(WC)}{r3})/SUM({L(WC)}{r1}:{L(WC)}{r3})",
             "pct2", name="Ke", bold=True)
        state["r"] += 1
        line("Market COE (beta = 1), reference", f"={V}{r_rf}+{V}{r_erp}", "pct2")
        rw = line("Weights reason")
        if auto:
            r2 = r1 + 1
            rm = line("Median of the estimates (rule 0.2)", None, "pct2")
            fwout = (f"OR({V}{r_fg}>0.15,{V}{r1}=0)" if fw.get("available", True) else "TRUE")
            Fv, Cv, Hv = f"{V}{r1}", f"{V}{r2}", f"{V}{r3}"
            self.put(key, rm, VC, f"=IF({fwout},AVERAGE({Cv},{Hv}),MEDIAN({Fv},{Cv},{Hv}))", fmt="pct2")
            M = f"{V}{rm}"
            # v1.9 (rule 0.2b, Sravan Dec 8 2026): the beta that fits the company leads. `lead: historical` for a
            # stable, mature business; `lead: comparable` when the business or its debt has changed or the history
            # is short; the forward estimate is a cross-check (it is backed out of today's price). No estimate goes
            # to zero for distance alone: beyond 2 points from the median it keeps OUT_W of its weight.
            lead = str(k.get("lead", "")).lower()
            base = ({r1: LEAD_W[2], r2: LEAD_W[1], r3: LEAD_W[0]} if lead == "historical" else
                    {r1: LEAD_W[2], r2: LEAD_W[0], r3: LEAD_W[1]} if lead == "comparable" else {r1: 1, r2: 1, r3: 1})
            raw = {r1: f"IF({fwout},0,{base[r1]}*IF(ABS({Fv}-{M})<=0.02,1,{OUT_W}))",
                   r2: f"{base[r2]}*IF(ABS({Cv}-{M})<=0.02,1,{OUT_W})",
                   r3: f"{base[r3]}*IF(ABS({Hv}-{M})<=0.02,1,{OUT_W})"}
            n = "(" + "+".join(raw.values()) + ")"
            for r in (r1, r2, r3):
                self.put(key, r, WC, f"={raw[r]}/{n}", fmt="pct")
            lead_txt = {"historical": "the company's own past beta leads (stable, mature business)",
                        "comparable": "the sector beta leads (business or debt changed, or a short history)"}.get(
                            lead, "equal weights (no lead set)")
            reason = k.get("weights_reason") or ""
            self.put(key, rw, VC, (reason + " " if reason and "auto" not in reason.lower() else "") +
                     f"Rule 0.2b: {lead_txt}"
                     + (f", {LEAD_W[0]:.0%} / {LEAD_W[1]:.0%} / forward cross-check {LEAD_W[2]:.0%}" if lead in
                        ("historical", "comparable") else "")
                     + (f": {k['lead_reason']}" if k.get("lead_reason") else "")
                     + ". An estimate more than 2 points from the median keeps half its weight; the forward "
                     "estimate is left out when its EPS growth is above 15%")
        else:
            self.put(key, rw, VC, k.get("weights_reason", ""))
        # v1.10 (rule 0.2c, Sravan Dec 8 2026): the main value keeps the historical premium (the professor's AAPL
        # model and Sravan's GD V4); the same model at today's implied premium is shown beside what analysts use.
        et = k.get("erp_today") or {}
        if isinstance(et.get("value"), (int, float)) and not isinstance(et.get("value"), bool):
            state["r"] += 1
            line("At today's market premium (reference)", section=True)
            r_et = line(f"Implied equity risk premium today (as of {et.get('asof', '?')})", et["value"], "pct2",
                        et.get("source"), name="erp_today")
            line("Cost of equity at today's premium (same betas and weights)",
                 f"={V}{r_rf}+({V}{R['Ke']}-{V}{r_rf})*{V}{r_et}/{V}{r_erp}", "pct2", name="ke_today", bold=True)
            line("Value per share at today's premium", None, None, name="vps_today", bold=True)
            line("12-month value per share at today's premium", None, None, name="tgt_today", bold=True)
        ar = k.get("analyst_range") or {}
        if all(isinstance(ar.get(x), (int, float)) for x in ("low", "high")):
            line("Cost of equity analysts use (low)", ar["low"], "pct2", ar.get("source"), name="analyst_low")
            line("Cost of equity analysts use (high)", ar["high"], "pct2",
                 f"{ar.get('who', '')}, as of {ar.get('asof', '?')}", name="analyst_high")
        for col, wd in (("A", 2), ("B", 4), ("C", 42), ("D", 12), ("E", 9), ("F", 30), ("G", 3), ("H", 3),
                        ("I", 3), ("J", 16), ("K", 11), ("L", 10), ("M", 10), ("N", 14), ("O", 14), ("P", 18),
                        ("Q", 44)):
            ws.column_dimensions[col].width = wd

    # ---------- DCF ----------
    def write_dcf(self):
        """The DCF in the layout of GD V4 and FedEx final: key figures top left, share counts in G:I, then the
        current valuation and the 12-month target, each with its Ke x g sensitivity grid. Every figure the checker
        reads sits in column B. The terminal-year bridge (rule 0.15) follows at the bottom."""
        d, key, R = self.m["dcf"], "DCF", self.rows["DCF"]
        c0, e = self.m["company"], self.m["equity"]
        ws = self.ws[key]
        self.put(key, 1, 1, f"{c0['name']} — FCFE DCF", font=TITLE)
        eq_last = f"='{TITLES['Eq']}'!{L(self.last_h)}{self.rows['Eq']['Share count']}"
        cur = e.get("current_share_count")
        # share counts and dates, G:I (as in GD V4)
        self.put(key, 2, 7, "Share count in millions", bold=True)
        R["Valuation date"], R["Valuation date + 1 year"] = 7, 4   # B7 holds the date; G4 the date + 1 year
        self.put(key, 3, 7, "=B7", fmt="date")
        self.put(key, 3, 8, "Today")
        self.put(key, 3, 9, cur["value"] if cur else eq_last, fmt="num3", fill=YELLOW if cur else None)
        if cur:
            self.put(key, 3, 10, f"{cur.get('reason', '')} ({cur.get('source', '')})")
        self.put(key, 4, 7, "=G3+365", fmt="date")
        self.put(key, 4, 8, "One year")
        self.put(key, 4, 9, f"='{TITLES['Eq']}'!{L(self.fcols[0])}{self.rows['Eq']['Share count']}", fmt="num3")
        # key figures, A:B
        top = [("Cost of equity", "Cost of Equity", f"=Ke!${L(KE_VALUE)}${self.rows['Ke']['Ke']}", "pct2"),
               ("Shares, current (millions)", "Number of Shares (millions)", "=I3", "num3"),
               ("Shares, one year out (millions)", "Shares, one year out (millions)", "=I4", "num3"),
               ("Current price", "Actual Price", f"=Ke!${L(KE_VALUE)}${self.rows['Ke']['price']}", "num2"),
               ("Valuation date", "Valuation Date", dt.date.fromisoformat(str(c0["valuation_date"])), "date"),
               ("Value per share", "Model Valuation", None, "num2"),
               ("12-month target", "Model 12 Month Price Target", None, "num2"),
               ("Terminal growth rate", "Terminal Growth Rate", d["terminal_growth"], "pct2"),
               ("TV share", "Terminal value share of total PV", None, "pct")]
        for i, (k, lab, val, fmt) in enumerate(top):
            r = 3 + i
            R[k] = r
            self.put(key, r, 1, lab, bold=k in ("Value per share", "12-month target"))
            if val is not None:
                self.put(key, r, 2, val, fmt=fmt, fill=YELLOW if not str(val).startswith("=") else None)
        self.put(key, R["Terminal growth rate"], 3, d.get("terminal_growth_reason", ""))
        ke, g = f"$B${R['Cost of equity']}", f"$B${R['Terminal growth rate']}"
        cols = [L(c) for c in range(3, 3 + self.nf)]
        mm, dd = (int(x) for x in c0["fiscal_year_end"].split("-"))

        # the terminal-year bridge sits at the bottom; its rows are fixed first because both blocks use them
        policy = d.get("terminal_policy", "constant_leverage")
        if policy not in ("constant_leverage", "flat_debt", "as_is"):
            raise ModelError("dcf.terminal_policy must be constant_leverage, flat_debt or as_is")
        debt = [self.rows["BS"][ln["name"]] for ln in self.m["balance_sheet"]["lines"] if ln.get("debt")]
        if policy != "as_is" and not debt:
            raise ModelError("terminal_policy needs the balance-sheet debt lines flagged `debt: true`")
        last_f, prev_f = L(self.fcols[-1]), L(self.fcols[-2])
        bsn, final = f"'{TITLES['BS']}'!", self.fcst[-1]
        sum_debt = (lambda col: "+".join(f"{bsn}{col}{r}" for r in debt)) if debt else (lambda col: "0")
        blk1, blk2 = 13, 37
        t0 = blk2 + 24
        rows = [("tb_fcfe", f"FCFE, {final}", f"='{TITLES['CF']}'!{last_f}{self.rows['CF']['FCFE']}"),
                ("tb_nb", f"Net borrowing in {final}", f"=({sum_debt(last_f)})-({sum_debt(prev_f)})"),
                ("tb_base", "FCFE before net borrowing" if policy != "as_is" else "FCFE carried into the terminal year",
                 None),
                ("tb_debt", f"Debt at the end of {final}", f"={sum_debt(last_f)}"),
                ("tb_lev", "Terminal borrowing: debt grows at g (1 = yes, 0 = no)", 1 if policy == "constant_leverage"
                 else 0),
                ("tb_tnb", "Terminal-year net borrowing", None)]
        # terminal FCFE from a cited return on new equity (Sravan, Dec 6 2026): normalised net income less the
        # equity reinvestment that terminal growth needs, g / ROE. The cash-flow bridge above stays for reference.
        roe = d.get("terminal_return_on_equity")
        roe_on = isinstance(roe, dict) and isinstance(roe.get("value"), (int, float))
        if roe_on:
            ni_name = self.m["income_statement"]["net_income_line"]
            rows += [("tb_ref", "Reference: cash-flow terminal FCFE (bridge above, grown at g)", None),
                     ("tb_ni", f"Net income, {final}", f"='{TITLES['IS']}'!{last_f}{self.rows['IS'][ni_name]}"),
                     ("tb_roe", "Return on new equity in the terminal period (cited)", None),
                     ("tb_rr", "Equity reinvestment rate = g / return on new equity", None)]
        rows.append(("tb_tfcfe", "Terminal-year FCFE (year after the forecast)"
                     + (": net income x (1+g) x (1 - reinvestment rate)" if roe_on else ""), None))
        self.put(key, t0, 1, f"Terminal-year bridge (rule 0.15, policy: {policy.replace('_', ' ')})", bold=True)
        self.put(key, t0 + 1, 1, d.get("terminal_policy_reason", ""), font=Font(italic=True))
        for i, (k, lab, f) in enumerate(rows):
            R[k] = t0 + 2 + i
            self.put(key, R[k], 1, lab, bold=k == "tb_tfcfe")
            if f is not None:
                self.put(key, R[k], 2, f, fmt="num", font=BLACK if isinstance(f, int) else None)
        self.put(key, R["tb_base"], 2, f"=B{R['tb_fcfe']}-B{R['tb_nb']}" if policy != "as_is"
                 else f"=B{R['tb_fcfe']}", fmt="num")
        self.put(key, R["tb_tnb"], 2, f"=B{R['tb_debt']}*{g}*B{R['tb_lev']}", fmt="num")
        if roe_on:
            self.put(key, R["tb_ref"], 2, f"=B{R['tb_base']}*(1+{g})+B{R['tb_tnb']}", fmt="num")
            self.put(key, R["tb_roe"], 2, roe["value"], fmt="pct", fill=YELLOW)
            self.put(key, R["tb_roe"], 3, f"{roe.get('reason', '')} ({roe.get('source', '')})")
            self.put(key, R["tb_rr"], 2, f"={g}/B{R['tb_roe']}", fmt="pct")
            self.put(key, R["tb_tfcfe"], 2, f"=B{R['tb_ni']}*(1+{g})*(1-B{R['tb_rr']})", fmt="num", bold=True)
        else:
            self.put(key, R["tb_tfcfe"], 2, f"=B{R['tb_base']}*(1+{g})+B{R['tb_tnb']}", fmt="num", bold=True)
        cap = [ln["name"] for ln in self.m.get("schedules", {}).get("lines", []) if ln.get("role") == "capex"]
        dep = [ln["name"] for ln in self.m.get("schedules", {}).get("lines", []) if ln.get("role") == "depreciation"]
        if cap and dep:
            R["tb_reinvest"] = R["tb_tfcfe"] + 1
            self.put(key, R["tb_reinvest"], 1, f"Capex / depreciation, {final} (reinvestment check)")
            self.put(key, R["tb_reinvest"], 2, f"='{TITLES['Sch']}'!{last_f}{self.rows['Sch'][cap[0]]}/"
                                               f"'{TITLES['Sch']}'!{last_f}{self.rows['Sch'][dep[0]]}", fmt="num2")
        tb = f"$B${R['tb_tfcfe']}"
        # v1.5 (Sravan, Dec 7 2026, replaces rule 0.19): non-operating assets (a stake such as Amazon's in Anthropic,
        # excess cash) are Claude's call on each run, each with a cited value and a reason, on their own lines so the
        # reader sees the value with and without them. Only items with include: true are added.
        noa = [x for x in (d.get("non_operating_assets") or []) if isinstance(x, dict)]
        noa_term = ""
        if noa:
            r0 = max(v for k, v in R.items() if isinstance(v, int) and str(k).startswith("tb_")) + 2
            self.put(key, r0, 1, "Non-operating assets (Claude's call each run; value in $ millions, added at "
                                 "today's value)", bold=True)
            for i, x in enumerate(noa):
                r = r0 + 1 + i
                self.put(key, r, 1, f"{x.get('name', '')}{'' if x.get('include') else ' (shown, not added)'}")
                self.put(key, r, 2, x.get("value_musd"), fmt="num", fill=YELLOW)
                self.put(key, r, 3, f"{x.get('reason', '')} ({x.get('source', '')})")
            R["noa_total"] = r0 + 1 + len(noa)
            inc = [f"B{r0 + 1 + i}" for i, x in enumerate(noa) if x.get("include")]
            self.put(key, R["noa_total"], 1, "Non-operating assets added to the value", bold=True)
            self.put(key, R["noa_total"], 2, "=" + ("+".join(inc) if inc else "0"), fmt="num", bold=True)
            noa_term = f"+$B${R['noa_total']}"

        def block(top, title, date_cell, shares_cell, twelve_month):
            self.put(key, top, 1, title, bold=True)
            r_date, r_t, r_f, r_w, r_pv = top + 1, top + 2, top + 3, top + 4, top + 5
            for lab, r in (("Fiscal year end", r_date), ("Time period (years)", r_t), ("Nominal FCFE", r_f),
                           ("FCFE counted (first period partial)", r_w), ("PV FCFE", r_pv)):
                self.put(key, r, 1, lab)
            for i, (c, y) in enumerate(zip(cols, self.fcst)):
                year = int(re.match(r"\d{4}", y).group(0))
                ci = ord(c) - 64
                self.put(key, r_date, ci, f"=DATE({year},{mm},{dd})", fmt="date")
                self.put(key, r_t, ci, f"=MAX(({c}{r_date}-{date_cell})/365,0)", fmt="num3")
                self.put(key, r_f, ci, f"='{TITLES['CF']}'!{L(self.fcols[i])}{self.rows['CF']['FCFE']}", fmt="num")
                if twelve_month:
                    w = "0" if i == 0 else (f"{c}{r_f}*{c}{r_t}" if i == 1 else f"{c}{r_f}")
                else:
                    w = f"{c}{r_f}*{c}{r_t}" if i == 0 else f"{c}{r_f}"
                self.put(key, r_w, ci, "=" + w, fmt="num")
                self.put(key, r_pv, ci, f"={c}{r_w}/((1+{ke})^{c}{r_t})", fmt="num")
            last = cols[-1]
            r_tv, r_pvtv, r_tot, r_vps, r_share = top + 7, top + 8, top + 9, top + 10, top + 11
            self.put(key, r_tv, 1, f"Terminal Value in {final} (Gordon growth on the terminal-year FCFE)")
            self.put(key, r_tv, 2, f"={tb}/({ke}-{g})", fmt="num")
            self.put(key, r_pvtv, 1, "PV of Terminal Value")
            self.put(key, r_pvtv, 2, f"=B{r_tv}/(1+{ke})^{last}{r_t}", fmt="num")
            self.put(key, r_tot, 1, "Total PV")
            self.put(key, r_tot, 2, f"=SUM({cols[0]}{r_pv}:{last}{r_pv})+B{r_pvtv}{noa_term}", fmt="num")
            self.put(key, r_vps, 1, "Valuation per Share ($)", bold=True)
            self.put(key, r_vps, 2, f"=B{r_tot}/{shares_cell}", fmt="num2", bold=True)
            self.put(key, r_share, 1, "Terminal value share of total PV")
            self.put(key, r_share, 2, f"=B{r_pvtv}/B{r_tot}", fmt="pct")
            if not twelve_month:            # v1.5: rows the checker reads for the reverse DCF
                R["cv_t"], R["cv_w"] = r_t, r_w
                kR_ = self.rows["Ke"]
                if "vps_today" in kR_:      # v1.10: the same cash flows discounted at today's-premium Ke
                    D_ = f"'{TITLES['DCF']}'!"
                    kt = f"${L(KE_VALUE)}${kR_['ke_today']}"
                    gq = D_ + g
                    tfq = (f"{D_}$B${R['tb_ni']}*(1+{gq})*(1-{gq}/{D_}$B${R['tb_roe']})" if roe_on else
                           f"{D_}$B${R['tb_base']}*(1+{gq})+{D_}$B${R['tb_debt']}*{gq}*{D_}$B${R['tb_lev']}")
                    noa_q = f"+{D_}$B${R['noa_total']}" if noa_term else ""
                    self.put("Ke", kR_["vps_today"], KE_VALUE,
                             f"=IF({kt}<={gq},\"n/a\",(SUMPRODUCT({D_}${cols[0]}${r_w}:${last}${r_w}/(1+{kt})^"
                             f"{D_}${cols[0]}${r_t}:${last}${r_t})+({tfq})/({kt}-{gq})/(1+{kt})^{D_}${last}${r_t}"
                             f"{noa_q})/{D_}{shares_cell})", fmt="num2", bold=True)
            elif "tgt_today" in self.rows["Ke"]:
                # v1.14 (Sravan, Dec 8 2026: "show a range and rate on it"): the 12-month value at today's premium,
                # the same 12-month block discounted at the today's-premium cost of equity; the top of the range.
                kR_ = self.rows["Ke"]
                D_ = f"'{TITLES['DCF']}'!"
                kt = f"${L(KE_VALUE)}${kR_['ke_today']}"
                gq = D_ + g
                tfq = (f"{D_}$B${R['tb_ni']}*(1+{gq})*(1-{gq}/{D_}$B${R['tb_roe']})" if roe_on else
                       f"{D_}$B${R['tb_base']}*(1+{gq})+{D_}$B${R['tb_debt']}*{gq}*{D_}$B${R['tb_lev']}")
                noa_q = f"+{D_}$B${R['noa_total']}" if noa_term else ""
                self.put("Ke", kR_["tgt_today"], KE_VALUE,
                         f"=IF({kt}<={gq},\"n/a\",(SUMPRODUCT({D_}${cols[0]}${r_w}:${last}${r_w}/(1+{kt})^"
                         f"{D_}${cols[0]}${r_t}:${last}${r_t})+({tfq})/({kt}-{gq})/(1+{kt})^{D_}${last}${r_t}"
                         f"{noa_q})/{D_}{shares_cell})", fmt="num2", bold=True)
            # sensitivity (GD V4): Ke rows and g columns, both +-0.5% steps; the bridge is recomputed at each g
            top_s = top + 13
            self.put(key, top_s, 1, "Sensitivity: value per share (rows = cost of equity, columns = terminal growth)")
            self.put(key, top_s, 6, "Terminal Growth Rate", bold=True)
            self.put(key, top_s + 1, 2, f"=B{r_vps}", fmt="num2", bold=True)
            for j in range(7):
                self.put(key, top_s + 1, 3 + j, f"={g}+{(j - 3) * 0.005}", fmt="pct2", bold=True)
            self.put(key, top_s + 5, 1, "Cost of Equity (Ke)", bold=True)
            base, dbt, lev = f"$B${R['tb_base']}", f"$B${R['tb_debt']}", f"$B${R['tb_lev']}"
            for i_ in range(7):
                r = top_s + 2 + i_
                self.put(key, r, 2, f"={ke}+{(i_ - 3) * 0.005}", fmt="pct2", bold=True)
                for j in range(7):
                    gc = f"{L(3 + j)}${top_s + 1}"
                    kr = f"$B{r}"
                    tf = (f"$B${R['tb_ni']}*(1+{gc})*(1-{gc}/$B${R['tb_roe']})" if roe_on
                          else f"{base}*(1+{gc})+{dbt}*{gc}*{lev}")
                    f = (f"=IF({kr}<={gc},\"n/a\",(SUMPRODUCT(${cols[0]}${r_w}:${last}${r_w}/(1+{kr})^${cols[0]}${r_t}:"
                         f"${last}${r_t})+({tf})/({kr}-{gc})/(1+{kr})^${last}${r_t}{noa_term})"
                         f"/{shares_cell})")
                    self.put(key, r, 3 + j, f, fmt="num2")
            return r_vps, r_share

        vps, tvs = block(blk1, "Model Current Valuation with Sensitivity of Ke", "$B$7", "$B$4", False)
        vps12, _ = block(blk2, "Model 12 Month Price Target with Sensitivity of Ke", "$G$4", "$B$5", True)
        self.put(key, R["Value per share"], 2, f"=B{vps}", fmt="num2", bold=True)
        self.put(key, R["12-month target"], 2, f"=B{vps12}", fmt="num2", bold=True)
        self.put(key, R["TV share"], 2, f"=B{tvs}", fmt="pct")
        ws.column_dimensions["A"].width = 46
        ws.column_dimensions["B"].width = 13
        for c in "CDEFGHI":
            ws.column_dimensions[c].width = 12

    # ---------- cover ----------
    def layout_cover(self):
        """One Cover row per switch label; drivers that share a label move together (one switch per segment)."""
        self.cover_switch_row, self.switch_label_row = {}, {}
        r = SW_FIRST_ROW
        for sk, name, short in self.switches:
            if short not in self.switch_label_row:
                self.switch_label_row[short] = r
                r += 1
            self.cover_switch_row[(sk, name)] = self.switch_label_row[short]

    def write_cover(self):
        """The Cover in the layout of GD V4 and FedEx final: logo and banner, dashboard in D:E, switchboard in H:I."""
        c0, key = self.m["company"], "Cover"
        cv, dR, kR = self.m.get("cover", {}), self.rows["DCF"], self.rows["Ke"]
        ws, pal = self.ws[key], self.palette
        LC, VC, V = COVER_LABEL, COVER_VALUE, L(COVER_VALUE)
        self.cover_banner(c0)
        info = [("Valuation Date:", f"=DCF!B{dR['Valuation date']}", "date"),
                ("Company Name:", c0["name"], None),
                ("Sector:", c0.get("sector", ""), None),
                ("Industry:", c0.get("industry", ""), None),
                ("Fiscal Year End:", c0["fiscal_year_end"], None),
                ("Units:", c0["units"], None),
                ("Rating:", None, None),
                ("", None, None),
                ("Current Price", f"=Ke!${L(KE_VALUE)}${kR['price']}", "num2"),
                ("Valuation Price", f"=DCF!B{dR['Value per share']}", "num2"),
                ("12-month Valuation Price", f"=DCF!B{dR['12-month target']}", "num2"),
                ("Valuation Appreciation", None, "pct"),
                ("12-mo Valuation Appreciation", None, "pct"),
                ("Indicated Annual Dividend", cv.get("indicated_annual_dividend"), "num2"),
                ("Dividend Yield", cv.get("dividend_yield", 0), "pct2"),
                ("Total Valuation Appreciation", None, "pct"),
                ("Cost of Equity", f"=Ke!${L(KE_VALUE)}${kR['Ke']}", "pct2")]
        # v1.14 (Sravan, Dec 8 2026): the value is a range, from the historical 6.5% premium (the rows above) to
        # today's implied premium (the rows below), and the rating reads both ends.
        ranged = "tgt_today" in kR
        if ranged:
            kv = f"=Ke!${L(KE_VALUE)}$"
            info += [("", None, None),
                     ("At today's market premium", None, None),
                     ("Valuation Price (today's premium)", f"{kv}{kR['vps_today']}", "num2"),
                     ("12-month Valuation Price (today's premium)", f"{kv}{kR['tgt_today']}", "num2"),
                     ("Total Valuation Appreciation (today's premium)", None, "pct"),
                     ("Cost of Equity (today's premium)", f"{kv}{kR['ke_today']}", "pct2"),
                     ("Value range", None, None)]
        top = 12
        house_style.bar(ws, top - 1, LC, VC, pal.primary)
        ws.cell(top - 1, LC).value = "Valuation Summary"
        R = {}
        for i, it in enumerate(info):
            r = top + i
            R[it[0]] = r
            if it[0]:
                self.put(key, r, LC, it[0], bold=it[0] in ("Rating:", "Valuation Price", "12-month Valuation Price"))
            if it[1] is not None:
                self.put(key, r, VC, it[1], fmt=it[2],
                         fill=YELLOW if isinstance(it[1], (int, float)) else None)
                ws.cell(r, VC).alignment = Alignment(horizontal="left" if it[2] is None else "right")
        self.rows["Cover"]["Rating"] = R["Rating:"]
        if "Dividend Yield" in R:
            self.rows["Cover"]["Dividend Yield"] = R["Dividend Yield"]
        if cv.get("indicated_annual_dividend") is not None:        # live: moves with the price
            self.put(key, R["Dividend Yield"], VC,
                     f"={V}{R['Indicated Annual Dividend']}/{V}{R['Current Price']}", fmt="pct2")
            if cv.get("dividend_source"):
                ws.cell(R["Indicated Annual Dividend"], VC).comment = Comment(str(cv["dividend_source"]), "model")
        self.put(key, R["Valuation Appreciation"], VC, f"={V}{R['Valuation Price']}/{V}{R['Current Price']}-1",
                 fmt="pct")
        self.put(key, R["12-mo Valuation Appreciation"], VC,
                 f"={V}{R['12-month Valuation Price']}/{V}{R['Current Price']}-1", fmt="pct")
        self.put(key, R["Total Valuation Appreciation"], VC,
                 f"={V}{R['12-mo Valuation Appreciation']}+{V}{R['Dividend Yield']}", fmt="pct")
        words = list(cv.get("rating_words") or RATING_WORDS)
        buy, sell = words[0], words[1]
        mid = words[2] if len(words) > 2 else RANGE_WORD
        main_test = f"{V}{R['Total Valuation Appreciation']}>={V}{R['Cost of Equity']}"
        if ranged:
            t12, tta, tke = (R["12-month Valuation Price (today's premium)"],
                             R["Total Valuation Appreciation (today's premium)"], R["Cost of Equity (today's premium)"])
            self.put(key, tta, VC, f"=IF(ISNUMBER({V}{t12}),{V}{t12}/{V}{R['Current Price']}-1+"
                                   f"{V}{R['Dividend Yield']},\"n/a\")", fmt="pct")
            lo, hi = f"{V}{R['12-month Valuation Price']}", f"{V}{t12}"
            self.put(key, R["Value range"], VC,
                     f"=IF(ISNUMBER({hi}),TEXT(MIN({lo},{hi}),\"#,##0.00\")&\" to \"&TEXT(MAX({lo},{hi}),"
                     f"\"#,##0.00\"),TEXT({lo},\"#,##0.00\"))")
            ws.cell(R["Value range"], VC).alignment = Alignment(horizontal="right")
            ws.cell(R["At today's market premium"], LC).font = Font(bold=True)
            # BUY: the stock clears its hurdle even at the 6.5% premium. DO NOT BUY: it fails even at today's
            # premium. Between the two the price sits inside the value range.
            self.put(key, R["Rating:"], VC,
                     f"=IF(NOT(ISNUMBER({V}{tta})),IF({main_test},\"{buy}\",\"{sell}\"),"
                     f"IF({V}{tta}>={V}{tke},IF({main_test},\"{buy}\",\"{mid}\"),"
                     f"IF({main_test},\"{RANGE_WORD_MAIN}\",\"{sell}\")))", bold=True)
        else:
            self.put(key, R["Rating:"], VC, f"=IF({main_test},\"{buy}\",\"{sell}\")", bold=True)
        rating = ws.cell(R["Rating:"], VC)
        rating.alignment = Alignment(horizontal="right")
        for r in R.values():
            if ws.cell(r, LC).value or ws.cell(r, VC).value is not None:
                for c in (LC, VC):
                    ws.cell(r, c).border = house_style.Border(bottom=house_style.HAIR)
        for lab in ("Valuation Price", "12-month Valuation Price", "Rating:"):
            ws.cell(R[lab], VC).fill = house_style.fill(pal.section)
        # rating rule and rationale under the dashboard
        rr = top + len(info) + 1
        rule = (f"Rating rule: {buy} if total valuation appreciation >= cost of equity at both ends of the value "
                f"range (6.5% premium and today's premium); {sell} if it falls short at both; {mid} when only "
                f"today's premium clears it."
                if ranged else
                f"Rating rule: {buy} if total valuation appreciation >= cost of equity, otherwise {sell}.")
        self.put(key, rr, LC, rule, font=Font(italic=True, color="595959"))
        house_style.bar(ws, rr + 2, LC, SW_COL, pal.primary)
        ws.cell(rr + 2, LC).value = "Investment Rationale"
        ws.merge_cells(start_row=rr + 3, start_column=LC, end_row=rr + 6, end_column=SW_COL)
        rat = ws.cell(rr + 3, LC, cv.get("rating_rationale", ""))
        rat.alignment = Alignment(wrap_text=True, vertical="top")
        # switchboard
        house_style.bar(ws, top - 1, SW_LABEL, SW_COL, pal.primary)
        ws.cell(top - 1, SW_LABEL).value = "Scenario Switchboard"
        self.put(key, top, SW_LABEL, "Revenue & Operating Drivers", bold=True)
        last = top
        for short, r in self.switch_label_row.items():
            self.put(key, r, SW_LABEL, short)
            self.put(key, r, SW_COL, 2, fill=YELLOW)
            ws.cell(r, SW_COL).alignment = Alignment(horizontal="center")
            last = max(last, r)
        kr = last + 2
        house_style.bar(ws, kr, SW_LABEL, SW_COL, pal.secondary_text)
        ws.cell(kr, SW_LABEL).value = "Scenario Key"
        for i, (lab, n) in enumerate((("Bull", 1), ("Base", 2), ("Bear", 3))):
            self.put(key, kr + 1 + i, SW_LABEL, lab)
            self.put(key, kr + 1 + i, SW_COL, n, font=BLACK)
            ws.cell(kr + 1 + i, SW_COL).alignment = Alignment(horizontal="center")
        # model checks, shown not blocking
        fr = max(rr + 8, kr + 5)
        house_style.bar(ws, fr, LC, VC, pal.secondary_text)
        ws.cell(fr, LC).value = "Model Checks (shown, not blocking)"
        cf = self.rows["CF"]
        price, val = f"{V}{R['Current Price']}", f"{V}{R['Valuation Price']}"
        flags = [("Terminal value share of PV above 75%", f"=IF(DCF!B{dR['TV share']}>0.75,\"FLAG\",\"ok\")"),
                 ("Negative FCFE in any forecast year",
                  f"=IF(COUNTIF('{TITLES['CF']}'!{L(self.fcols[0])}{cf['FCFE']}:{L(self.fcols[-1])}{cf['FCFE']},"
                  f"\"<0\")>0,\"FLAG\",\"ok\")"),
                 ("Value / price outside 0.5-2x", f"=IF(OR({val}/{price}<0.5,{val}/{price}>2),\"FLAG\",\"ok\")"),
                 ("Balance sheet balances every forecast year",
                  f"=IF(SUMPRODUCT(ABS('{TITLES['CF']}'!{L(self.fcols[0])}{cf['Balance check']}:"
                  f"{L(self.fcols[-1])}{cf['Balance check']}))<1,\"ok\",\"FAIL\")")]
        for i, (lab, f) in enumerate(flags):
            self.put(key, fr + 1 + i, LC, lab)
            self.put(key, fr + 1 + i, VC, f)
            ws.cell(fr + 1 + i, VC).alignment = Alignment(horizontal="right")
        brand = self.m.get("brand") or {}
        note = (f"Colours and logo: {brand.get('source')}." if brand.get("source") else
                "Neutral colours: no brand colours given.")
        if pal.adjusted:
            note += " Primary colour darkened so white text reads."
        self.put(key, fr + 6, LC, note, font=Font(italic=True, color="7F7F7F", size=8))
        for col, w in (("A", 2), ("B", 2), ("C", 2), ("D", 30), ("E", 30), ("F", 3), ("G", 3), ("H", 30),
                       ("I", 9)):
            ws.column_dimensions[col].width = w

    def cover_banner(self, c0):
        """Rows 1-9: the logo top left, the company name and exchange:ticker in the brand colour, a rule below."""
        key, ws, pal = "Cover", self.ws["Cover"], self.palette
        logo = house_style.find_logo(self.m.get("brand"), self.base_dir)
        img = house_style.logo_image(logo) if logo else None
        if img is not None:
            ws.add_image(img, "D2")
        self.put(key, 6, COVER_LABEL, c0["name"].upper(), font=Font(bold=True, size=20, color=pal.primary))
        exch = f"{c0.get('exchange', '')}: {c0['ticker']}" if c0.get("exchange") else c0["ticker"]
        self.put(key, 7, COVER_LABEL, f"{exch}  |  FCFE valuation model", font=Font(size=11, color="595959"))
        for c in range(COVER_LABEL, SW_COL + 1):
            ws.cell(9, c).fill = house_style.fill(pal.primary)
        ws.row_dimensions[9].height = 5
        for r in range(2, 6):
            ws.row_dimensions[r].height = 15

    def write_sources(self):
        key = "Src"
        self.put(key, 1, 1, "SOURCES", font=TITLE)
        for j, t in enumerate(("Id", "Title", "Date", "Pages", "URL")):
            self.put(key, 3, 1 + j, t, bold=True)
        for i, s in enumerate(self.m.get("sources", [])):
            for j, f in enumerate(("id", "title", "date", "pages", "url")):
                self.put(key, 4 + i, 1 + j, str(s.get(f, "")))
        self.ws[key].column_dimensions["B"].width = 60
        self.ws[key].column_dimensions["E"].width = 60

    def build_revenue_only(self, out):
        """Stop 1: the Revenue Model sheet and its switchboard, before the rest of the model exists."""
        self.layout_expr_sheet("Rev")
        self.layout_cover()
        self.write_expr_sheet("Rev")
        self.put("Cover", 1, 1, f"{self.m['company']['name']} — revenue build for approval (stop 1)",
                 font=Font(bold=True, size=14))
        self.put("Cover", SW_FIRST_ROW - 1, SW_LABEL, "Scenario switchboard (1 = bull, 2 = base, 3 = bear)",
                 bold=True)
        for short, r in self.switch_label_row.items():
            self.put("Cover", r, SW_LABEL, short)
            self.put("Cover", r, SW_COL, 2, fill=YELLOW)
        self.ws["Cover"].column_dimensions["H"].width = 32
        for key in ("DCF", "Ke", "IS", "BS", "Eq", "CF", "RCF", "Sch", "Beta"):
            if key in self.ws:
                self.wb.remove(self.ws[key])
        self.write_sources()
        house_style.apply(self)
        self.wb.save(out)

    # ---------- beta data ----------
    def layout_beta(self):
        """Rows of the Beta Data sheet: one summary row per ticker, then month-end closes and returns."""
        self.beta_rows = {}
        if not self.beta:
            return
        tickers = list(self.beta["series"])
        for i, t in enumerate(tickers):
            self.beta_rows[t] = 5 + i
        self.beta_data_top = 5 + len(tickers) + 2

    def write_beta(self):
        if not self.beta:
            return
        key, b = "Beta", self.beta
        tickers, months, idx = list(b["series"]), b["months"], b["index"]
        n = len(months)
        for t in tickers:
            self.check_len(b["series"][t], f"beta_data {t}", n)
        self.check_len(idx, "beta_data index", n)
        self.put(key, 1, 1, "BETA DATA: 60-month betas, recalculated from month-end prices", font=TITLE)
        self.put(key, 2, 1, f"Monthly price returns against the S&P 500 price index. Prices: {b.get('source', '')}. "
                            "Beta = SLOPE(stock returns, index returns).", font=Font(italic=True))
        for j, h in enumerate(("Ticker", "Beta (SLOPE)", "R-squared", "Months")):
            self.put(key, 4, 1 + j, h, bold=True)
        top = self.beta_data_top
        first, last = top + 2, top + n          # return rows (the first month has no return)
        ncol = len(tickers) + 2                   # A date, B index, then one column per ticker
        ret0 = ncol + 2                           # first return column
        idx_ret = f"${L(ret0)}${first}:${L(ret0)}${last}"
        for i, t in enumerate(tickers):
            r, rc = self.beta_rows[t], L(ret0 + 1 + i)
            rng = f"${rc}${first}:${rc}${last}"
            self.put(key, r, 1, t)
            self.put(key, r, 2, f"=SLOPE({rng},{idx_ret})", fmt="num3")
            self.put(key, r, 3, f"=RSQ({rng},{idx_ret})", fmt="num3")
            self.put(key, r, 4, f"=COUNT({rng})", fmt="num")
        heads = ["Month-end", "S&P 500"] + tickers
        for j, h in enumerate(heads):
            self.put(key, top, 1 + j, h, bold=True)
            if j:
                self.put(key, top, ret0 + j - 1, f"{h} return", bold=True)
        for i in range(n):
            r = top + 1 + i
            self.put(key, r, 1, dt.date.fromisoformat(str(months[i])), fmt="date")
            self.put(key, r, 2, idx[i], fmt="num2")
            for j, t in enumerate(tickers):
                self.put(key, r, 3 + j, b["series"][t][i], fmt="num2")
            if i:
                for j in range(len(tickers) + 1):
                    c = L(2 + j)
                    self.put(key, r, ret0 + j, f"={c}{r}/{c}{r - 1}-1", fmt="pct2")
        self.ws[key].column_dimensions["A"].width = 14
        self.ws[key].freeze_panes = f"B{top + 1}"

    def build(self, out):
        self.layout()
        self.layout_cover()
        self.layout_beta()
        self.write_beta()
        self.write_ke()          # Ke rows are needed by Eq (price growth) and DCF
        for key in self.expr_sheets:
            self.write_expr_sheet(key)
        self.write_equity()
        self.write_cash_flow()
        self.write_dcf()
        self.base_dir = os.path.dirname(os.path.abspath(out))
        self.write_cover()
        self.write_sources()
        house_style.apply(self)
        self.wb.save(out)


def key_section(key):
    return {"Rev": "revenue", "IS": "income_statement", "BS": "balance_sheet", "Sch": "schedules",
            "RCF": "cash_flow_history"}[key]


def main(argv):
    stop1 = "--stop1" in argv            # revenue sheet only, for Sravan's first review
    argv = [x for x in argv if x != "--stop1"]
    if len(argv) != 3:
        print(__doc__)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        model = yaml.safe_load(fh)
    try:
        b = Builder(model)
        b.build_revenue_only(argv[2]) if stop1 else b.build(argv[2])
    except ModelError as err:
        print(f"MODEL ERROR: {err}")
        return 1
    print(f"wrote {argv[2]}")
    return 0


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("build_workbook", lambda: main(sys.argv),
                          os.path.dirname(os.path.abspath(sys.argv[1])) if len(sys.argv) > 1 else None))
