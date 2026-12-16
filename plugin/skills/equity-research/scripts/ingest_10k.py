"""Read 10-K documents the user uploaded (SEC inline XBRL .htm) into the same folder layout pull_data.py writes.

    python scripts/ingest_10k.py OUTDIR FILE.htm [FILE.htm ...] [--ticker KO] [--price 94.85 --price-date 2026-12-03]
        [--market market_inputs.json]

This is the fallback when there is no demo pack and SEC cannot be reached. Give the latest 10-K; for five years of
history also give the 10-Ks from two and four years earlier (each 10-K has three years of income statement and cash
flow, two of balance sheet). The file must be the 10-K's main document as SEC serves it (the .htm with inline XBRL
tags): a PDF or a printed copy has no tags, and history is never typed by hand.

From each document: the income statement, balance sheet and cash flow statement (the largest table on the face of
the filing that carries each statement's key totals), each line with its XBRL concept and displayed sign; every other
table with tagged figures as readable markdown (notes_*.md, for segments, debt and the like); annual XBRL facts.
Writes OUTDIR/pull.json, statements.json, facts.json, market.json, notes_*.md and pull_report.md. Prices, the
risk-free rate, betas and peers are not in a 10-K: they are listed as missing unless --price is given.

--market (v1.4): when the sandbox cannot reach SEC, Nasdaq or FRED but Claude can read those pages with its web tools,
it writes what it read to one JSON file and this script turns it into market.json exactly as pull_data.py would
(60-month betas from month-end closes, debt-to-equity and tax rate per peer), instead of Claude building it by hand
(about 13 minutes of the AMZN run on Dec 7). Shape, every figure as read, with the page it came from:

    {"risk_free": {"value": 0.0508, "date": "2026-12-04", "url": "https://fred.stlouisfed.org/..."},
     "sp500": {"url": "...", "monthly_closes": {"2021-11-30": 4567.0, ...}},          # 61 month-ends
     "companies": {"AMZN": {"url": "...", "monthly_closes": {...}, "last_close": 254.52, "last_date": "2026-12-04",
                            "debt_musd": 58000, "shares_m": 10731, "tax_rate": 0.196, "capital_source": "..."},
                   "MSFT": {...}, ...}}                                               # the company and its peers

Prints DONE at the end. Each file takes a few seconds.
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sys
from html.parser import HTMLParser

KEYS = {   # a statement table must carry one concept from each group
    "IS": [("us-gaap:EarningsPerShareBasic", "us-gaap:EarningsPerShareDiluted", "us-gaap:EarningsPerShareBasicAndDiluted"),
           ("us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic")],
    "BS": [("us-gaap:Assets",), ("us-gaap:LiabilitiesAndStockholdersEquity",)],
    "CF": [("us-gaap:NetCashProvidedByUsedInOperatingActivities",
            "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
           ("us-gaap:NetCashProvidedByUsedInInvestingActivities",
            "us-gaap:NetCashProvidedByUsedInInvestingActivitiesContinuingOperations")],
}
NAMES = {"IS": "Consolidated Statements of Income", "BS": "Consolidated Balance Sheets",
         "CF": "Consolidated Statements of Cash Flows"}
DEI = ("dei:DocumentType", "dei:DocumentPeriodEndDate", "dei:DocumentFiscalYearFocus", "dei:EntityRegistrantName",
       "dei:EntityCentralIndexKey", "dei:TradingSymbol", "dei:CurrentFiscalYearEndDate", "dei:SecurityExchangeName")


class Doc(HTMLParser):
    """Tables as rows of cells; each cell has its text and the inline XBRL facts inside it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.dei, self.cover_shares = [], {}, []
        self.table = self.row = self.cell = None
        self.fact = None            # the numeric fact being read
        self.nonnum = None          # a dei text fact being read
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.table = []
        elif tag == "tr" and self.table is not None and self.depth == 1:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            span = re.sub(r"\D", "", a.get("colspan") or "1") or "1"
            self.cell = {"text": "", "facts": [], "span": int(span)}
        elif tag == "ix:nonfraction":
            self.fact = {"name": a.get("name"), "ctx": a.get("contextref"), "unit": a.get("unitref", ""),
                         "scale": int(a.get("scale") or 0), "sign": a.get("sign", ""), "text": "",
                         "nil": a.get("xsi:nil") == "true"}
        elif tag == "ix:nonnumeric" and a.get("name") in DEI:
            self.nonnum = {"name": a["name"], "text": ""}

    def handle_endtag(self, tag):
        if tag == "table":
            if self.depth == 1 and self.table is not None:
                self.tables.append(self.table)
                self.table = None
            self.depth = max(0, self.depth - 1)
        elif tag == "tr" and self.row is not None and self.depth == 1:
            if self.table is not None:
                self.table.append(self.row)
            self.row = None
        elif tag in ("td", "th") and self.cell is not None:
            self.cell["text"] = re.sub(r"\s+", " ", self.cell["text"]).strip()
            if self.row is not None:
                self.row.append(self.cell)
            self.cell = None
        elif tag == "ix:nonfraction" and self.fact is not None:
            f = self.fact
            f["text"] = f["text"].strip()
            if self.cell is not None:
                self.cell["facts"].append(f)
            if f["name"] == "dei:EntityCommonStockSharesOutstanding":
                self.cover_shares.append(f)
            self.fact = None
        elif tag == "ix:nonnumeric" and self.nonnum is not None:
            self.dei.setdefault(self.nonnum["name"], re.sub(r"\s+", " ", self.nonnum["text"]).strip())
            self.nonnum = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"] += data
        if self.fact is not None:
            self.fact["text"] += data
        if self.nonnum is not None:
            self.nonnum["text"] += data


def contexts(raw):
    out = {}
    # v2.1: tag names in any case. A page saved from a browser ("Webpage, complete") or fetched through a tool that
    # writes the page back out carries <xbrli:startdate>, which read as no date at all and stopped the script.
    for cid, body in re.findall(r'<xbrli:context\s[^>]*?\bid="([^"]+)"[^>]*>(.*?)</xbrli:context>', raw, re.S | re.I):
        start = re.search(r"<xbrli:startDate>([^<]+)<", body, re.I)
        end = re.search(r"<xbrli:endDate>([^<]+)<", body, re.I)
        inst = re.search(r"<xbrli:instant>([^<]+)<", body, re.I)
        dims = re.findall(r'dimension="([^"]+)"[^>]*>([^<]+)<', body, re.I)
        out[cid] = {"start": start.group(1).strip() if start else None,
                    "end": (end or inst).group(1).strip() if (end or inst) else None,
                    "instant": bool(inst), "dims": dims}
    return out


def number(f):
    """The fact's value in its own units (dollars, shares, dollars per share), from the displayed text and scale."""
    if f["nil"]:
        return None
    t = f["text"].replace(",", "").replace("$", "").strip()
    if t in ("", "-", "—", "–"):
        return 0.0
    try:
        v = float(t)
    except ValueError:
        return None
    return v * 10 ** f["scale"]


def in_millions(f, v):
    unit = f["unit"].lower()
    if "per" in unit or "/" in unit:       # per-share amounts stay as they are
        return v
    return v / 1e6


def label_date(iso):
    d = dt.date.fromisoformat(iso)
    return d.strftime("%b %d, %Y")


def split_row(tr, ctx):
    """(label, [(grid position, cell, fact)]): the label is the first cell with words; values come after it. Facts
    inside the label ("less allowances of $495") are part of the label, not values."""
    pos, cells = 0, []
    for c in tr:
        cells.append((pos, c))
        pos += c.get("span", 1)
    li = next((i for i, (_, c) in enumerate(cells) if re.search(r"[A-Za-z]", c["text"])), None)
    label = cells[li][1]["text"] if li is not None else ""
    facts = [(p_, c, f) for p_, c in cells[(li + 1 if li is not None else 0):] for f in c["facts"]
             if f["ctx"] in ctx and not ctx[f["ctx"]]["dims"]]
    return label, facts


def column_keys(table, ctx):
    """Grid position -> column (start, end). Columns come from the one-period facts; a balance shown in a period
    column (cash at the start or end of the year) belongs to the column it sits in."""
    seen = {}
    for tr in table:
        for p_, _, f in split_row(tr, ctx)[1]:
            cx = ctx[f["ctx"]]
            if cx["start"]:
                seen.setdefault(p_, {}).setdefault((cx["start"], cx["end"]), 0)
                seen[p_][(cx["start"], cx["end"])] += 1
    return {p_: max(c, key=c.get) for p_, c in seen.items()}


def statement_page(table, ctx, kind, fname):
    """One statement table in the layout of pull_data.parse_r_page (values already in millions)."""
    cols, rows = [], []
    at = column_keys(table, ctx)
    for tr in table:
        label, facts = split_row(tr, ctx)
        if not facts and not label:
            continue
        vals, concept = {}, None
        for p_, c, f in facts:
            v = number(f)
            if v is None:
                continue
            cx = ctx[f["ctx"]]
            if at:      # a table of periods: place each figure by the column it sits in
                near = min(at, key=lambda q: abs(q - p_))
                if abs(near - p_) > 3:
                    continue
                key = at[near]
            else:       # a table of balances
                key = (None, cx["end"])
            if key not in cols:
                cols.append(key)
            i = tr.index(c)
            neg = "(" in c["text"] or (i + 1 < len(tr) and tr[i + 1]["text"].startswith(")"))
            vals[key] = round(in_millions(f, v) * (-1 if neg else 1), 6)
            concept = concept or f["name"]
        rows.append({"label": html.unescape(label) or (concept or ""), "concept": concept, "vals": vals,
                     "header": not vals, "member": None})
    cols.sort(key=lambda k: (k[1], k[0] or ""), reverse=True)
    columns = []
    for start, end in cols:
        months = round((dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days / 30.44) if start else None
        columns.append({"group": f"{months} Months Ended" if months else "", "date": label_date(end)})
    out_rows = [{"label": r["label"], "concept": r["concept"], "values": [r["vals"].get(k) for k in cols],
                 "header": r["header"], "member": None} for r in rows]
    while out_rows and out_rows[-1]["header"]:
        out_rows.pop()
    return {"title": f"{NAMES[kind]} - USD ($) $ in Millions, shares in Millions", "scale_to_millions": 1.0,
            "columns": columns, "rows": out_rows, "url": f"uploaded file: {fname}", "short_name": NAMES[kind]}


def find_statements(tables, ctx):
    """For each statement, the table on the face of the filing: carries the key totals, most undimensioned rows."""
    found = {}
    for kind, groups in KEYS.items():
        best, best_n = None, 0
        for t in tables:
            names = {f["name"] for tr in t for c in tr for f in c["facts"]
                     if f["ctx"] in ctx and not ctx[f["ctx"]]["dims"]}
            if not all(any(g in names for g in grp) for grp in groups):
                continue
            n = sum(1 for tr in t if any(f["ctx"] in ctx and not ctx[f["ctx"]]["dims"] for c in tr for f in c["facts"]))
            if n > best_n:
                best, best_n = t, n
        if best is not None:
            found[kind] = best
    return found


def table_markdown(t):
    rows = [[c["text"] for c in tr] for tr in t]
    rows = [r for r in rows if any(x for x in r)]
    if not rows:
        return ""
    # drop columns that are empty in every row ($ signs and spacer cells)
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    keep = [j for j in range(width) if any(r[j] and r[j] not in ("$", ")", "%") for r in rows)]
    rows = [[r[j].replace("|", "/") for j in keep] for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|---" * len(keep) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines) + "\n"


def market_from_inputs(inp, ticker, market):
    """market.json from figures Claude read on cited pages: the same fields and beta method as pull_data.py."""
    from pull_data import beta
    got = []
    rf = inp.get("risk_free") or {}
    if rf.get("value") is not None:
        market["risk_free"] = {"series": "DGS10", "date": rf.get("date"), "value": float(rf["value"]),
                               "url": rf.get("url", "")}
        got.append("10-year Treasury")
    sp = (inp.get("sp500") or {}).get("monthly_closes") or {}
    if sp:
        market["sp500"] = {"series": "SP500", "url": inp["sp500"].get("url", ""), "first": min(sp), "last": max(sp),
                           "monthly_closes": dict(sorted(sp.items()))}
    for tk, c in (inp.get("companies") or {}).items():
        tk = tk.upper()
        closes = dict(sorted((c.get("monthly_closes") or {}).items()))
        last_d = c.get("last_date") or (max(closes) if closes else None)
        last = c.get("last_close") if c.get("last_close") is not None else (closes.get(last_d) if closes else None)
        rec = {"price_url": c.get("url", ""), "price_source": "cited page", "last_close": last, "last_date": last_d,
               "beta_60m": beta(closes, sp) if closes and sp else None, "monthly_closes": closes}
        if c.get("debt_musd") is not None and c.get("shares_m") and last:
            mcap = c["shares_m"] * last
            rec["capital_structure"] = {"ticker": tk, "source": c.get("capital_source", ""), "missing": [],
                                        "debt_musd": c["debt_musd"], "shares_m": c["shares_m"],
                                        "market_cap_musd": mcap, "price": last, "price_date": last_d,
                                        "debt_to_equity": round(c["debt_musd"] / mcap, 4),
                                        "tax_rate": c.get("tax_rate"), "tax_source": c.get("capital_source", "")}
        market["companies"][tk] = {**market["companies"].get(tk, {}), **rec}
        if tk == ticker and last is not None:
            got.append(f"{ticker}: share price")
    if sp and len(market["companies"]) > 1:
        got.append("monthly prices for the historical beta")
    return market, got


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("outdir")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--ticker", default="")
    ap.add_argument("--price", type=float, default=None, help="latest share price, if the user gave one")
    ap.add_argument("--price-date", default="")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--market", default="", help="market inputs Claude read from the web (see the header)")
    a = ap.parse_args(argv)
    os.makedirs(a.outdir, exist_ok=True)
    docs = []
    for path in a.files:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            raw = fh.read()
        if "ix:nonfraction" not in raw.lower():
            print(f"{os.path.basename(path)}: no inline XBRL tags. Upload the 10-K's main .htm document as SEC serves "
                  f"it (EDGAR filing index → the 10-K document → save the page), not a PDF or printout.")
            return 2
        p = Doc()
        p.feed(raw)
        ctx = contexts(raw)
        dtype = p.dei.get("dei:DocumentType", "")
        if not dtype.startswith("10-K"):
            print(f"{os.path.basename(path)}: document type is {dtype or 'unknown'}, not a 10-K")
            return 2
        ends = [c["end"] for c in ctx.values() if c["start"] and not c["dims"] and c["end"]]
        period_end = max(ends) if ends else None
        fy = int(re.sub(r"\D", "", p.dei.get("dei:DocumentFiscalYearFocus", "")) or period_end[:4])
        docs.append({"path": path, "name": os.path.basename(path), "p": p, "ctx": ctx, "fy": fy,
                     "period_end": period_end})
        print(f"{os.path.basename(path)}: {p.dei.get('dei:EntityRegistrantName', '?')} 10-K FY{fy} (period ending "
              f"{period_end}); {len(p.tables)} tables, {len(ctx)} contexts")
    docs.sort(key=lambda d: d["period_end"], reverse=True)
    latest = docs[0]
    dei = latest["p"].dei
    ticker = (a.ticker or dei.get("dei:TradingSymbol", "")).upper().split()[0] if (
        a.ticker or dei.get("dei:TradingSymbol")) else "UNKNOWN"
    name = dei.get("dei:EntityRegistrantName", ticker)

    # fiscal years: every one-year period in any document, labelled from that document's fiscal year
    fy_by_end = {}
    for d in docs:
        for c in d["ctx"].values():
            if c["start"] and not c["dims"]:
                days = (dt.date.fromisoformat(c["end"]) - dt.date.fromisoformat(c["start"])).days
                if 350 <= days <= 380:
                    back = round((dt.date.fromisoformat(d["period_end"]) - dt.date.fromisoformat(c["end"])).days / 365.25)
                    fy_by_end.setdefault(c["end"], d["fy"] - back)
    fy_by_end = dict(sorted(fy_by_end.items(), reverse=True))

    statements, notes, missing = {}, [], []
    for d in docs:
        found = find_statements(d["p"].tables, d["ctx"])
        d["face"] = list(found.values())
        pages = {k: statement_page(t, d["ctx"], k, d["name"]) for k, t in found.items()}
        for need in ("IS", "BS", "CF"):
            if need not in pages:
                missing.append(f"10-K FY{d['fy']}: no {need} statement table found")
        statements[f"10-K FY{d['fy']}"] = {"accession": f"upload:{d['name']}", "period_end": d["period_end"],
                                           "filed": d["period_end"], "fiscal_year": d["fy"],
                                           "url": f"uploaded file: {d['name']}", "statements": pages}
        face = {id(t) for t in found.values()}
        body = [f"# {name} 10-K FY{d['fy']}: tables with tagged figures (uploaded {d['name']})\n"]
        for i, t in enumerate(d["p"].tables):
            if id(t) in face or sum(len(c["facts"]) for tr in t for c in tr) < 3:
                continue
            md = table_markdown(t)
            if md:
                body.append(f"### Table {i + 1}\n\n{md}")
        nf = f"notes_10-K_FY{d['fy']}.md"
        with open(os.path.join(a.outdir, nf), "w", encoding="utf-8") as fh:
            fh.write("\n".join(body))
        notes.append(nf)
        print(f"  10-K FY{d['fy']}: statements {sorted(pages)}; {len(body) - 1} other tables in {nf}")

    # v2.1: the latest 10-K's risk factors, market risk and legal proceedings, for the risk sheets
    risk_file = None
    try:
        import risk_text
        with open(latest["path"], encoding="utf-8", errors="ignore") as fh:
            sec = risk_text.sections(fh.read())
        rname = f"risk_10-K_FY{latest['fy']}.md"
        text, rf = risk_text.markdown(sec, name, latest["fy"], f"uploaded file: {latest['name']}")
        with open(os.path.join(a.outdir, rname), "w", encoding="utf-8") as fh:
            fh.write(text)
        risk_file = dict(rf, file=rname, url=f"uploaded file: {latest['name']}", notes=sec.get("notes") or [])
        print(f"  10-K FY{latest['fy']}: risk sections {', '.join(rf['items']) or 'none found'}; {rf['captions']} "
              f"risk factors by caption -> {rname} (the captions and Items 7A and 3 are its first "
              f"{rf['top_lines']} lines)")
        if "1A" not in rf["items"]:
            missing.append(f"10-K FY{latest['fy']}: Item 1A (risk factors) was not found in {latest['name']}")
    except Exception as err:               # noqa: BLE001 - the risk text never stops the statements from loading
        missing.append(f"10-K FY{latest['fy']}: the risk sections could not be read ({err})")

    covered = sorted({fy for d in docs for k, pg in statements[f"10-K FY{d['fy']}"]["statements"].items()
                      if k == "IS" for c in pg["columns"]
                      for e, fy in fy_by_end.items() if label_date(e) == c["date"]})
    hist_years = covered[-a.years:]
    if len(hist_years) < a.years:
        missing.append(f"history covers {len(hist_years)} years ({hist_years}); for {a.years}, also upload the 10-Ks "
                       f"from two and four years before the latest")

    # annual facts, first reported (older documents first), later values noted
    facts = {}
    for d in sorted(docs, key=lambda d: d["period_end"]):
        face = {id(t) for t in d["face"]}            # the statements first: their figures are the ones shown
        for t in d["face"] + [t for t in d["p"].tables if id(t) not in face]:
            for tr in t:
                for c in tr:
                    for f in c["facts"]:
                        cx = d["ctx"].get(f["ctx"])
                        if not cx or cx["dims"] or cx["end"] not in fy_by_end or not f["name"].startswith(
                                ("us-gaap:", "dei:")):
                            continue
                        if cx["start"]:
                            days = (dt.date.fromisoformat(cx["end"]) - dt.date.fromisoformat(cx["start"])).days
                            if not 350 <= days <= 380:
                                continue
                        v = number(f)
                        if v is None:
                            continue
                        v = -v if f["sign"] == "-" else v
                        year = str(fy_by_end[cx["end"]])
                        slot = facts.setdefault(f["name"], {})
                        if year not in slot:
                            slot[year] = {"val": v, "unit": f["unit"], "accn": f"upload:{d['name']}",
                                          "filed": d["period_end"]}
                        elif abs(slot[year]["val"] - v) > 0.5 and d["name"] != slot[year]["accn"][7:]:
                            slot[year]["later_value"] = v

    cs = latest["p"].cover_shares
    cover_shares = None
    if cs:
        vals = [number(f) for f in cs]
        cx = latest["ctx"].get(cs[0]["ctx"], {})
        cover_shares = {"shares": sum(v for v in vals if v), "as_of": cx.get("end"),
                        "accession": f"upload:{latest['name']}"}
    fye = dei.get("dei:CurrentFiscalYearEndDate", "").lstrip("-")
    if not re.fullmatch(r"\d\d-\d\d", fye):        # shown as text ("December 31") in many filings
        try:
            fye = dt.datetime.strptime(f"{fye} 2000", "%B %d %Y").strftime("%m-%d")
        except ValueError:
            fye = latest["period_end"][5:]
    companies = {}
    if a.price is not None:
        companies[ticker] = {"price_url": "price given by the user", "last_close": a.price,
                             "last_date": a.price_date or dt.date.today().isoformat(), "beta_60m": None,
                             "monthly_closes": {}}
    else:
        missing.append(f"{ticker}: share price (not in a 10-K; ask the user, or rerun with --price and --price-date)")
    missing += ["10-year Treasury yield (FRED DGS10): not in a 10-K; cite it from a page you can reach, or say it "
                "is missing",
                "monthly prices for the historical beta, and peers for the comparable beta: not in a 10-K",
                "earnings releases (8-K exhibit 99.1): not uploaded"]
    market = {"risk_free": {"series": "DGS10", "date": None, "value": None, "url": ""},
              "sp500": {"series": "SP500", "url": "", "first": None, "last": None, "monthly_closes": {}},
              "companies": companies}
    pull = {"ticker": ticker, "cik": str(int(dei.get("dei:EntityCentralIndexKey", "0") or 0)), "name": name,
            "sec_title": name, "entity": name, "sic": None, "sic_description": "",
            "exchanges": [dei["dei:SecurityExchangeName"]] if dei.get("dei:SecurityExchangeName") else [],
            "fiscal_year_end": fye or latest["period_end"][5:], "pulled": dt.datetime.now().isoformat(timespec="minutes"),
            "history_years": hist_years, "data_source": "uploaded 10-K documents (inline XBRL)",
            "fiscal_year_by_period_end": fy_by_end,
            "ten_ks": [{"fiscal_year": d["fy"], "period_end": d["period_end"], "filed": d["period_end"],
                        "accession": f"upload:{d['name']}", "url": f"uploaded file: {d['name']}"} for d in docs],
            "statement_filings": {k: {x: v[x] for x in ("accession", "period_end", "filed", "url")}
                                  for k, v in statements.items()},
            "releases": [], "notes_files": notes, "risk_file": risk_file,
            "facts_url": "uploaded 10-K inline XBRL facts",
            "cover_shares": cover_shares, "missing": missing}
    if a.market:
        with open(a.market, encoding="utf-8") as fh:
            market, got = market_from_inputs(json.load(fh), ticker, market)
        missing = [m for m in missing if not any(m.startswith(k) for k in got)]
        pull["missing"] = missing
        pull["data_source"] += "; prices, Treasury yield and peer capital read from cited pages (--market)"
    for fname, obj in (("statements.json", statements), ("facts.json", facts), ("market.json", market),
                       ("pull.json", pull)):
        with open(os.path.join(a.outdir, fname), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1, default=str)
    report = [f"# Data from uploaded 10-Ks: {name} ({ticker})", "", f"Read {pull['pulled']}. History years: "
              f"{hist_years}.", "", "## Documents read", ""]
    for d in docs:
        kinds = ", ".join(sorted(statements[f"10-K FY{d['fy']}"]["statements"]))
        report.append(f"- 10-K FY{d['fy']} (period ending {d['period_end']}): {d['name']}, statements {kinds}")
    if risk_file:                            # v2.1
        report += ["", "## Risk sections (for the risk sheets, SKILL.md step 5)", "",
                   f"- `{risk_file['file']}`: 10-K items {', '.join(risk_file['items'])}; {risk_file['captions']} "
                   f"risk factors listed by caption. Read its first {risk_file['top_lines']} lines (the captions, "
                   f"Item 7A and Item 3); the full text of Item 1A follows, numbered the same way."]
        report += [f"- Note: {n}" for n in risk_file.get("notes") or []]
    report += ["", "## Missing (find these, or leave them out with a reason)", ""] + [f"- {m}" for m in missing]
    with open(os.path.join(a.outdir, "pull_report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(report) + "\n")
    print(f"wrote {a.outdir}/pull_report.md; history years {hist_years}; {len(missing)} item(s) missing")
    print("DONE")
    return 0


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("ingest_10k", lambda: main(),
                          os.path.dirname(os.path.abspath(sys.argv[1])) if len(sys.argv) > 1 else None))
