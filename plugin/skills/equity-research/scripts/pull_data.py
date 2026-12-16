"""Pull everything the model needs from public sources into one folder. Step 1 of a run.

    python scripts/pull_data.py TICKER OUTDIR [--peers LMT,NOC,RTX] [--source auto|demo|live]
                                [--user-agent "Name email"] [--budget 100] [--prices FILE] [--years 5]

Sources, in this order with --source auto (the default):
  demo  data/demo/TICKER/ ships with the skill (KO, ADBE, COST, DAL, CAT): copied into OUTDIR, no network.
  live  SEC EDGAR, FRED and Nasdaq. SEC requires a User-Agent naming who is asking: --user-agent "Name email",
        or the SEC_USER_AGENT environment variable; without either, the project's default contact is used.

A live pull is resumable. Each fetch (one filing, one release, one price series...) is saved to OUTDIR/.cache/ as
it finishes, and a call stops starting new fetches after --budget seconds (0 = no limit). The last line printed is
DONE (exit 0) or NOT DONE (exit 3): on NOT DONE, run the same command again; finished fetches are not repeated.

From SEC EDGAR: the company's filings list; the statement pages (income statement, balance sheet, cash flow, equity)
of the 10-Ks that cover five years; every detail table of the latest 10-K and of a newer 10-Q (segments, debt,
inventory, revenue by product); XBRL company facts for each fiscal year; the latest earnings-release exhibits.
From Nasdaq: monthly closes for the company and peers. From FRED: the 10-year Treasury yield and the S&P 500 index.
Computed: 60-month betas against the S&P 500, and each peer's debt-to-equity and tax rate.

Writes OUTDIR/pull.json (index of everything, with source URLs), statements.json, facts.json, market.json,
notes_*.md (readable tables), releases/*.txt and pull_report.md (what was found, what is missing).

Nothing here is an estimate: a value that cannot be found is reported missing, never filled in.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import html
import http.client
import json
import os
import re
import shutil
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# The project's contact for SEC (set by Sravan, Dec 5 2026), so a run never stops to ask. --user-agent or the
# SEC_USER_AGENT environment variable override it.
DEFAULT_SEC_UA = "Automated CF Project automatedcfproject@gmail.com"
SEC_UA = os.environ.get("SEC_USER_AGENT", "").strip() or DEFAULT_SEC_UA
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 "
          "Safari/537.36")
SCRIPT_UA = "equity-research-skill/1.0 (python urllib)"     # Yahoo's chart API answers a plain script agent
SEC_INTERVAL = 0.12          # SEC allows 10 requests a second
_last_sec = [0.0]
_sec_lock = threading.Lock()


# ---------------------------------------------------------------- HTTP
def fetch(url, ua=None, tries=5):
    sec = "sec.gov" in url
    for attempt in range(tries):
        if sec:
            with _sec_lock:                     # fetches run in parallel threads; SEC still sees <= 10 a second
                wait = SEC_INTERVAL - (time.monotonic() - _last_sec[0])
                if wait > 0:
                    time.sleep(wait)
                _last_sec[0] = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": ua or (SEC_UA if sec else WEB_UA),
                                                   "Accept-Encoding": "gzip", "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(2 * 2 ** attempt)
                continue
            e.failed_url = url                  # v1.21: the message names the host that failed, not always SEC
            raise
        except (OSError, http.client.HTTPException) as e:     # dropped connections, timeouts, resets
            if attempt < tries - 1:
                time.sleep(2 * 2 ** attempt)
                continue
            try:
                e.failed_url = url
            except AttributeError:
                pass
            raise


PROBES = {"www.sec.gov": "https://www.sec.gov/files/company_tickers.json",
          "data.sec.gov": "https://data.sec.gov/submissions/CIK0000320193.json",
          "api.nasdaq.com": "https://api.nasdaq.com/api/quote/AAPL/info?assetclass=stocks",
          "query1.finance.yahoo.com": "https://query1.finance.yahoo.com/v8/finance/chart/AAPL?range=5d&interval=1d",
          "fred.stlouisfed.org": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10"}
# v1.15: asked once so the report can say up front whether a logo can be downloaded; never stops the pull
LOGO_PROBE = ("upload.wikimedia.org", "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a9/Example.jpg/"
                                      "120px-Example.jpg")


def preflight(timeout=8):
    """v1.4: one quick request per host, in parallel, before the pull. A blocked sandbox used to find out only after
    the first SEC call failed, and Claude then spent 20 minutes fetching filings by hand (AMZN, Dec 7). An HTTP
    answer of any kind (even 403 from the site itself) counts as reachable; a refused or failed connection does not.
    Returns the hosts that cannot be reached."""
    from concurrent.futures import ThreadPoolExecutor

    def probe(item):
        host, url = item
        # v1.15: FRED refuses browser user agents, so the probe with one called FRED "blocked" in runs where the
        # real request (which names the client, as SEC's does) then worked
        named = "sec.gov" in host or "stlouisfed" in host
        req = urllib.request.Request(url, headers={"User-Agent": SEC_UA if named else WEB_UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                r.read(64)
            return None
        except urllib.error.HTTPError as e:
            # the agent proxy answers 403/407 for a domain it does not allow; say so from its own text when it can
            body = ""
            try:
                body = e.read(400).decode("utf-8", "ignore").lower()
            except Exception:              # noqa: BLE001
                pass
            return host if e.code == 407 or "proxy" in body or "not allowed" in body or "blocked" in body else None
        except Exception:                  # noqa: BLE001 - DNS, refused, reset, timeout
            return host
    with ThreadPoolExecutor(max_workers=len(PROBES) + 1) as ex:
        got = list(ex.map(probe, list(PROBES.items()) + [LOGO_PROBE]))
    preflight.logo_blocked = bool(got[-1])
    return [h for h in got[:-1] if h]


preflight.logo_blocked = None


DAMODARAN_HOME = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/home.htm"


def implied_premium(text):
    """v1.17: today's premium read by the pull, so it no longer depends on which web tool a run has (LIN used
    November's figure when the page would not render in its browser tool). Returns the first of the five figures on
    Damodaran's home page ('Trailing 12 month, with adjusted payout') with its date and the line it stands in."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", text))
    t = re.sub(r"\s+", " ", t)
    mo = re.search(r"Implied ERP on ([A-Z][a-z]+ \d{1,2}, \d{4})\s*=\s*(\d+\.\d+)\s*%\s*\(\s*Trailing 12 month,? with "
                   r"adjusted payout\s*\)", t)
    if not mo:
        return None
    try:
        asof = dt.datetime.strptime(mo.group(1), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None
    end = t.find(")", mo.end())
    quote = t[mo.start(): min(len(t), mo.end() + 60)].strip()
    val = float(mo.group(2)) / 100
    return {"value": round(val, 4), "asof": asof, "quote": quote, "url": DAMODARAN_HOME} if 0.02 < val < 0.09 else None


def fetch_json(url, ua=None):
    return json.loads(fetch(url, ua))


def fetch_text(url, ua=None):
    return fetch(url, ua).decode("utf-8", errors="ignore")


# ---------------------------------------------------------------- SEC filings
def cik_for(ticker):
    data = fetch_json("https://www.sec.gov/files/company_tickers.json")
    for row in data.values():
        if row["ticker"].upper() == ticker.upper():
            return str(row["cik_str"]), row["title"]
    raise SystemExit(f"{ticker}: not in SEC's ticker list")


def filing_list(cik):
    sub = fetch_json(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
    cols = sub["filings"]["recent"]
    rows = [dict(zip(cols, vals)) for vals in zip(*cols.values())]
    tenks = [r for r in rows if r["form"] == "10-K"]
    for extra in sub["filings"].get("files", []):        # older filings live in extra pages
        if len(tenks) >= 6:
            break
        more = fetch_json(f"https://data.sec.gov/submissions/{extra['name']}")
        rows += [dict(zip(more, vals)) for vals in zip(*more.values())]
        tenks = [r for r in rows if r["form"] == "10-K"]
    return sub, rows


def archive(cik, accession, name=""):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"


NUM = re.compile(r"^\(?-?\$?\(?(\d[\d,]*(?:\.\d+)?)\)?%?$")


def parse_number(text):
    t = text.replace("\xa0", " ").strip()
    t = re.sub(r"\[\d+\]", "", t).strip()
    if t in ("", "—", "–", "-"):
        return None
    neg = t.startswith("(") or t.startswith("$ (") or t.startswith("-")
    m = NUM.match(t.replace(" ", ""))
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return -v if neg else v


def clean(cell):
    return html.unescape(re.sub(r"<[^>]+>", " ", cell)).replace("\xa0", " ").strip()


def _spans(row):
    """Header cells of a row as (text, span) pairs."""
    out = []
    for attrs, inner in re.findall(r"<th([^>]*)>(.*?)</th>", row, re.S):
        span = re.search(r'colspan="(\d+)"', attrs)
        out.append((re.sub(r"\s+", " ", clean(inner)), int(span.group(1)) if span else 1))
    return out


def parse_r_page(text):
    """One SEC 'R' page (a rendered XBRL table): title, scale, columns, and rows with their XBRL concept.

    Header spans count physical cells, and footnote markers take cells of their own (class "fn"), so each value is
    the first non-footnote cell under its header. Rows after an axis or member heading carry that member's name.
    """
    body = text.split("Namespace Prefix")[0]
    trs_c = re.findall(r"<tr([^>]*)>(.*?)</tr>", body, re.S)
    trs = [t[1] for t in trs_c]
    # v1.20: the page marks a member or axis heading with the row class "rh"; the concept suffix alone missed a
    # heading whose link carried no concept
    member_row = {t[1] for t in trs_c if re.search(r'class="rh"', t[0])}
    if not trs:
        return None
    first = _spans(trs[0])
    if not first:
        return None
    title, label_span = first[0]        # the label column can span a footnote cell too
    if len(trs) > 1 and "<th" in trs[1] and "<td" not in trs[1]:
        groups, dates, start = first[1:], _spans(trs[1]), 2
    else:
        groups, dates, start = [], first[1:], 1
    group_at = []
    for text_, span in groups:
        group_at += [text_] * span
    cols, pos = [], 0
    for text_, span in dates:
        cols.append({"group": group_at[pos] if pos < len(group_at) else "", "date": text_, "pos": pos,
                     "span": span})
        pos += span
    rows, member = [], None
    for tr in trs[start:]:
        cells = re.findall(r"<td([^>]*)>(.*?)</td>", tr, re.S)
        if not cells or 'class="pl' not in cells[0][0]:
            continue
        concept = re.search(r"defref_([A-Za-z0-9-]+)_([A-Za-z0-9]+)", cells[0][1])
        concept = f"{concept.group(1)}:{concept.group(2)}" if concept else None
        label = re.sub(r"\s+", " ", clean(cells[0][1]))
        phys = cells[label_span:]
        vals = []
        for c in cols:
            span_cells = [x for x in phys[c["pos"]:c["pos"] + c["span"]] if 'class="fn"' not in x[0]]
            vals.append(parse_number(clean(span_cells[0][1])) if span_cells else None)
        header = all(v is None for v in vals)
        if header and ((concept and (concept.endswith("Axis") or concept.endswith("Member")))
                       or (tr in member_row and not concept)):
            member = label
            rows.append({"label": label, "concept": concept, "values": vals, "header": True, "member": None,
                         "axis": True})
            continue
        rows.append({"label": label, "concept": concept, "values": vals, "header": header, "member": member})
    for c in cols:
        del c["pos"], c["span"]
    scale = 1.0
    low = title.lower()
    if "in thousands" in low:
        scale = 0.001
    elif "in billions" in low:
        scale = 1000.0
    return {"title": title, "scale_to_millions": scale, "columns": cols, "rows": rows}


def statement_kind(short, category):
    s = short.lower()
    if "parenthetical" in s or category not in ("Statements", "Uncategorized"):
        return None
    if category == "Uncategorized" and not re.search(r"consolidated|statements? of|balance sheets?", s):
        return None
    if "cash flow" in s:
        return "CF"
    if any(k in s for k in ("balance sheet", "financial position", "financial condition")):
        return "BS"
    if "comprehensive" in s and not any(k in s for k in ("operations", "earnings", "income and")):
        return "CI"
    if any(k in s for k in ("equity", "shareholders", "stockholders")) and "balance" not in s:
        return "EQ"
    if any(k in s for k in ("operations", "earnings", "income")):
        return "IS"
    return None


def page_or_none(url, failed):
    """One R page; a page that will not load is recorded and skipped rather than ending the run."""
    try:
        return parse_r_page(fetch_text(url))
    except (urllib.error.HTTPError, OSError, http.client.HTTPException) as err:
        failed.append(f"{url}: {err}")
        return None


def cover_registrant(text):
    """v2.4 (look review: covers read STRYKER CORP and MCDONALDS CORP): the "Entity Registrant Name" a 10-K cover
    page gives, with its punctuation (McDONALD'S CORPORATION, The Coca-Cola Company)."""
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text or "", re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(cells) >= 2 and re.search(r"entity registrant name", clean(cells[0]), re.I):
            for c in cells[1:]:
                v = re.sub(r"\s+", " ", html.unescape(clean(c))).strip()
                if v:
                    return v
    return None


def cover_page_shares(page):
    """v1.16 (UPS, NKE live): shares outstanding from a filing's cover page, every share class added. The XBRL
    company-facts file leaves out figures tagged by class, so UPS (Class A + Class B) came through as 714M or as
    nothing, and the checker failed on the share count in three runs."""
    if not page:
        return None
    total, n, when = 0.0, 0, ""
    # v1.17 (CRM, NVDA live): a cover page headed "shares in Millions" gave 796 shares for Salesforce, a share count
    # of 0.000796 million and a debt-to-equity of 273,933
    unit = re.search(r"shares in (thousands|millions|billions)", str(page.get("title", "")), re.I)
    mult = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}[unit.group(1).lower()] if unit else 1.0
    for r in page["rows"]:
        if r["header"] or not re.search(r"entity common stock,? shares outstanding", r["label"], re.I):
            continue
        for c, v in zip(page["columns"], r["values"]):
            if v:
                total, n, when = total + v, n + 1, c["date"]
                break
    return {"shares": total * mult, "classes": n, "as_of_text": when} if n else None


def sane_shares(cover, ref):
    """The cover figure in single shares, or None. `ref` is a second reading in single shares (the XBRL cover fact,
    else the market data). A figure 1,000 or 1,000,000 times too small is a page stated in thousands or millions and
    is scaled; one that fits no scale is not used."""
    if not cover or not cover.get("shares"):
        return None
    v = cover["shares"]
    if not ref:
        return v if v >= 1e6 else None          # no listed company has fewer than a million shares
    for k in (1.0, 1e3, 1e6, 1e-3):
        if 0.5 <= v * k / ref <= 2.0:
            return v * k
    return None


def filing_reports(cik, accession, want_details):
    """Parse a filing's FilingSummary.xml and fetch its statement pages (and detail pages if asked)."""
    xml = fetch_text(archive(cik, accession, "FilingSummary.xml"))
    out = {"statements": {}, "details": [], "failed": []}
    for rep in re.findall(r"<Report[^>]*>(.*?)</Report>", xml, re.S):
        tag = {k: (re.search(rf"<{k}>(.*?)</{k}>", rep, re.S) or [None, ""])[1].strip()
               for k in ("HtmlFileName", "ShortName", "MenuCategory", "LongName")}
        name = tag["HtmlFileName"]
        if not name.endswith(".htm"):
            continue
        if want_details and "cover" not in out and re.match(r"cover", html.unescape(tag["ShortName"]), re.I):
            try:
                raw = fetch_text(archive(cik, accession, name))
            except (urllib.error.HTTPError, OSError, http.client.HTTPException):
                raw = ""
            cov = cover_page_shares(parse_r_page(raw) if raw else None)
            if cov:
                out["cover"] = dict(cov, url=archive(cik, accession, name))
            reg = cover_registrant(raw)
            if reg:                         # v2.4: the company's name as the 10-K cover writes it
                out["registrant_name"] = reg
            continue
        kind = statement_kind(html.unescape(tag["ShortName"]), tag["MenuCategory"])
        if kind and kind not in out["statements"]:
            page = page_or_none(archive(cik, accession, name), out["failed"])
            if page:
                page.update(url=archive(cik, accession, name), short_name=html.unescape(tag["ShortName"]))
                out["statements"][kind] = page
        elif want_details and tag["MenuCategory"] in ("Details",):
            page = page_or_none(archive(cik, accession, name), out["failed"])
            if page and page["rows"]:
                page.update(url=archive(cik, accession, name), short_name=html.unescape(tag["ShortName"]))
                out["details"].append(page)
    return out


def release_exhibit(cik, accession):
    """The earnings release: the document the filing index types as EX-99.1 (or the first EX-99)."""
    page = fetch_text(archive(cik, accession, f"{accession}-index.htm"))
    docs = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        link = re.search(r'href="([^"]+)"', row)
        if len(cells) >= 4 and link:
            docs.append((clean(cells[3]).upper(), link.group(1).split("/")[-1]))
    hits = [n for t, n in docs if t == "EX-99.1"] + [n for t, n in docs if t.startswith("EX-99")]
    hits = [n for n in hits if n.lower().endswith((".htm", ".html", ".txt"))]
    if not hits:
        return None, None
    url = archive(cik, accession, hits[0])
    text = clean(re.sub(r"(?is)<(script|style).*?</\1>", " ", fetch_text(url)))
    return url, re.sub(r"\s+", " ", text)


# ---------------------------------------------------------------- XBRL facts
def annual_facts(data, fy_by_end):
    """Every us-gaap and dei fact for the fiscal years in fy_by_end, as first reported (later restatements noted)."""
    out = {}
    for ns in ("us-gaap", "dei"):
        for concept, body in data["facts"].get(ns, {}).items():
            for unit, entries in body["units"].items():
                for e in entries:
                    if e.get("form") not in ("10-K", "10-K/A") or e["end"] not in fy_by_end:
                        continue
                    if "start" in e:
                        days = (dt.date.fromisoformat(e["end"]) - dt.date.fromisoformat(e["start"])).days
                        if not 350 <= days <= 380:
                            continue
                    year = fy_by_end[e["end"]]
                    slot = out.setdefault(f"{ns}:{concept}", {}).setdefault(str(year), {})
                    rec = {"val": e["val"], "unit": unit, "accn": e["accn"], "filed": e["filed"]}
                    if not slot or e["filed"] < slot["filed"]:
                        if slot and slot["val"] != e["val"]:
                            rec["later_value"] = slot["val"]
                        out[f"{ns}:{concept}"][str(year)] = rec
                    elif slot["val"] != e["val"]:
                        slot["later_value"] = e["val"]
    return data.get("entityName"), out


def latest_fact(facts_json, concept_list, forms=("10-K",)):
    """Most recent value of the first concept present: annual 10-K by default; add 10-Q for balances."""
    for c in concept_list:
        ns, name = c.split(":")
        body = facts_json["facts"].get(ns, {}).get(name)
        if not body:
            continue
        best = None
        for unit, entries in body["units"].items():
            for e in entries:
                if e.get("form") not in forms:
                    continue
                if "start" in e:
                    days = (dt.date.fromisoformat(e["end"]) - dt.date.fromisoformat(e["start"])).days
                    if not 350 <= days <= 380:
                        continue
                if best is None or (e["end"], e["filed"]) > (best["end"], best["filed"]):
                    best = dict(e, unit=unit, concept=c)
        if best:
            return best
    return None


def latest_any(facts_json, concept):
    ns, name = concept.split(":")
    body = facts_json["facts"].get(ns, {}).get(name)
    if not body:
        return None
    entries = [dict(e, unit=u) for u, es in body["units"].items() for e in es]
    if not entries:
        return None
    top = max(entries, key=lambda e: (e["end"], e["filed"]))
    # v1.13 (UPS, Dec 8 2026): a company with two share classes reports one cover figure per class for the same
    # date in the same filing. The latest figure is their sum (Class A + Class B), not whichever comes last.
    same = [e for e in entries if e["end"] == top["end"] and e.get("accn") == top.get("accn")]
    vals = sorted({e["val"] for e in same})
    if name == "EntityCommonStockSharesOutstanding" and len(same) > 1 and len(vals) > 1:
        top = dict(top, val=sum(vals), classes=len(vals))
    return top


# ---------------------------------------------------------------- market data
def nasdaq_closes(ticker, start):
    """Daily closes from Nasdaq's quote API (it answers only browser user agents)."""
    url = (f"https://api.nasdaq.com/api/quote/{ticker}/historical?assetclass=stocks&fromdate={start}"
           f"&limit=9999&todate={dt.date.today().isoformat()}")
    data = fetch_json(url)
    rows = ((data.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = {}
    for r in rows:
        d = dt.datetime.strptime(r["date"], "%m/%d/%Y").date()
        out[d.isoformat()] = float(r["close"].replace("$", "").replace(",", ""))
    return url, dict(sorted(out.items()))


def yahoo_closes(ticker, start):
    """Daily closes from Yahoo Finance's chart API: the fallback when Nasdaq refuses (it answers 403 to many cloud
    machines). Split-adjusted closes, as Nasdaq's are; dates in the exchange's time zone."""
    p1 = int(dt.datetime.combine(dt.date.fromisoformat(start), dt.time()).replace(tzinfo=dt.timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.replace('.', '-')}?period1={p1}&period2={p2}"
           f"&interval=1d")
    res = (fetch_json(url, ua=SCRIPT_UA).get("chart") or {}).get("result") or []
    if not res:
        return url, {}
    r = res[0]
    offset = (r.get("meta") or {}).get("gmtoffset", 0)
    closes = ((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    out = {}
    for ts, c in zip(r.get("timestamp") or [], closes):
        if c is not None:
            out[dt.datetime.fromtimestamp(ts + offset, dt.timezone.utc).date().isoformat()] = round(float(c), 4)
    return url, dict(sorted(out.items()))


PRICE_SOURCES = (("Nasdaq", nasdaq_closes), ("Yahoo Finance", yahoo_closes))


def fred_series(series, start):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
    out = {}
    for line in fetch_text(url, ua=SEC_UA).splitlines()[1:]:     # FRED refuses browser user agents
        d, _, v = line.partition(",")
        if v and v != ".":
            out[d] = float(v)
    return url, out


TREASURY_FEED = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
                 "?data=daily_treasury_yield_curve&field_tdr_date_value_month={ym}")
NET_ERRORS = (urllib.error.URLError, OSError, http.client.HTTPException, ValueError)


def parse_treasury_feed(text):
    """{date: 10-year par yield in percent} from the Treasury's daily yield curve feed (checked on the December
    2026 feed: each entry carries `d:NEW_DATE` and `d:BC_10YEAR`, and the figures equal FRED's DGS10 day for day)."""
    out = {}
    for ent in re.findall(r"<entry>.*?</entry>", text, re.S):
        d = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", ent)
        v = re.search(r"<d:BC_10YEAR[^>]*>\s*([0-9.]+)\s*<", ent)
        if d and v:
            out[d.group(1)] = float(v.group(1))
    return dict(sorted(out.items()))


def yield_unit(today):
    """The 10-year Treasury yield: FRED's DGS10, else the Treasury's own daily yield curve feed.

    v1.21 (review, Dec 13 2026): when FRED failed after SEC had answered, the error left the pull and was reported
    as "cannot reach SEC EDGAR, upload the 10-Ks", although every filing was already saved. A yield failure now
    stays here: the unit names each source it tried, falls back to the Treasury's feed (the series FRED republishes
    as DGS10, the same figures day for day), and if both fail returns an error the pull reports as one missing
    input. The filings are never fetched again for it."""
    tried, start = [], (today - dt.timedelta(days=40)).isoformat()
    try:
        url, vals = fred_series("DGS10", start)
        if vals:
            return {"url": url, "values": vals, "source": "FRED", "series": "DGS10", "tried": tried}
        tried.append("FRED DGS10 (fred.stlouisfed.org): no values returned")
    except NET_ERRORS as err:
        tried.append(f"FRED DGS10 (fred.stlouisfed.org): {err}")
    for month in (today, today.replace(day=1) - dt.timedelta(days=1)):
        url = TREASURY_FEED.format(ym=f"{month:%Y%m}")
        try:
            vals = {d: v for d, v in parse_treasury_feed(fetch_text(url, ua=WEB_UA)).items() if d >= start}
        except NET_ERRORS as err:
            tried.append(f"U.S. Treasury yield curve feed (home.treasury.gov): {err}")
            break
        if vals:
            return {"url": url, "values": vals, "source": "U.S. Treasury",
                    "series": "Daily Treasury par yield curve, 10 Yr", "tried": tried}
        tried.append(f"U.S. Treasury yield curve feed {month:%Y-%m}: no 10-year figure")
    return {"error": "10-year Treasury yield unavailable (" + "; ".join(tried) + ")", "tried": tried}


def index_unit(start):
    """Daily S&P 500 closes for the betas: FRED's SP500, else Yahoo Finance's ^GSPC (the same index). A failure is
    returned, never raised, for the reason given in yield_unit."""
    tried = []
    for name, fn in (("FRED SP500 (fred.stlouisfed.org)", lambda: fred_series("SP500", start)),
                     ("Yahoo Finance ^GSPC (query1.finance.yahoo.com)", lambda: yahoo_closes("%5EGSPC", start))):
        try:
            url, vals = fn()
        except NET_ERRORS as err:
            tried.append(f"{name}: {err}")
            continue
        if vals:
            return {"url": url, "values": vals, "source": name.split(" (")[0], "tried": tried}
        tried.append(f"{name}: no values returned")
    return {"error": "S&P 500 index unavailable (" + "; ".join(tried) + ")", "tried": tried}


def month_ends(daily):
    by_month = {}
    for d, v in daily.items():
        by_month[d[:7]] = (d, v)
    return by_month


def beta(stock_daily, index_daily, months=60):
    s, m = month_ends(stock_daily), month_ends(index_daily)
    this_month = dt.date.today().strftime("%Y-%m")
    keys = sorted(k for k in s if k in m and k < this_month)      # complete months only
    keys = keys[-(months + 1):]
    rs = [s[b][1] / s[a][1] - 1 for a, b in zip(keys, keys[1:])]
    rm = [m[b][1] / m[a][1] - 1 for a, b in zip(keys, keys[1:])]
    if len(rs) < 24:
        return None
    mr, ms = statistics.mean(rm), statistics.mean(rs)
    cov = sum((x - mr) * (y - ms) for x, y in zip(rm, rs)) / (len(rs) - 1)
    var = statistics.variance(rm)
    corr = cov / (var ** 0.5 * statistics.stdev(rs))
    return {"beta": round(cov / var, 4), "r_squared": round(corr ** 2, 4), "months": len(rs),
            "from": s[keys[0]][0], "to": s[keys[-1]][0], "basis": "monthly price returns vs S&P 500 price index"}


DEBT_SETS = [["us-gaap:LongTermDebt"], ["us-gaap:LongTermDebtNoncurrent", "us-gaap:LongTermDebtCurrent"],
             ["us-gaap:LongTermDebtNoncurrent", "us-gaap:DebtCurrent"],
             ["us-gaap:DebtInstrumentCarryingAmount"], ["us-gaap:LongTermDebtAndCapitalLeaseObligations",
                                                         "us-gaap:LongTermDebtAndCapitalLeaseObligationsCurrent"],
             ["us-gaap:LongTermDebtNoncurrent"]]           # last resort: current portion not tagged
SHORT_DEBT = ["us-gaap:ShortTermBorrowings", "us-gaap:CommercialPaper"]
PRETAX = ["us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
          "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquity"
          "MethodInvestments",
          "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"]


NONCURRENT_FACE = ["us-gaap:LongTermDebtAndCapitalLeaseObligations", "us-gaap:SeniorLongTermNotes",
                   "us-gaap:LongTermNotesPayable", "us-gaap:ConvertibleLongTermNotesPayable",
                   "us-gaap:ConvertibleDebtNoncurrent", "us-gaap:SecuredLongTermDebt", "us-gaap:UnsecuredLongTermDebt",
                   "us-gaap:OtherLongTermDebtNoncurrent", "us-gaap:LongTermLoansPayable"]
DEBT_TOTALS = ["us-gaap:DebtLongtermAndShorttermCombinedAmount", "us-gaap:DebtInstrumentCarryingAmount",
               "us-gaap:DebtAndCapitalLeaseObligations", "us-gaap:DebtInstrumentFaceAmount"]


def tagged_debt(f, balance=("10-K", "10-Q")):
    """Total debt at the newest balance date from the company's tagged facts: (millions or None, parts, date, notes).

    v1.21 (outside review of v1.18). The first tag found used to be the answer. Adobe puts us-gaap:LongTermDebt on
    its long-term debt line and us-gaap:DebtCurrent on the current one, so its debt came out as 4,766 of 6,363
    million. The taxonomy defines LongTermDebt as the total with current maturities, but filers use it both ways,
    so the tags at the same date are set against each other before any figure is used:
      - a noncurrent tag with a current tag is the total, with no reading needed;
      - LongTermDebt beside a current tag includes it only when another tag at that date shows so (a separate
        noncurrent line that adds up to it, or a total it matches); otherwise it is the long-term line and the
        current debt is added;
      - DebtCurrent already holds short-term borrowings, and ShortTermBorrowings already holds commercial paper:
        each is counted once."""
    def at(c, end=None):
        v = latest_fact(f, [c], balance)
        return v if v and (end is None or v["end"] == end) else None
    anchors = [at(c) for c in ("us-gaap:LongTermDebt", "us-gaap:LongTermDebtNoncurrent",
                               "us-gaap:LongTermDebtAndCapitalLeaseObligations", "us-gaap:DebtInstrumentCarryingAmount")]
    anchors = [v for v in anchors if v]
    if not anchors:
        return None, [], "", []
    E = max(v["end"] for v in anchors)
    g = lambda name: at("us-gaap:" + name, E)                                     # noqa: E731
    mm = lambda v: v["val"] / 1e6                                                  # noqa: E731
    part = lambda v, why="": (f"{v['concept']} {mm(v):,.0f} ({v['end']}, {v['form']})"   # noqa: E731
                              + (f": {why}" if why else ""))
    near = lambda a, b: abs(a - b) <= max(1.0, 0.01 * max(abs(a), abs(b)))         # noqa: E731
    lt, nc, cur_lt, dc = g("LongTermDebt"), g("LongTermDebtNoncurrent"), g("LongTermDebtCurrent"), g("DebtCurrent")
    lcl, lclc = g("LongTermDebtAndCapitalLeaseObligations"), g("LongTermDebtAndCapitalLeaseObligationsCurrent")
    dica, stb, cp = g("DebtInstrumentCarryingAmount"), g("ShortTermBorrowings"), g("CommercialPaper")
    notes, parts, debt, short_done, only_noncurrent = [], [], None, False, False
    cur = dc if dc and dc["val"] else (cur_lt if cur_lt and cur_lt["val"] else None)
    if nc and (dc or cur_lt):
        c = dc or cur_lt
        debt, parts = mm(nc) + mm(c), [part(nc), part(c)]
        short_done = c is dc
    elif lt:
        includes = None
        if cur:
            for c in NONCURRENT_FACE:                    # a separate long-term line that, with the current debt, is it
                x = at(c, E)
                if x and x["val"] and near(mm(x) + mm(cur_lt or cur), mm(lt)):
                    includes = f"{x['concept'].split(':')[1]} {mm(x):,.0f} plus the current part is the same figure"
                    break
            if includes is None:
                for c in DEBT_TOTALS:
                    x = at(c, E)
                    if not x or not x["val"]:
                        continue
                    d_in, d_out = abs(mm(lt) - mm(x)), abs(mm(lt) + mm(cur) - mm(x))
                    if min(d_in, d_out) <= 0.10 * mm(x) and d_in != d_out:
                        includes = (f"it matches {x['concept'].split(':')[1]} {mm(x):,.0f}" if d_in < d_out else False)
                        if includes is False:
                            notes_txt = f"with it the total is near {x['concept'].split(':')[1]} {mm(x):,.0f}"
                        break
        if cur and includes:
            debt, parts = mm(lt), [part(lt, f"includes the current debt of {mm(cur):,.0f} ({includes})")]
            if dc and cur_lt and dc["val"] > cur_lt["val"]:      # the rest of current debt is short-term borrowing
                debt += mm(dc) - mm(cur_lt)
                parts.append(f"us-gaap:DebtCurrent less LongTermDebtCurrent {mm(dc) - mm(cur_lt):,.0f}")
                short_done = True
        elif cur:
            debt = mm(lt) + mm(cur)
            parts = [part(lt), part(cur, "added: no separate noncurrent tag at this date, so LongTermDebt is the "
                                         "long-term line" + (f"; {notes_txt}" if includes is False else ""))]
            short_done = cur is dc
        else:
            debt, parts = mm(lt), [part(lt)]
    elif lcl and lclc:
        debt, parts = mm(lcl) + mm(lclc), [part(lcl), part(lclc)]
    elif dica:
        debt, parts = mm(dica), [part(dica)]
    elif lcl or nc:
        x = nc or lcl
        debt, parts = mm(x), [part(x)]
        only_noncurrent = True
    if debt is not None and not short_done:
        if stb and stb["val"]:
            debt += mm(stb)
            parts.append(f"us-gaap:ShortTermBorrowings {mm(stb):,.0f}")
            if cp and cp["val"] and cp["val"] > stb["val"] * 1.02:
                debt += mm(cp)                         # more paper than "short-term borrowings": two separate items
                parts.append(f"us-gaap:CommercialPaper {mm(cp):,.0f}")
            elif cp and cp["val"]:
                parts.append(f"us-gaap:CommercialPaper {mm(cp):,.0f} is inside ShortTermBorrowings: counted once")
        elif cp and cp["val"]:
            debt += mm(cp)
            parts.append(f"us-gaap:CommercialPaper {mm(cp):,.0f}")
    if only_noncurrent and len(parts) == 1:
        # said only when nothing current was found at all: Johnson & Johnson and Caterpillar carry their current
        # debt in ShortTermBorrowings, which is added above
        notes.append("current portion of debt not tagged; debt is the noncurrent part only")
    return debt, parts, E, notes


def capital_structure(ticker, cik, price, price_date):
    """Debt, market value of equity and tax rate from the latest 10-K, each with its XBRL concept."""
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"
    f = fetch_json(url)
    out = {"ticker": ticker, "source": url, "missing": []}
    debt, parts, best_end, debt_notes = tagged_debt(f)
    out["missing"] += debt_notes
    if debt is not None and best_end < (dt.date.today() - dt.timedelta(days=200)).isoformat():
        out["missing"].append(f"total debt: latest tagged balance is from {best_end}; read the latest debt note")
    if debt is None:
        out["missing"].append("total debt: no standard debt concept in the 10-K; read the debt note")
    out["debt_musd"], out["debt_parts"] = debt, parts
    sh = latest_any(f, "dei:EntityCommonStockSharesOutstanding")
    if sh:
        out["shares_m"] = sh["val"] / 1e6
        out["shares_source"] = (f"dei:EntityCommonStockSharesOutstanding {sh['end']} (10-K/10-Q cover"
                                + (f", {sh['classes']} share classes added together" if sh.get("classes") else "") + ")")
        out["market_cap_musd"] = out["shares_m"] * price if price else None
    else:
        out["missing"].append("shares outstanding")
    out["price"], out["price_date"] = price, price_date
    if debt is not None and out.get("market_cap_musd"):
        out["debt_to_equity"] = round(debt / out["market_cap_musd"], 4)
    # v1.19 (MCD live: 70.9%): the list ended in DOMESTIC pretax income, so a company whose total is tagged another
    # way had its whole tax charge divided by its U.S. income. Each total concept is tried for the same year as the
    # tax charge; domestic counts only with foreign added; a rate outside 0-50% is reported missing, not used.
    tax = latest_fact(f, ["us-gaap:IncomeTaxExpenseBenefit"])
    pre = None
    if tax:
        for c in PRETAX[:-1] + ["us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxes"]:
            cand = latest_fact(f, [c])
            if cand and cand["val"] and cand["end"] == tax["end"]:
                pre = cand
                break
        if pre is None:
            dom = latest_fact(f, [PRETAX[-1]])
            fgn = latest_fact(f, ["us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign"])
            if dom and fgn and dom["end"] == fgn["end"] == tax["end"] and dom["val"] + fgn["val"]:
                pre = dict(dom, val=dom["val"] + fgn["val"],
                           concept="us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxes (Domestic + Foreign)")
    rate = tax["val"] / pre["val"] if tax and pre else None
    if rate is not None and 0 <= rate <= 0.5:
        out["tax_rate"] = round(rate, 4)
        out["tax_source"] = f"IncomeTaxExpenseBenefit / {pre['concept'].split(':')[1]} FY ending {pre['end']}"
    else:
        out["missing"].append("tax rate" + (f" (the tagged figures give {rate:.1%}, not usable)" if rate is not None
                                            else ""))
    return out


# ---------------------------------------------------------------- notes as readable text
def page_markdown(page, years=None):
    cols = page["columns"]
    head = " | ".join((c["group"] + " " if c["group"] else "") + c["date"] for c in cols)
    lines = [f"### {page['short_name']}", f"{page['url']}  ", f"_{page['title']}_", "",
             f"| Line | {head} |", "|---" * (len(cols) + 1) + "|"]
    for r in page["rows"]:
        vals = " | ".join("" if v is None else f"{v:,.2f}".rstrip("0").rstrip(".") for v in r["values"])
        lab = f"**{r['label']}**" if r["header"] else r["label"]
        lines.append(f"| {lab} | {vals} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main
DEMO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "demo")


class NotDone(Exception):
    """The time budget ran out; finished fetches are saved and a rerun carries on."""


class Work:
    """Each slow fetch is one unit, saved to OUTDIR/.cache/ when it finishes. A rerun loads finished units."""

    def __init__(self, outdir, budget):
        self.dir = os.path.join(outdir, ".cache")
        os.makedirs(self.dir, exist_ok=True)
        self.t0, self.budget = time.monotonic(), budget

    def __call__(self, key, fn, deps=None):
        # v1.21 (review, Dec 13 2026): a unit is reused only for the inputs it was fetched with. The names used to
        # be `company`, `facts`, `prices_T`, `capital_T`, so a rerun on the same day with another --cik or another
        # price snapshot kept the first filer and the first price, and the debt-to-equity ratio built on them.
        # `deps` (the filer, the history window, the snapshot's digest, the price) is part of the file name.
        if deps is not None:
            key = f"{key}_{hashlib.sha256(json.dumps(deps, sort_keys=True, default=str).encode()).hexdigest()[:12]}"
        path = os.path.join(self.dir, re.sub(r"[^A-Za-z0-9._-]", "_", key) + ".json")
        # filings and releases are fixed by their accession number; everything else (prices, facts, rates) is reused
        # only on the day it was fetched, so a new run never picks up an older day's data
        fixed = key.startswith(("filing_", "release_", "risk_"))
        if os.path.exists(path) and (fixed or dt.date.fromtimestamp(os.path.getmtime(path)) == dt.date.today()):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        if self.budget and time.monotonic() - self.t0 > self.budget:
            raise NotDone(key)
        val = fn()
        if isinstance(val, dict) and "error" in val:      # a failure is reported, never saved as data
            return val
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(val, fh, default=str)
        os.replace(path + ".tmp", path)
        return val


def snapshot_digest(snapshot):
    """The price snapshot's identity for cache names: None for live prices, else a digest of its whole content."""
    if snapshot is None:
        return None
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()[:16]


def use_demo(t, outdir):
    """Copy the demo pack into OUTDIR and mark it as one (draft_model.py then values the model at the pack's price
    date). Returns False when the skill has no pack for this ticker."""
    src = os.path.join(DEMO_DIR, t)
    if not os.path.isfile(os.path.join(src, "pull.json")):
        return False
    shutil.copytree(src, outdir, dirs_exist_ok=True)
    with open(os.path.join(outdir, "pull.json"), encoding="utf-8") as fh:
        pull = json.load(fh)
    with open(os.path.join(outdir, "market.json"), encoding="utf-8") as fh:
        companies = json.load(fh)["companies"]
    price_date = companies[t]["last_date"]
    pull.update(data_source=f"demo pack (prices as of {price_date})", demo_pack=True, price_date=price_date)
    with open(os.path.join(outdir, "pull.json"), "w", encoding="utf-8") as fh:
        json.dump(pull, fh, indent=1)
    peers = [k for k in companies if k != t]
    print(f"{t}: demo pack from {pull.get('pulled', '?')[:10]} (SEC filings, XBRL facts, FRED series, price snapshot "
          f"as of {price_date}; peers {','.join(peers)})")
    print(f"wrote {outdir}/pull_report.md")
    return True


def company_unit(t, cik=None):
    """v1.16 (XOM live): the ticker list pointed XOM at a new holding company with no annual report, and with no
    way to name the right filer both runs patched the script and pulled three to eight times. `--cik` names the
    filer; without it, a filer with no 10-K is replaced by the one of the same name that has them."""
    if cik:
        title = t
        sub, rows = filing_list(cik)
        title = sub.get("name") or t
    else:
        cik, title = cik_for(t)
        sub, rows = filing_list(cik)
        if not any(r["form"] == "10-K" for r in rows):
            key = re.sub(r"[^a-z0-9]", "", title.lower())[:8]
            data = fetch_json("https://www.sec.gov/files/company_tickers.json")
            seen, tried = {str(cik)}, []
            for row in data.values():
                c2 = str(row["cik_str"])
                if c2 in seen or re.sub(r"[^a-z0-9]", "", row["title"].lower())[:8] != key:
                    continue
                seen.add(c2)
                tried.append(f"{row['title']} (CIK {c2})")
                sub2, rows2 = filing_list(c2)
                if any(r["form"] == "10-K" for r in rows2):
                    print(f"{t}: the ticker list names {title} (CIK {cik}), which has filed no 10-K; using "
                          f"{row['title']} (CIK {c2}), the filer of the same name with annual reports. To choose "
                          f"another, run again with --cik.")
                    cik, title, sub, rows = c2, row["title"], sub2, rows2
                    break
                if len(tried) >= 4:
                    break
            else:
                pass
            if not any(r["form"] == "10-K" for r in rows):
                # v1.17 (XOM live, second round): the older filer is not in the ticker list at all, so the search
                # above found nothing and both runs pulled twice. EDGAR's company search lists every filer by name.
                try:
                    word = re.sub(r"[^A-Za-z0-9 ]", " ", title).split()[0]
                    # v1.20 (XOM live, third round): the ticker list names "ExxonMobil Holdings Corp" and the filer
                    # with the annual reports is "EXXON MOBIL CORP". EDGAR matches names from their first letters,
                    # so a search for "ExxonMobil" never reached it and both runs pulled twice. A name written as
                    # one word is also searched by its first part ("Exxon").
                    parts = re.findall(r"[A-Z][a-z]+|[A-Z]+(?![a-z])|[a-z]+|\d+", word)
                    words = [w for w in dict.fromkeys([word] + ([parts[0]] if len(parts) > 1 else []))
                             if len(w) >= 3]
                    ciks = []
                    for w in words:
                        atom = fetch_text("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&company="
                                          + urllib.parse.quote(w) + "&type=10-K&dateb=&owner=include&count=40"
                                          "&output=atom")
                        ciks += re.findall(r"<cik>0*(\d+)</cik>", atom, re.I)
                    best = None
                    for c2 in dict.fromkeys(ciks):
                        if c2 in seen or len(seen) > 12:
                            continue
                        seen.add(c2)
                        sub2, rows2 = filing_list(c2)
                        nm2 = str(sub2.get("name") or "")
                        if re.sub(r"[^a-z0-9]", "", nm2.lower())[:8] != key:
                            continue
                        tried.append(f"{nm2} (CIK {c2})")
                        k10 = [r["filingDate"] for r in rows2 if r["form"] == "10-K"]
                        if k10 and (best is None or max(k10) > best[0]):
                            best = (max(k10), c2, nm2, sub2, rows2)
                    if best:
                        print(f"{t}: the ticker list names {title} (CIK {cik}), which has filed no 10-K; using "
                              f"{best[2]} (CIK {best[1]}), found by name on EDGAR, latest 10-K filed {best[0]}. To "
                              f"choose another, run again with --cik.")
                        cik, title, sub, rows = best[1], best[2], best[3], best[4]
                except Exception as err:       # noqa: BLE001 - the message below then asks for --cik
                    tried.append(f"EDGAR name search failed ({type(err).__name__})")
            if not any(r["form"] == "10-K" for r in rows):
                raise SystemExit(f"{t}: {title} (CIK {cik}) has filed no 10-K"
                                 + (f"; also tried {', '.join(tried)}" if tried else "")
                                 + ". Find the operating company's CIK on sec.gov and run again with --cik NUMBER "
                                   "(do not edit the scripts).")
    keep = ("form", "reportDate", "filingDate", "accessionNumber", "primaryDocument", "items")
    return {"cik": cik, "title": title,
            "sub": {k: sub.get(k) for k in ("name", "sic", "sicDescription", "exchanges", "fiscalYearEnd")},
            "filings": [{k: r.get(k) for k in keep} for r in rows if r["form"] in ("10-K", "10-Q", "8-K")]}


def fiscal_years(ends, latest_label=None):
    """{period end: fiscal year}, one label per 10-K and no label twice. v1.13: the label used to come from the
    `fy` field SEC attaches to each filing, which for a January year-end (Salesforce) gave two 10-Ks the same year
    and dropped one. Now only the latest 10-K's label is read (the company's own: Salesforce calls the year ended
    January 2026 fiscal 2026), kept when it is the year of the period end or the year before, and every earlier
    10-K counts back from it by the years between the period ends."""
    ends = sorted(set(ends), reverse=True)
    if not ends:
        return {}
    d0 = dt.date.fromisoformat(ends[0])
    fy0 = int(latest_label) if latest_label and int(latest_label) in (d0.year - 1, d0.year) else d0.year
    return {e: fy0 - round((d0 - dt.date.fromisoformat(e)).days / 365.25) for e in ends}


def facts_unit(cik, tenks, years):
    """Fiscal-year labels for each 10-K (from the filing's own XBRL), then the annual facts for those years."""
    company_facts = fetch_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
    fy_of_accn = {}
    for body in company_facts["facts"].get("dei", {}).values():
        for es in body["units"].values():
            for e in es:
                if e.get("form") == "10-K":
                    fy_of_accn.setdefault(e["accn"], e.get("fy"))
    fy_by_end = fiscal_years([k["reportDate"] for k in tenks], fy_of_accn.get(tenks[0]["accessionNumber"]))
    fy_by_end = dict(sorted(fy_by_end.items(), key=lambda kv: kv[0], reverse=True)[:years + 1])
    entity, facts = annual_facts(company_facts, fy_by_end)
    latest = tenks[0]["accessionNumber"]
    cover = [dict(e) for u in company_facts["facts"].get("dei", {}).get("EntityCommonStockSharesOutstanding",
                                                                         {}).get("units", {}).values()
             for e in u if e.get("accn") == latest]
    cover_shares = ({"shares": sum(e["val"] for e in cover), "as_of": cover[0]["end"], "accession": latest}
                    if cover else None)
    return {"fy_by_end": fy_by_end, "entity": entity, "facts": facts, "cover_shares": cover_shares}


def risk_unit(cik, k):
    """v2.1: the risk sections of one 10-K (Item 1A risk factors, Item 7A market risk, Item 3 legal proceedings),
    read from its main document. One fetch; the text is kept in the cache and written as risk_10-K_FY<year>.md."""
    import risk_text
    url = archive(cik, k["accessionNumber"], k["primaryDocument"])
    try:
        sec = risk_text.sections(fetch_text(url))
    except urllib.error.HTTPError as err:
        return {"error": f"HTTP {err.code}", "url": url}
    return {"url": url, "sections": sec}


def release_unit(cik, f):
    try:
        url, text = release_exhibit(cik, f["accessionNumber"])
    except urllib.error.HTTPError:
        url, text = None, None
    return {"url": url, "text": text}


def prices_unit(tk, start, snapshot):
    """Daily (or month-end) closes: from a price snapshot file when given, else Nasdaq, else Yahoo Finance."""
    if snapshot is not None:
        rec = snapshot["companies"].get(tk)
        if not rec:
            return {"error": f"not in the price snapshot ({snapshot.get('source', '')})"}
        return {"url": rec.get("url") or snapshot.get("source", ""), "closes": dict(sorted(rec["closes"].items())),
                "source": "price snapshot"}
    tried = []
    for name, fn in PRICE_SOURCES:
        try:
            url, closes = fn(tk, start)
        except (urllib.error.URLError, OSError, http.client.HTTPException, json.JSONDecodeError) as err:
            tried.append(f"{name}: {err}")
            continue
        if closes:
            return {"url": url, "closes": closes, "source": name, "tried": tried}
        tried.append(f"{name}: no prices returned")
    return {"error": "prices unavailable (" + "; ".join(tried) + ")"}


def capital_unit(tk, cik, price, date):
    try:
        return capital_structure(tk, cik or cik_for(tk)[0], price, date)
    except (SystemExit, urllib.error.HTTPError) as err:
        return {"error": f"capital structure unavailable ({err})"}


def main(argv=None):
    global SEC_UA
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ticker")
    ap.add_argument("outdir")
    ap.add_argument("--peers", default="", help="comma-separated peer tickers for comparable betas")
    ap.add_argument("--source", choices=("auto", "demo", "live"), default="auto")
    ap.add_argument("--user-agent", default="", help='for SEC: "Name email@example.com"')
    ap.add_argument("--budget", type=float, default=100, help="seconds before a call stops starting new fetches")
    ap.add_argument("--prices", default="", help="price snapshot JSON to use instead of Nasdaq")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--cik", default="", help="SEC filer number, when the ticker list names the wrong filer")
    a = ap.parse_args(argv)
    t, years = a.ticker.upper(), a.years
    os.makedirs(a.outdir, exist_ok=True)

    # v1.13: live SEC data is the default. `auto` used to take a demo pack whenever the skill shipped one for the
    # ticker, so COST and CAT were valued on a Dec 3 price snapshot while SEC was reachable (Dec 8 2026). A demo
    # pack is now used only when asked for (--source demo), or under `auto` when SEC cannot be reached, and says so.
    if a.source == "demo":
        if use_demo(t, a.outdir):
            if a.peers:
                print("note: the demo pack has its own peers; for other peers rerun with --source live")
            print("DONE")
            return 0
        have = sorted(os.listdir(DEMO_DIR)) if os.path.isdir(DEMO_DIR) else []
        print(f"{t}: no demo pack (packs: {', '.join(have) or 'none'})")
        return 4
    if a.source == "auto" and os.path.isfile(os.path.join(DEMO_DIR, t, "pull.json")):
        down = [h for h in preflight() if "sec.gov" in h]
        if down and use_demo(t, a.outdir):
            print(f"DEMO PACK USED, NOT LIVE DATA: SEC ({', '.join(down)}) cannot be reached from this machine, so "
                  f"{t} runs on the pack shipped with the skill (old prices and filings). Say so in the summary, "
                  f"and ask the user to open claude.ai Settings > Capabilities, select Manage beside \"Allowed "
                  f"websites\" and choose \"Any website\" (or add www.sec.gov and data.sec.gov) for a live run.")
            print("DONE")
            return 0
    SEC_UA = a.user_agent.strip() or SEC_UA
    if not re.search(r"\S+@\S+\.\S+", SEC_UA):
        print("SEC requires a User-Agent that names who is asking, with an email address. Run again with\n"
              '  --user-agent "Your Name your.email@example.com"   (or set SEC_USER_AGENT)')
        return 2
    snapshot = None
    if a.prices:
        with open(a.prices, encoding="utf-8") as fh:
            snapshot = json.load(fh)
    blocked = preflight()
    if blocked:
        sec_down = [h for h in blocked if "sec.gov" in h]
        print(f"{t}: this machine cannot reach: {', '.join(blocked)}.")
        # v1.19: the words on the settings screen (checked Dec 9 2026)
        print("FIX (the user, once): in claude.ai open Settings > Capabilities. Turn on \"Use the internet while "
              "making files\", select Manage beside \"Allowed websites\" and choose \"Any website\" (or add these "
              "sites: " + ", ".join(PROBES) + "). Then run the same command again.")
        if sec_down:
            print("Until then: path C. The user uploads the 10-K .htm files and scripts/ingest_10k.py reads them.")
            print("NETWORK ERROR")
            return 5
        print("Prices or FRED did not answer the first try: the pull goes on and its last line says what is "
              "really missing (a source that answers later is not reported blocked).")
    if preflight.logo_blocked:
        print("LOGO: the logo host (upload.wikimedia.org) is blocked here. Do not try to download a logo: leave "
              "`brand.logo` empty; the Cover shows the name in the brand colour.")
    os.makedirs(os.path.join(a.outdir, "releases"), exist_ok=True)
    work = Work(a.outdir, a.budget)
    try:
        return assemble(a, t, years, work, snapshot)
    except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException) as err:
        host = getattr(err, "failed_url", "") or getattr(err, "url", "") or ""
        name = urllib.parse.urlparse(host).netloc or host
        if name and "sec.gov" not in name:
            # v1.21: a source other than SEC failed; the filings are not the problem and are not asked for again
            print(f"{t}: {name} did not answer ({err}). SEC answered: the filings fetched so far are saved and are "
                  f"not fetched again.\nRun the same command again to finish the pull. Do not upload 10-Ks for "
                  f"this; path C is only for a machine that cannot reach SEC.")
            print("NOT DONE: run the same command again to continue")
            return 3
        print(f"{t}: CANNOT REACH SEC EDGAR from this machine ({err} {host}).\n"
              "Finished fetches are saved; nothing was filled in. Either run the same command again later, or use\n"
              "path C: the user uploads the 10-K .htm files and scripts/ingest_10k.py reads them.")
        print("NETWORK ERROR")
        return 5
    except NotDone as nd:
        done = len([n for n in os.listdir(work.dir) if n.endswith(".json")])
        print(f"{t}: {done} fetches saved in {work.dir}; stopped before {nd} to stay within --budget {a.budget:g}s")
        print("NOT DONE: run the same command again to continue")
        return 3


def prefetch(a, t, cik, pick, filings, latest_k, work, snapshot, today):
    """Fetch every slow unit at once in threads (speed: the AMZN pull took 74 s one fetch at a time). Each unit
    lands in the cache; the sequential pass in assemble() then reads them, and redoes any that failed here so errors
    surface there as before."""
    from concurrent.futures import ThreadPoolExecutor
    start = (today.replace(day=1) - dt.timedelta(days=int(365.25 * 5) + 62)).isoformat()
    jobs = []
    for i, k in enumerate(pick):
        jobs.append((f"filing_{k['accessionNumber']}",
                     lambda k=k, i=i: filing_reports(cik, k["accessionNumber"], want_details=(i <= 1))))
    jobs.append((f"risk_{pick[0]['accessionNumber']}", lambda: risk_unit(cik, pick[0])))     # v2.1
    tenqs = sorted([f for f in filings if f["form"] == "10-Q" and f["reportDate"] > latest_k["reportDate"]],
                   key=lambda f: f["reportDate"], reverse=True)
    if tenqs:
        q = tenqs[0]
        jobs.append((f"filing_{q['accessionNumber']}",
                     lambda q=q: filing_reports(cik, q["accessionNumber"], want_details=True)))
    for f in [f for f in filings if f["form"] == "8-K" and "2.02" in (f.get("items") or "")][:4]:
        jobs.append((f"release_{f['accessionNumber']}", lambda f=f: release_unit(cik, f)))
    jobs.append(("index_SP500", lambda: index_unit(start), [start]))
    jobs.append(("yield_10y", lambda: yield_unit(today), [today.isoformat()]))
    peers = [p.strip().upper() for p in a.peers.split(",") if p.strip()]

    snap = snapshot_digest(snapshot)

    def chain(tk):
        px = work(f"prices_{tk}", lambda: prices_unit(tk, start, snapshot), deps=[tk, start, snap])
        if "error" not in px:
            last = max(px["closes"])
            work(f"capital_{tk}", lambda: capital_unit(tk, cik if tk == t else None, px["closes"][last], last),
                 deps=[tk, cik if tk == t else None, px["closes"][last], last])
    for tk in [t] + peers:
        jobs.append((None, lambda tk=tk: chain(tk)))

    def run(job):
        key, fn, deps = (tuple(job) + (None,))[:3]
        try:
            work(key, fn, deps=deps) if key else fn()
        except Exception:                 # noqa: BLE001  (the sequential pass reports it)
            pass
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(run, jobs))


def assemble(a, t, years, work, snapshot):
    missing = []
    today = dt.date.today()
    co = work("company", lambda: company_unit(t, getattr(a, "cik", "") or None),
              deps=[t, str(getattr(a, "cik", "") or "").lstrip("0") or None])
    cik, title, sub, filings = co["cik"], co["title"], co["sub"], co["filings"]
    tenks = sorted([f for f in filings if f["form"] == "10-K"], key=lambda f: f["reportDate"], reverse=True)
    if not tenks:
        raise SystemExit(f"{t}: no 10-K filings")
    latest_k = tenks[0]
    latest_cover = None
    print(f"{t}: CIK {cik}, {sub['name']}; latest 10-K for {latest_k['reportDate']} filed {latest_k['filingDate']}")
    fx = work("facts", lambda: facts_unit(cik, tenks, years), deps=[str(cik), years, tenks[0]["accessionNumber"]])
    fy_by_end, entity, facts, cover_shares = fx["fy_by_end"], fx["entity"], fx["facts"], fx["cover_shares"]
    hist_years = sorted(fy_by_end.values())[-years:]

    # 10-Ks to read: the latest, two back and four back (three years of IS/CF each, two of BS)
    pick = [tenks[i] for i in (0, 2, 4) if i < len(tenks)]
    prefetch(a, t, cik, pick, filings, latest_k, work, snapshot, today)
    statements, notes = {}, []
    risk_file, registrant = None, None
    for i, k in enumerate(pick):
        fy = fy_by_end.get(k["reportDate"], k["reportDate"][:4])
        rep = work(f"filing_{k['accessionNumber']}",
                   lambda k=k, i=i: filing_reports(cik, k["accessionNumber"], want_details=(i <= 1)))
        if i == 0 and rep.get("registrant_name"):
            registrant = rep["registrant_name"]
        if i == 0 and rep.get("cover"):
            latest_cover = dict(rep["cover"])
            ok_sh = sane_shares(latest_cover, (cover_shares or {}).get("shares"))
            if ok_sh is None:
                print(f"cover page share count {latest_cover.get('shares')} fits no scale of the XBRL figure "
                      f"{(cover_shares or {}).get('shares')}; not used")
                latest_cover = None
            else:
                latest_cover["shares"] = ok_sh
        if i == 0 and latest_cover:
            if not cover_shares or abs(cover_shares["shares"] - latest_cover["shares"]) > 0.02 * latest_cover["shares"]:
                cover_shares = {"shares": latest_cover["shares"], "as_of": latest_cover.get("as_of_text", ""),
                                "accession": k["accessionNumber"], "classes": latest_cover["classes"]}
        statements[f"10-K FY{fy}"] = {"accession": k["accessionNumber"], "period_end": k["reportDate"],
                                      "filed": k["filingDate"], "fiscal_year": fy,
                                      "url": archive(cik, k["accessionNumber"], k["primaryDocument"]),
                                      "statements": rep["statements"]}
        missing += [f"10-K FY{fy}: page did not load: {x}" for x in rep["failed"]]
        print(f"  10-K FY{fy}: statements {sorted(rep['statements'])}; detail tables {len(rep['details'])}")
        for need in ("IS", "BS", "CF"):
            if need not in rep["statements"]:
                missing.append(f"10-K FY{fy}: no {need} statement page found")
        if i <= 1:
            with open(os.path.join(a.outdir, f"notes_10-K_FY{fy}.md"), "w", encoding="utf-8") as fh:
                fh.write(f"# {sub['name']} 10-K FY{fy}: statements and detail tables\n\n")
                for page in list(rep["statements"].values()) + rep["details"]:
                    fh.write(page_markdown(page) + "\n")
            notes.append(f"notes_10-K_FY{fy}.md")
        if i == 0:
            # v2.1: the latest 10-K's risk factors, market risk and legal proceedings, for the risk sheets
            import risk_text
            try:
                rk = work(f"risk_{k['accessionNumber']}", lambda k=k: risk_unit(cik, k))
            except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException) as err:
                rk = {"error": str(err), "url": archive(cik, k["accessionNumber"], k["primaryDocument"])}
            if "error" in rk:
                missing.append(f"10-K FY{fy}: the risk sections could not be read ({rk['error']}); read Item 1A, "
                               f"Item 7A and Item 3 at {rk.get('url')}")
            else:
                name = f"risk_10-K_FY{fy}.md"
                text, rf = risk_text.markdown(rk["sections"], sub["name"], fy, rk["url"])
                with open(os.path.join(a.outdir, name), "w", encoding="utf-8") as fh:
                    fh.write(text)
                risk_file = dict(rf, file=name, url=rk["url"], notes=rk["sections"].get("notes") or [])
                print(f"  10-K FY{fy}: risk sections {', '.join(rf['items']) or 'none found'}; {rf['captions']} risk "
                      f"factors by caption -> {name} (the captions and Items 7A and 3 are its first "
                      f"{rf['top_lines']} lines)")
                if "1A" not in rf["items"]:
                    missing.append(f"10-K FY{fy}: Item 1A (risk factors) was not found in the main document; read "
                                   f"it at {rk['url']}")

    tenqs = sorted([f for f in filings if f["form"] == "10-Q" and f["reportDate"] > latest_k["reportDate"]],
                   key=lambda f: f["reportDate"], reverse=True)
    if tenqs:
        q = tenqs[0]
        rep = work(f"filing_{q['accessionNumber']}",
                   lambda: filing_reports(cik, q["accessionNumber"], want_details=True))
        if rep.get("cover"):
            c2 = dict(rep["cover"])
            ok2 = sane_shares(c2, (cover_shares or {}).get("shares"))
            if ok2 is not None:
                c2["shares"] = ok2
                latest_cover = c2
        statements[f"10-Q {q['reportDate']}"] = {"accession": q["accessionNumber"], "period_end": q["reportDate"],
                                                 "filed": q["filingDate"],
                                                 "url": archive(cik, q["accessionNumber"], q["primaryDocument"]),
                                                 "statements": rep["statements"]}
        missing += [f"10-Q {q['reportDate']}: page did not load: {x}" for x in rep["failed"]]
        name = f"notes_10-Q_{q['reportDate']}.md"
        with open(os.path.join(a.outdir, name), "w", encoding="utf-8") as fh:
            fh.write(f"# {sub['name']} 10-Q for the period ending {q['reportDate']}\n\n")
            for page in list(rep["statements"].values()) + rep["details"]:
                fh.write(page_markdown(page) + "\n")
        notes.append(name)
        print(f"  10-Q {q['reportDate']}: statements {sorted(rep['statements'])}; detail tables {len(rep['details'])}")

    # earnings releases (8-K item 2.02, exhibit 99.1)
    releases = []
    for f in [f for f in filings if f["form"] == "8-K" and "2.02" in (f.get("items") or "")][:4]:
        r = work(f"release_{f['accessionNumber']}", lambda f=f: release_unit(cik, f))
        if r["url"]:
            name = f"releases/{f['filingDate']}_{f['accessionNumber'][-6:]}_ex99-1.txt"   # two can share a date
            with open(os.path.join(a.outdir, name), "w", encoding="utf-8") as fh:
                fh.write(f"{r['url']}\n\n{r['text']}")
            releases.append({"filed": f["filingDate"], "url": r["url"], "file": name})
    print(f"  earnings releases: {[r['filed'] for r in releases]}")
    if not releases:
        missing.append("no earnings-release exhibit (8-K item 2.02, EX-99.1) found")
    print(f"  XBRL facts: {len(facts)} concepts across {sorted(set(fy_by_end.values()))}")

    # market data
    start = (today.replace(day=1) - dt.timedelta(days=int(365.25 * 5) + 62)).isoformat()
    ix = work("index_SP500", lambda: index_unit(start), deps=[start])
    ry = work("yield_10y", lambda: yield_unit(today), deps=[today.isoformat()])
    sp_url, sp = ix.get("url"), ix.get("values") or {}
    rf_url, rf = ry.get("url"), ry.get("values") or {}
    if "error" in ix:
        missing.append(ix["error"])
        print(f"  {ix['error']}. Betas cannot be computed without the index; the filings and prices are saved.")
    elif ix.get("tried"):
        print(f"  S&P 500 closes from {ix['source']} after {'; '.join(ix['tried'])}")
    rf_date = max(rf) if rf else None
    market = {"risk_free": {"series": ry.get("series", "DGS10"), "date": rf_date,
                            "value": rf[rf_date] / 100 if rf_date else None, "url": rf_url,
                            "source": ry.get("source"), "tried": ry.get("tried") or []},
              "sp500": {"series": "SP500", "url": sp_url, "source": ix.get("source"),
                        "first": min(sp) if sp else None,
                        "last": max(sp) if sp else None,
                        "monthly_closes": {k: v for k, v in sorted(month_ends(sp).values())} if sp else {}},
              "companies": {}}
    if snapshot is not None:
        market["price_snapshot"] = {k: snapshot.get(k) for k in ("source", "as_of", "note")}
    try:        # v1.17: today's premium, read here so every run has the same figure whatever web tool it has
        if a.source != "demo":
            market["erp_today"] = work("damodaran_home", lambda: implied_premium(fetch_text(DAMODARAN_HOME, WEB_UA)))
    except Exception as err:           # noqa: BLE001 - the run then looks it up itself (SKILL.md, rule 0.26)
        market["erp_today"] = None
        print(f"Damodaran's page did not answer ({type(err).__name__}); look the premium up yourself")
    if not rf_date:
        missing.append(ry.get("error") or "10-year Treasury yield (FRED DGS10)")
    peers = [p.strip().upper() for p in a.peers.split(",") if p.strip()]
    for tk in [t] + peers:
        px = work(f"prices_{tk}", lambda tk=tk: prices_unit(tk, start, snapshot),
                  deps=[tk, start, snapshot_digest(snapshot)])
        if "error" in px:
            missing.append(f"{tk}: {px['error']}")
            continue
        closes = px["closes"]
        last = max(closes)
        rec = {"price_url": px["url"], "price_source": px.get("source", "Nasdaq"), "last_close": closes[last],
               "last_date": last,
               "beta_60m": beta(closes, sp) if sp else None,
               "monthly_closes": {k: v for k, v in sorted(month_ends(closes).values())}}
        cs = work(f"capital_{tk}", lambda tk=tk: capital_unit(tk, cik if tk == t else None, closes[last], last),
                  deps=[tk, cik if tk == t else None, closes[last], last])
        if "error" in cs:
            missing.append(f"{tk}: {cs['error']}")
        else:
            ref_m = cs.get("shares_m")
            if tk == t and latest_cover and latest_cover.get("shares") and ref_m \
                    and sane_shares(latest_cover, ref_m * 1e6) is None:
                print(f"cover page share count {latest_cover['shares']:,.0f} is far from the market data's "
                      f"{ref_m:,.1f} million; the market figure is kept")
            elif tk == t and latest_cover and latest_cover.get("shares"):
                sh_m = (sane_shares(latest_cover, ref_m * 1e6 if ref_m else None) or latest_cover["shares"]) / 1e6
                cs["shares_m"] = sh_m
                cs["shares_source"] = (f"cover page of the latest filing ({latest_cover.get('as_of_text', '')}; "
                                       f"{latest_cover['classes']} share class(es) added): {latest_cover['url']}")
                cs["market_cap_musd"] = sh_m * closes[last]
                cs["missing"] = [m_ for m_ in cs.get("missing", []) if "shares outstanding" not in m_]
                if cs.get("debt_musd") is not None and cs["market_cap_musd"]:
                    cs["debt_to_equity"] = round(cs["debt_musd"] / cs["market_cap_musd"], 4)
            rec["capital_structure"] = cs
        market["companies"][tk] = rec
        b = rec["beta_60m"]
        fell = f" after {'; '.join(px['tried'])}" if px.get("tried") else ""
        print(f"  {tk}: close {closes[last]:.2f} on {last} from {rec['price_source']}{fell}; 60-month beta "
              f"{b['beta'] if b else 'n/a'}")

    pull = {"ticker": t, "cik": cik, "name": sub["name"], "registrant_name": registrant, "sec_title": title,
            "entity": entity,
            "sic": sub.get("sic"), "sic_description": sub.get("sicDescription"), "exchanges": sub.get("exchanges"),
            "fiscal_year_end": f"{sub['fiscalYearEnd'][:2]}-{sub['fiscalYearEnd'][2:]}" if sub.get("fiscalYearEnd")
            else None, "pulled": dt.datetime.now().isoformat(timespec="minutes"), "history_years": hist_years,
            "data_source": "live: SEC EDGAR, FRED, prices from " + ", ".join(sorted(
                {r["price_source"] for r in market["companies"].values()}) or ["none"]),
            "fiscal_year_by_period_end": fy_by_end,
            "ten_ks": [{"fiscal_year": fy_by_end.get(k["reportDate"]), "period_end": k["reportDate"],
                        "filed": k["filingDate"], "accession": k["accessionNumber"],
                        "url": archive(cik, k["accessionNumber"], k["primaryDocument"])} for k in tenks[:years + 1]],
            "statement_filings": {k: {x: v[x] for x in ("accession", "period_end", "filed", "url")}
                                  for k, v in statements.items()},
            "releases": releases, "notes_files": notes, "risk_file": risk_file,
            "facts_url": f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json",
            "cover_shares": cover_shares}
    missing += [f"{tk}: {m}" for tk, rec in market["companies"].items()
                for m in rec.get("capital_structure", {}).get("missing", [])]
    pull["missing"] = missing
    for name, obj in (("statements.json", statements), ("facts.json", facts), ("market.json", market),
                      ("pull.json", pull)):
        with open(os.path.join(a.outdir, name), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1, default=str)
    write_report(a.outdir, t, sub, cik, pull, hist_years, statements, releases, market, rf_date, missing)
    print(f"wrote {a.outdir}/pull_report.md; {len(missing)} item(s) missing")
    if rf_date and ry.get("source") == "FRED":
        print(f"FRED answered: 10-year Treasury {market['risk_free']['value']:.2%} on {rf_date}. Use it; do not look "
              f"the yield up again.")
    elif rf_date:
        print(f"FRED did not answer ({'; '.join(ry.get('tried') or [])}). The 10-year Treasury yield "
              f"{market['risk_free']['value']:.2%} on {rf_date} comes from the U.S. Treasury's own daily yield curve "
              f"feed, the series FRED republishes as DGS10. Use it; do not look the yield up again.")
    else:
        print(f"YIELD MISSING: {ry.get('error')}. Only the yield is missing: the SEC filings, facts and prices are "
              f"saved and complete, so do not pull again and do not ask for 10-K uploads. Cite the 10-year Treasury "
              f"yield and its date from treasury.gov or a market data page (one lookup) and write it under set: "
              f"cost_of_equity.risk_free_rate and cost_of_equity.risk_free_source.")
    et = market.get("erp_today")
    if et:
        print(f"PREMIUM: Damodaran's implied premium {et['value']:.2%} as of {et['asof']} is in the draft "
              f"(erp_today, with its quote). Use it; do not look it up again.")
    elif a.source != "demo":
        print("PREMIUM: Damodaran's page could not be read from here (Settings > Capabilities > Allowed websites: \"Any website\", or add pages.stern.nyu.edu; or look the figure "
              "up with any web tool: the first of the five, 'Trailing 12 month, with adjusted payout').")
    print("DONE")
    return 0


def write_report(outdir, t, sub, cik, pull, hist_years, statements, releases, market, rf_date, missing):
    report = [f"# Data pull: {sub['name']} ({t})", "", f"Pulled {pull['pulled']} ({pull['data_source']}). CIK {cik}. "
              f"Fiscal year ends {pull['fiscal_year_end']}. History years: {hist_years}.", "",
              "## Filings read", ""]
    report += [f"- {k}: filed {v['filed']}, {', '.join(sorted(v['statements']))} — {v['url']}"
               for k, v in statements.items()]
    report += [f"- Earnings release filed {r['filed']} — {r['url']}" for r in releases]
    rf = pull.get("risk_file")
    if rf:                                   # v2.1
        report += ["", "## Risk sections (for the risk sheets, SKILL.md step 5)", "",
                   f"- `{rf['file']}`: 10-K items {', '.join(rf['items'])}; {rf['captions']} risk factors listed by "
                   f"caption. Read its first {rf['top_lines']} lines (the captions, Item 7A and Item 3); the full "
                   f"text of Item 1A follows, numbered the same way."]
        report += [f"- Note: {n}" for n in rf.get("notes") or []]
    report += ["", "## Market data", "",
               f"- 10-year Treasury ({market['risk_free'].get('source') or 'FRED'} "
               f"{market['risk_free'].get('series') or 'DGS10'}): {market['risk_free']['value']:.2%} on {rf_date}"
               + (f" (tried first: {'; '.join(market['risk_free']['tried'])})" if market["risk_free"].get("tried")
                  else "") if rf_date
               else "- 10-year Treasury: MISSING (" + "; ".join(market["risk_free"].get("tried") or []) + ")"]
    if market.get("price_snapshot"):
        ps = market["price_snapshot"]
        report.append(f"- Prices: snapshot as of {ps.get('as_of')} — {ps.get('source')}")
    for tk, rec in market["companies"].items():
        cs, b = rec.get("capital_structure", {}), rec["beta_60m"]
        de = f"D/E {cs['debt_to_equity']:.3f}" if cs.get("debt_to_equity") is not None else "D/E missing"
        tx = f"tax {cs['tax_rate']:.1%}" if cs.get("tax_rate") is not None else "tax missing"
        report.append(f"- {tk}: {rec['last_close']:.2f} on {rec['last_date']} ({rec.get('price_source', 'Nasdaq')}); "
                      f"60-month beta "
                      f"{b['beta'] if b else 'n/a'}; {de}; {tx}")
    report += ["", "## Missing (find these by hand, or leave them out with a reason)", ""]
    report += [f"- {m}" for m in missing] or ["- none"]
    report += ["", "## Not pulled by this script (Claude looks these up)", "",
               "- Company guidance and management commentary: earnings call transcript and investor presentation",
               "- S&P 500 forward P/E and expected EPS growth (FactSet Earnings Insight)",
               "- Consensus forward EPS and growth for the forward beta (cite the page; else forward beta unavailable)",
               "- Historical equity risk premium (Damodaran) — the method fixes it at 6.5%"]
    with open(os.path.join(outdir, "pull_report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(report) + "\n")


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("pull_data", lambda: main(),
                          os.path.dirname(os.path.abspath(sys.argv[2])) if len(sys.argv) > 2 else None))
