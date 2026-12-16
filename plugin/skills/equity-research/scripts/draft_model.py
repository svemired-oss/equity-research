"""Turn a data pull into a model file with five years of history filled by code. Step 2 of a run.

    python scripts/draft_model.py DATA_DIR MODEL.yaml [--review] [--smoke]

Reads what scripts/pull_data.py wrote and drafts the model file Claude then completes:
  - income statement, balance sheet and the 10-K cash flow statement (Reported Cash Flow), every line in the company's
    own words and order, history copied from the statement pages (no hand typing), restatements noted;
  - totals found by arithmetic (a line equal to the sum of the lines before it in every year) become `sum` lines,
    and keep the reported figures as `reported`, so the checker ties them;
  - each line carries its XBRL concept and, where SEC company facts has it, those figures as `reported`;
  - roles the checker and builder read (revenue, net income, shares, EPS, cash, equity lines);
  - cost of equity inputs from the pull (risk-free rate, price, betas, peer D/E and tax rates), each with a source;
  - every forecast call left empty for Claude: no forecast formula, no assumption values, no reason.

--review turns on review mode: the model file gets stop_1_approved / stop_2_approved, and the checker warns until a
person sets them. Without it the run has no stops (review_mode: false).

--smoke fills every forecast call with a placeholder (hold flat) so the draft can be built and checked end to end:
a pipeline test for a new ticker, never a model.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

import yaml

PER_SHARE = re.compile(r"PerShare|PerUnit", re.I)
# v1.20 (PG live): "Preferred Stock, Shares Authorized" (600 and 200) was read as money and summed into equity
SHARES = re.compile(r"NumberOf.*Shares|SharesOutstanding|SharesIssued|SharesAuthorized|WeightedAverage.*Shares|"
                    r"TreasuryStock\w*Shares$", re.I)
REVENUE = ("us-gaap:Revenues", "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "us-gaap:SalesRevenueNet",
           "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax", "us-gaap:RevenuesNetOfInterestExpense")
NET_INCOME = ("us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic")
PRETAX = ("us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
          "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquity"
          "MethodInvestments", "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic")
ROLES_IS = {"operating_income": ("us-gaap:OperatingIncomeLoss",), "pretax_income": PRETAX,
            "tax": ("us-gaap:IncomeTaxExpenseBenefit",),
            "shares_basic": ("us-gaap:WeightedAverageNumberOfSharesOutstandingBasic",),
            "shares_diluted": ("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",),
            "eps_diluted": ("us-gaap:EarningsPerShareDiluted", "us-gaap:EarningsPerShareBasicAndDiluted")}
ROLES_BS = {"cash": ("us-gaap:CashAndCashEquivalentsAtCarryingValue",
                     "us-gaap:CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "us-gaap:Cash"),
            "retained_earnings": ("us-gaap:RetainedEarningsAccumulatedDeficit",),
            "treasury_stock": ("us-gaap:TreasuryStockValue", "us-gaap:TreasuryStockCommonValue"),
            "apic": ("us-gaap:AdditionalPaidInCapital", "us-gaap:AdditionalPaidInCapitalCommonStock",
                     "us-gaap:CommonStocksIncludingAdditionalPaidInCapital")}
TOL = 1.5
FORECAST_YEARS = 7      # rule 0.16 (v2.5, Sravan: "Always 7 years")
DEBT = re.compile(r"^us-gaap:(LongTermDebt|DebtCurrent|ShortTermBorrowings|CommercialPaper|LongTermDebtNoncurrent|"
                  r"LongTermDebtCurrent|DebtLongtermAndShorttermCombinedAmount|LongTermDebtAndCapitalLease|"
                  r"OtherLongTermDebt|NotesPayable|NotesAndLoansPayable|LoansPayable|OtherShortTermBorrowings|"
                  r"ShortTermBankLoansAndNotesPayable|SeniorNotes|ConvertibleNotesPayable|LinesOfCreditCurrent)")


import rules as _rules_debt  # noqa: E402  (shared with the checker: what counts as a borrowing)


def norm(label):
    return re.sub(r"[^a-z0-9]+", " ", label.lower().replace("’", "'")).strip()


def norm_label(label):
    """Label for matching across filings: share counts and dates in a label change every year."""
    return re.sub(r"\s+", " ", re.sub(r"\d+", " ", norm(label))).strip()


def opposite(a, b):
    """An asset concept and a liability concept never share a line (Delta's net deferred tax flipped sides)."""
    a, b = a or "", b or ""
    return ("Asset" in a and "Liabilit" in b) or ("Liabilit" in a and "Asset" in b)


def parse_date(text):
    t = re.sub(r"\s+USD.*$|\s+shares.*$|\s+segment.*$", "", text.strip())
    for f in ("%b. %d, %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return dt.datetime.strptime(t, f).date()
        except ValueError:
            pass
    return None


def year_of(date, fy_by_end):
    """Fiscal year for a column date: exact period end, or within a week (52/53-week years)."""
    if date is None:
        return None
    for end, fy in fy_by_end.items():
        if abs((dt.date.fromisoformat(end) - date).days) <= 7:
            return fy
    return None


def scales(title):
    low = title.lower()
    usd = 0.001 if "$ in thousands" in low else 1000.0 if "$ in billions" in low else 1.0 if "$ in millions" in low \
        else 1e-6
    shares = 0.001 if "shares in thousands" in low else 1.0 if "shares in millions" in low else \
        1e-6 if "shares" in low else None
    return usd, shares


def share_factor(v, usd, sh):
    """v1.19 (MCD live): a page headed only '$ in Millions' gives its weighted-average shares in millions too
    (713.4), and they were read as 713 single shares: every share count came out a million times too small and the
    value per share at $218 million. When the page names no unit for shares, a figure under 100,000 is in the
    page's own unit (no listed company has that few shares); a larger one is single shares."""
    if sh is not None:
        return sh
    if v is None or abs(v) >= 1e5:
        return 1e-6
    return 0.001 if usd == 0.001 else 1.0


def single_shares(v, ref=None, like=None, lo=0.5, hi=2.0):
    """v1.23 (MCD live, December 13 2026): a share count from the XBRL facts, in single shares.

    McDonald's tags its weighted average share counts in millions (716.4, unit "shares") while its cover count
    (710,398,642) and its option exercises (1,700,000) are in single shares. The draft compared the cover count
    with 716.4, found them "more than 15% apart", put 716.4 in its place and wrote a year-end count of 0.001
    million. No one scale fits a company, so each figure is judged by itself:
      - `ref` is the same count known in single shares from another reading (net income / earnings per share for
        a weighted average, the cover for a year-end count): the scale (single shares, thousands or millions)
        that brings the figure within `lo` to `hi` of it is used;
      - otherwise a figure of 100,000 or more is single shares (no listed company has fewer);
      - a smaller one takes `like`, the scale the company's weighted average needed;
      - with nothing to go by, under 20,000 is millions (20 billion shares is more than any U.S. company has)
        and the rest thousands. The same rule as a statement page headed only "$ in Millions" (v1.19)."""
    if v is None:
        return None
    if ref:
        for k in (1.0, 1e3, 1e6):
            if lo <= abs(v) * k / abs(ref) <= hi:
                return v * k
    if abs(v) >= 1e5:
        return v
    if like:
        return v * like
    return v * (1e6 if abs(v) < 2e4 else 1e3)


def implied_shares(facts, year, eps_concept="us-gaap:EarningsPerShareDiluted"):
    """Net income / earnings per share for a year: the weighted average share count, in single shares."""
    ni = facts.get("us-gaap:NetIncomeLoss", {}).get(str(year))
    eps = facts.get(eps_concept, {}).get(str(year))
    if ni and eps and ni.get("val") and eps.get("val"):
        return abs(ni["val"] / eps["val"])
    return None


def year_end_shares(facts, last, cover, todo):
    """The year-end share count and last year's diluted weighted average, both in single shares, and the scale
    the weighted average was tagged in (1, 1,000 or 1,000,000). `cover` is the 10-K cover count in single shares."""
    def fact(concept):
        r = facts.get(concept, {}).get(str(last))
        return r["val"] if r else None
    shares = fact("us-gaap:CommonStockSharesOutstanding") or fact("dei:EntityCommonStockSharesOutstanding")
    cov = (cover or {}).get("shares")
    dil_raw = fact("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding")
    dil_w = single_shares(dil_raw, implied_shares(facts, last) or cov or (shares if shares and shares >= 1e5 else None))
    scale = round(dil_w / dil_raw) if dil_raw else 1
    shares = single_shares(shares, cov or dil_w, like=scale)
    if shares and cov and abs(shares - cov) > 0.10 * cov:
        # v1.13 (UPS): the tagged year-end figure was one share class (Class B 714M of 849M); the cover adds them
        todo.append(f"equity: the tagged year-end share count {shares / 1e6:,.1f}M is more than 10% from the 10-K "
                    f"cover total {cov / 1e6:,.1f}M (several share classes?); the cover total is used. Check it")
        shares = cov
    if shares is None and cover:
        shares = cover["shares"]
        todo.append(f"equity: year-end share count taken from the 10-K cover ({shares / 1e6:,.1f}M as of "
                    f"{cover['as_of']}), not the fiscal year-end; check the balance-sheet note")
    # v1.16 (UPS, NKE, XOM live): last line of defence. A count that is missing, or more than 15% from last year's
    # diluted weighted average, is one share class or a mis-tag; the weighted average stands in and says so.
    if dil_w and (not shares or abs(shares - dil_w) > 0.15 * dil_w):
        todo.append(f"equity: the year-end share count ({'none found' if not shares else f'{shares / 1e6:,.1f}M'}) "
                    f"does not fit last year's diluted weighted average {dil_w / 1e6:,.1f}M; the weighted average "
                    f"is used. Check the count on the 10-K cover")
        shares = dil_w
    return shares, dil_w, scale


RESTATED = re.compile(r"(revision of prior period|restatement|prior period).*adjustment|adjustment.*(revision|"
                      r"restatement)", re.I)
WORDS_OUT = {"net", "total", "and", "of", "the", "at", "cost"}


def join_relabelled(lines, years):
    """v1.19 (MCD live): when a company changes both the tag and the wording of a line ('Lease liability' with a
    standard tag to 'Current lease liability' with its own), nothing ties the two and the draft showed two half-empty
    lines, three checker failures a run. Two lines are one when they sit in the same section, cover different years
    with the older line ending where the newer begins, one label's words contain the other's, and the balance carries
    over (within half to double). The newer wording is kept."""
    def toks(ln):
        # v1.20 (PG live): 'Treasury stock (shares held: 2026 - 1,685.4; ...)' is 'Treasury Stock, Value' re-tagged;
        # what a label says in brackets is not part of its name
        return {w for w in norm_label(re.sub(r"\([^)]*\)", " ", ln["label"])).split() if w not in WORDS_OUT}
    joined = 0
    while True:
        cands, sec = [], 0
        section = {}
        for ln in lines:
            if ln["header"] and not ln.get("member"):
                sec += 1
            section[id(ln)] = sec
        body = [ln for ln in lines if not ln["header"] and ln["values"]]
        for a in body:
            for b in body:
                if a is b or a.get("member") != b.get("member"):
                    continue
                ya, yb = sorted(a["values"]), sorted(b["values"])
                if not ya or not yb or yb[-1] >= ya[0] or opposite(a.get("concept"), b.get("concept")):
                    continue            # b is the older line: all its years come before a's
                if years.index(ya[0]) - years.index(yb[-1]) != 1:
                    continue
                ta, tb = toks(a), toks(b)
                if not ta or not tb or not (ta <= tb or tb <= ta):
                    continue
                va, vb = a["values"][ya[0]], b["values"][yb[-1]]
                if not va or not vb or (va > 0) != (vb > 0) or not 0.5 <= abs(va / vb) <= 2.0:
                    continue
                near = abs(section[id(a)] - section[id(b)]) == 0
                cands.append((near, len(ta & tb) / len(ta | tb), -abs(lines.index(a) - lines.index(b)), id(a), a, b))
        if not cands:
            return joined
        _, score, _, _, a, b = max(cands, key=lambda c: c[:4])
        if score < 0.5:
            return joined
        for y, v in b["values"].items():
            a["values"][y] = v
            a["sources"][y] = b["sources"].get(y)
        a.setdefault("was", []).append(b["label"])
        lines.remove(b)
        joined += 1


# ---------------------------------------------------------------- merge one statement across 10-Ks
def merge(kind, statements, fy_by_end, years, src_of_filing, canon=None):
    """Lines in the latest filing's order; older filings fill earlier years; later filings win on overlap.
    canon maps a concept to another when a page has only the first (a company that drops its minority interest
    moves its cash-flow starting line from ProfitLoss to NetIncomeLoss)."""
    lines, index = [], {}
    filings = sorted([k for k in statements if k.startswith("10-K")], key=lambda k: statements[k]["period_end"],
                     reverse=True)
    owner = {}           # each year comes from the newest filing that reports it (its presentation wins)
    for fname in filings:
        page = statements[fname]["statements"].get(kind)
        for c in (page or {}).get("columns", []):
            y = year_of(parse_date(c["date"]), fy_by_end)
            if y in years:
                owner.setdefault(y, fname)
    for fname in filings:
        page = statements[fname]["statements"].get(kind)
        if not page:
            continue
        usd, sh = scales(page["title"])
        col_year = [year_of(parse_date(c["date"]), fy_by_end) for c in page["columns"]]
        rows = page["rows"]
        if canon:
            have = {r["concept"] for r in rows}
            rows = [dict(r, concept=canon[r["concept"]]) if r["concept"] in canon and canon[r["concept"]] not in have
                    else r for r in rows]
        # v1.19 (MCD live): the FY2023 balance sheet tags its three lease lines with a 'Revision of Prior Period,
        # Adjustment' member, so they print after the statement and were lost: 2022 had no lease asset or liability
        # and nothing added up. A line that exists ONLY under such a member is the line itself (the whole balance
        # is the adjustment) and is read as part of the face; one the face already shows stays a breakdown.
        face = {(x["concept"] or norm_label(x["label"])) for x in rows if not x["member"] and not x["header"]
                and any(v is not None for v in x["values"])}
        face |= {norm_label(x["label"]) for x in rows if not x["member"] and not x["header"]
                 and any(v is not None for v in x["values"])}
        fixed = []
        for x in rows:
            if x["member"] and RESTATED.search(str(x["member"])):
                if x["header"] or x["concept"] in face or norm_label(x["label"]) in face:
                    if x["header"]:
                        continue          # the member's own section captions
                else:
                    x = dict(x, member=None)
            elif x.get("axis") and RESTATED.search(x["label"]):
                continue
            fixed.append(x)
        rows = fixed
        # concept+member pairs that occur once in this page can match on concept alone
        counts, labels = {}, {}
        for r in rows:
            counts[(r["member"], r["concept"])] = counts.get((r["member"], r["concept"]), 0) + 1
            labels[(r["member"], norm_label(r["label"]))] = labels.get((r["member"], norm_label(r["label"])), 0) + 1
        prev_line = None
        for r in rows:
            if r.get("axis"):
                key = ("axis", norm(r["label"]))
            else:
                key = (r["member"], r["concept"], norm(r["label"]))
            alt = (r["member"], r["concept"]) if r["concept"] and counts[(r["member"], r["concept"])] == 1 else None
            lab = ("label", r["member"], norm_label(r["label"]), r["header"]) \
                if labels[(r["member"], norm_label(r["label"]))] == 1 else None
            # match on the row's own key, then its concept, then its label (companies re-tag lines between years)
            line = index.get(key) or (index.get(("alt",) + alt) if alt else None)
            if line is None and lab and index.get(lab) and not opposite(index[lab]["concept"], r["concept"]):
                line = index[lab]
            if line is None:
                line = {"label": r["label"], "concept": r["concept"], "member": r["member"],
                        "header": r["header"], "axis": bool(r.get("axis")), "values": {}, "sources": {},
                        "restated": {}}
                pos = lines.index(prev_line) + 1 if prev_line is not None else 0
                lines.insert(pos, line)
                index[key] = line
                if alt and ("alt",) + alt not in index:
                    index[("alt",) + alt] = line
                if lab and lab not in index:
                    index[lab] = line
            prev_line = line
            if r["header"]:
                continue
            per_sh = bool(r["concept"] and PER_SHARE.search(r["concept"]))
            is_sh = bool(r["concept"] and SHARES.search(r["concept"])) and not per_sh
            # v1.20 (PG live): P&G's FY2023 balance sheet prints accumulated other comprehensive loss as a positive
            # figure (12,220) and every later filing as a negative one, so 2022 arrived with the wrong sign and
            # equity did not add up. When an older page shows a year the newer filing owns with the same size and
            # the opposite sign, that page shows the line reversed: its figures are turned to the newer sign.
            sign, same, flipped = 1.0, 0, 0
            if not per_sh and not is_sh and kind == "BS":
                for y, v in zip(col_year, r["values"]):
                    if y in line["values"] and v is not None and owner.get(y) != fname and abs(v * usd) > 0.5:
                        same += abs(line["values"][y] - v * usd) <= 0.5
                        flipped += abs(line["values"][y] + v * usd) <= 0.5
                if flipped and not same:
                    sign = -1.0
                    line.setdefault("notes", []).append(
                        f"'{line['label']}': {fname} shows this line with the opposite sign; its earlier years are "
                        f"turned to the sign of the later filings")
            for y, v in zip(col_year, r["values"]):
                if y is None or y not in years or v is None:
                    continue
                val = round(sign * v * (1.0 if per_sh else share_factor(v, usd, sh) if is_sh else usd), 6)
                if owner.get(y) != fname:
                    if y in line["values"] and abs(line["values"][y] - val) > 0.5:
                        line["restated"][y] = f"{fname} showed {val:,.2f}"
                    continue
                if y in line["values"]:
                    continue
                line["values"][y] = val
                line["sources"][y] = src_of_filing[fname]
    join_relabelled(lines, years)
    # a row that carries no figure in any year (a share count printed blank) is not a line
    lines[:] = [ln for ln in lines if ln["header"] or ln["values"] or ln["axis"]]
    return lines


SHARE_ROW = re.compile(r",\s*(authorized|issued|outstanding)?\s*shares$|\(in dollars per share\)|"
                       r"^treasury stock, shares$|\(in shares\)$", re.I)      # v1.15: UPS "Treasury stock (in shares)"


def fold_members(lines, years):
    """Balance-sheet lines that XBRL tags with a member (Delta's air traffic liability, Caterpillar's debt by
    segment) render in member sections after the statement. Put each where it belongs on the face: under the empty
    line of the same name, or at the end of the section it was shown under; drop it when the face already shows
    the same line with values (it is a breakdown). Share counts and per-share values are dropped (not balances)."""
    # v1.20 (PG live): share counts and par values tagged as such (whatever the label says) are not balances either
    lines[:] = [ln for ln in lines if not SHARE_ROW.search(ln["label"].strip())
                and not (ln["concept"] and not ln["header"] and not ln["axis"]
                         and (SHARES.search(ln["concept"]) or PER_SHARE.search(ln["concept"])))]
    body = [ln for ln in lines if not ln["member"] and not ln["axis"]]
    moved, carried = [], []
    for ln in [x for x in lines if x["member"] and not x["header"] and not x["axis"]]:
        lab = norm(ln["label"])
        twin = [b for b in body if norm(b["label"]) == lab]
        live = [b for b in twin if not b["header"]]
        if any(set(b["values"]) & set(ln["values"]) for b in live):
            lines.remove(ln)                    # a breakdown of a line the face shows in the same years
            continue
        if live:
            # v1.23 (DE live, December 13 2026): the face shows a line of this name, but only in other years.
            # Deere's 2021 10-K has "Financing receivables - net" and "Financing receivables securitized - net"
            # on the face; from 2023 both are one company tag split by member (Unrestricted, Securitized) and
            # the face has neither. Dropping the member rows as "a breakdown" left both lines empty from 2022
            # and the balance sheet 51 billion short. They are the same lines carried on: joined below.
            carried.append(ln)
            continue
        if twin:
            anchor = twin[0]
            at = lines.index(anchor) + 1
            while at < len(lines) and lines[at] in moved and lines[at].get("_under") is anchor:
                at += 1
        else:
            i = lines.index(ln)
            sec = next((x for x in reversed(lines[:i]) if x["header"] and not x["axis"] and x["member"] == ln["member"]),
                       None)
            hdr = next((b for b in body if b["header"] and sec and norm(b["label"]) == norm(sec["label"])), None)
            if not hdr:
                continue
            j = lines.index(hdr) + 1
            while j < len(lines) and not (not lines[j]["member"] and re.match(r"total", lines[j]["label"], re.I)):
                j += 1
            anchor, at = hdr, j
        lines.remove(ln)
        at = min(at, len(lines))
        ln["_under"] = anchor
        lines.insert(at, ln)
        moved.append(ln)
    # v1.23 (DE live): a member row whose line the face shows only in other years continues a face line. Which
    # one is read from the words: the face label that best matches the row's label and its member's name
    # ("Financing receivables - net" under "Securitized" is "Financing receivables securitized - net"), has no
    # value in the row's years, and carries the balance over (half to double) where the years meet. The face line
    # keeps its name and takes the row's years. A row that fits no face line stays as a line of its own, after
    # the line of its name, so no balance the filing reports is left out.
    def words(text):
        return {w for w in norm_label(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text or "")).split() if w not in WORDS_OUT}

    def carries(old, new):
        yo, yn = sorted(old["values"]), sorted(new["values"])
        if not yo or not yn:
            return True
        a, b = (old["values"][yo[-1]], new["values"][yn[0]]) if yo[-1] < yn[0] else \
            (new["values"][yn[-1]], old["values"][yo[0]])
        return bool(a) and bool(b) and (a > 0) == (b > 0) and 0.5 <= abs(b / a) <= 2.0

    pairs = []
    for ln in carried:
        mine, want = words(ln["label"]), words(ln["label"]) | words(ln["member"])
        for b in body:
            tb = words(b["label"])
            if b["header"] or not mine or not mine <= tb or set(b["values"]) & set(ln["values"]) \
                    or opposite(b.get("concept"), ln.get("concept")) or not carries(b, ln):
                continue
            pairs.append((len(want & tb) / len(want | tb), -abs(lines.index(b) - lines.index(ln)), id(b), ln, b))
    placed = set()
    for _, _, _, ln, b in sorted(pairs, key=lambda p_: p_[:3], reverse=True):
        if id(ln) in placed or set(b["values"]) & set(ln["values"]):
            continue
        b["values"].update(ln["values"])
        b["sources"].update(ln["sources"])
        b.setdefault("was", []).append(f"{ln['label']} ({ln['member']})")
        lines.remove(ln)
        placed.add(id(ln))
    for ln in carried:
        if id(ln) in placed:
            continue
        anchor = next(b for b in body if not b["header"] and norm(b["label"]) == norm(ln["label"]))
        lines.remove(ln)
        at = lines.index(anchor) + 1
        while at < len(lines) and lines[at] in moved and lines[at].get("_under") is anchor:
            at += 1
        ln["_under"] = anchor
        lines.insert(at, ln)
        moved.append(ln)
    # a member renamed between filings (Air traffic -> Air traffic liability) is one line: merge disjoint years
    for a in list(moved):
        for b in list(moved):
            if a is b or a not in lines or b not in lines or a.get("_under") is not b.get("_under"):
                continue
            if norm(a["label"]) != norm(b["label"]) or set(a["values"]) & set(b["values"]):
                continue
            if a["member"].split()[0].lower().strip(",") != b["member"].split()[0].lower().strip(","):
                continue
            newer, older = (a, b) if max(a["values"], default=0) > max(b["values"], default=0) else (b, a)
            newer["values"].update(older["values"])
            newer["sources"].update(older["sources"])
            lines.remove(older)
    # member sections left empty
    keep = []
    for i, ln in enumerate(lines):
        if (ln["axis"] or (ln["header"] and ln["member"])) and not any(
                x["member"] and not x["header"] and not x["axis"] for x in lines[i + 1:]
                if x["member"] == (ln["label"] if ln["axis"] else ln["member"])):
            continue
        keep.append(ln)
    lines[:] = keep


def find_totals(lines, years, force=False):
    """Mark a line as the sum of the open lines just before it when that holds in every year with data."""
    open_items, since_header = [], []
    for ln in lines:
        if ln["header"] or ln["axis"]:
            if ln["axis"]:
                open_items = []          # a member section starts its own arithmetic
            since_header = []
            continue
        money = ln["concept"] and not PER_SHARE.search(ln["concept"]) and not SHARES.search(ln["concept"])
        have = [y for y in years if y in ln["values"]]
        found = None
        if money and len(have) >= 2:
            for k in range(len(open_items), 1, -1):
                kids = open_items[-k:]
                ok = True
                for y in have:
                    if not any(y in c["values"] for c in kids):
                        ok = False
                        break
                    if abs(sum(c["values"].get(y, 0) for c in kids) - ln["values"][y]) > TOL:
                        ok = False
                        break
                if ok and any(abs(ln["values"][y]) > TOL for y in have):
                    found = kids
                    break
        if not found and money and len(have) >= 3 and re.match(r"total\b", ln["label"].strip(), re.I):
            # v1.20 (PG live): P&G's 2024 current assets print 2 below the sum of their four lines (the filing's own
            # rounding). The exact test failed for that one year, and the fallback then summed only the lines after
            # the "Inventories" caption, leaving cash and receivables out. A total that foots exactly in most years
            # and inside the history-tie tolerance in the rest is the sum of those lines.
            for k in range(len(open_items), 1, -1):
                kids = open_items[-k:]
                if not all(any(y in c["values"] for c in kids) for y in have):
                    continue
                miss = [abs(sum(c["values"].get(y, 0) for c in kids) - ln["values"][y]) for y in have]
                near = [m_ <= 2.0 + 0.0001 * abs(ln["values"][y]) for m_, y in zip(miss, have)]
                exact = sum(m_ <= TOL for m_ in miss)
                if all(near) and exact >= 2 and exact >= len(have) - 1 \
                        and any(abs(ln["values"][y]) > TOL for y in have):
                    found = kids
                    break
        if not found and money and len(have) >= 2 and len(open_items) >= 2:
            a, b = open_items[-2], open_items[-1]       # "gross" less a positive "accumulated" line
            if all(y in a["values"] and y in b["values"] and abs(a["values"][y] - b["values"][y] - ln["values"][y])
                   <= TOL for y in have) and any(abs(ln["values"][y]) > TOL for y in have):
                ln["minus"] = (a, b)
                b["contra"] = True
                del open_items[-2:]
        if force and not found and not ln.get("minus") and money and re.match(r"total\b", ln["label"].strip(), re.I) \
                and len([c for c in since_header if c in open_items]) >= 2:
            found = [c for c in since_header if c in open_items]      # a "Total" that does not foot in some
            ln["forced"] = True                                         # year: sum its section; the tie shows it
        ln["open_before"] = list(open_items)
        if found:
            ln["children"] = found
            del open_items[-len(found):]
        if money:
            open_items.append(ln)
            since_header.append(ln)


CONTRA = re.compile(r"allowance|accumulated|less[: ]|reserve for|doubtful|credit loss", re.I)


def reorder_contra(lines, years):
    """v1.13 (UPS, Dec 8 2026): a balance sheet that shows receivables gross, the allowance and the net figure is
    one asset, not three. find_totals reads 'gross less contra = net' only when the two sit just before the net
    line; here any gross and contra line in the same section that give the net line in every year are moved in
    front of it, so the net line becomes their result instead of a third asset (about $12.5B counted twice)."""
    moved = 0
    # v1.15 (UPS live, Dec 8 2026): older 10-Ks show receivables gross, the allowance and net; the latest shows net
    # only. The gross and allowance lines then carry early years alone, and with the net line beside them the
    # section counted receivables twice in those years ($12.5B) and could not foot. They are a breakdown the
    # company stopped showing: the net line is the asset in every year, so the two lines leave the balance sheet.
    for x in list(lines):
        if x not in lines or x["header"] or x["axis"] or not re.search(r"\bnet\b", x["label"], re.I):
            continue
        have = [y for y in years if y in x["values"]]
        if len(have) < 2:
            continue
        i = lines.index(x)
        lo = max((j for j in range(i) if lines[j]["header"] or lines[j]["axis"]), default=-1)
        hi = next((j for j in range(i + 1, len(lines)) if lines[j]["header"] or lines[j]["axis"]), len(lines))
        sec = [ln for ln in lines[lo + 1:hi] if ln is not x and ln.get("concept") and ln["values"]]
        gone = None
        for a in sec:
            for b in sec:
                if a is b or not CONTRA.search(b["label"]) or CONTRA.search(a["label"]):
                    continue
                both = [y for y in have if y in a["values"] and y in b["values"]]
                if not both or len(both) == len(have) or have[-1] in a["values"] or have[-1] in b["values"] \
                        or set(a["values"]) != set(b["values"]) or not set(a["values"]) <= set(have):
                    continue
                if all(abs(a["values"][y] - abs(b["values"][y]) - x["values"][y]) <= TOL for y in both) \
                        and any(abs(b["values"][y]) > 0 for y in both):
                    gone = (a, b)
                    break
            if gone:
                break
        if gone:
            for ln in gone:
                lines.remove(ln)
            x.setdefault("notes", []).append(
                f"'{gone[0]['label']}' and '{gone[1]['label']}' ({min(gone[0]['values'])}-{max(gone[0]['values'])}) "
                f"are not shown separately in the latest 10-K; '{x['label']}' is the asset in every year")
            moved += 1
    for x in list(lines):
        if x["header"] or x["axis"] or not re.search(r"\bnet\b", x["label"], re.I):
            continue
        have = [y for y in years if y in x["values"]]
        if len(have) < 2:
            continue
        i = lines.index(x)
        lo = max((j for j in range(i) if lines[j]["header"] or lines[j]["axis"]), default=-1)
        hi = next((j for j in range(i + 1, len(lines)) if lines[j]["header"] or lines[j]["axis"]), len(lines))
        sec = [ln for ln in lines[lo + 1:hi] if ln is not x and ln.get("concept")]
        if len(lines[lo + 1:i]) >= 2 and lines[i - 1] in sec and lines[i - 2] in sec:
            a, b = lines[i - 2], lines[i - 1]
            if all(y in a["values"] and y in b["values"] and
                   abs(a["values"][y] - abs(b["values"][y]) - x["values"][y]) <= TOL for y in have):
                continue                      # already in the order find_totals reads
        hit = None
        for a in sec:
            for b in sec:
                if a is b or not CONTRA.search(b["label"]) or CONTRA.search(a["label"]):
                    continue
                if all(y in a["values"] and y in b["values"] and
                       abs(a["values"][y] - abs(b["values"][y]) - x["values"][y]) <= TOL for y in have) \
                        and any(abs(b["values"][y]) > 0 for y in have):
                    hit = (a, b)
                    break
            if hit:
                break
        if hit:
            a, b = hit
            for y in list(b["values"]):
                b["values"][y] = abs(b["values"][y])       # the contra line is shown positive and subtracted
            lines.remove(a)
            lines.remove(b)
            i = lines.index(x)
            lines[i:i] = [a, b]
            moved += 1
    return moved


def names(lines, used=None):
    used = used if used is not None else set()
    section = ""
    for ln in lines:
        if ln["header"] and not ln["axis"]:
            section = ln["label"].rstrip(":")
        base = ln["label"].rstrip(":").strip()
        # v1.15: "Less: Treasury stock (0.1 shares in 2025 and 2024)" changes its label every year; name it once
        base = re.sub(r"\s*\([^)]*\b(?:19|20)\d\d\b[^)]*\)$", "", base) or base
        if ln["member"] and not ln["axis"]:
            base = f"{ln['member']}: {base}"
        name = base
        if name in used:
            short = " ".join(section.split()[:4])
            name = f"{base} ({short})" if short else base
        n = 2
        while name in used:
            name = f"{base} ({n})"
            n += 1
        used.add(name)
        ln["name"] = name


def reported_from_facts(ln, facts, years):
    """XBRL figures for the line's concept, in the sign the statement shows (costs often show negative)."""
    if not ln["concept"] or ln["member"] or re.search(r"beginning", ln["label"], re.I):
        return None, None          # beginning-of-year balances are last year's facts
    rec = facts.get(ln["concept"])
    if not rec:
        return None, None
    mult = 1e-6 if not PER_SHARE.search(ln["concept"]) else 1.0
    # a year's figure as first reported, or as a later 10-K restated it (the statement page may be the later one)
    cands = {y: [rec[str(y)]["val"] * mult] + ([rec[str(y)]["later_value"] * mult]
                                               if "later_value" in rec[str(y)] else []) for y in years if str(y) in rec}
    have = [y for y in years if y in ln["values"] and y in cands]
    if len(have) < 2:
        return None, None
    tol = 0.011 if PER_SHARE.search(ln["concept"]) else 1.0
    for sign in (1, -1):
        pick = {}
        for y in have:
            hit = [c for c in cands[y] if abs(ln["values"][y] - sign * c) <= tol]
            if not hit:
                break
            pick[y] = round(sign * hit[0], 4)
        else:
            return [pick.get(y) for y in years], None
    first = [(ln["values"][y], cands[y]) for y in have[:2]]
    return None, f"{ln['name']}: statement and XBRL facts disagree {first}"


def emit(lines, years, facts, kind_of=None):
    out, problems = [], []
    kept = {ln["name"] for ln in lines if ln["header"] or ln["axis"] or ln.get("children") or ln.get("minus")
            or any(y in ln["values"] for y in years)}
    for ln in lines:
        if ln["name"] not in kept:
            continue                      # only in years before the history window
        d = {"name": ln["name"]}
        if ln["label"] != ln["name"]:
            d["label"] = ln["label"]
        if ln["header"] or ln["axis"]:
            d["header"] = True
            out.append(d)
            continue
        if ln.get("minus"):
            a, b = ln["minus"]
            d["formula"] = f"{{{a['name']}}} - {{{b['name']}}}"
            d["bold"] = True
            d["reported"] = [ln["values"].get(y) for y in years]
            d["reported_source"] = ", ".join(sorted(set(ln["sources"].values()), key=lambda s: int(s[1:])))
        elif ln.get("children"):
            d["sum"] = [c["name"] for c in ln["children"] if c["name"] in kept]
            d["bold"] = True
            d["reported"] = [ln["values"].get(y) for y in years]
            d["reported_source"] = ", ".join(sorted(set(ln["sources"].values()), key=lambda s: int(s[1:])))
        else:
            d["history"] = [ln["values"].get(y) for y in years]
            d["history_source"] = ", ".join(sorted(set(ln["sources"].values()), key=lambda s: int(s[1:])))
            rep, prob = reported_from_facts(ln, facts, years)
            if rep and any(r is not None for r in rep):
                d["reported"] = rep
                d["reported_source"] = "XBRL"
            if prob:
                problems.append(prob)
        if ln["concept"]:
            d["concept"] = ln["concept"]
        if ln["member"]:
            d["member"] = ln["member"]
        if PER_SHARE.search(ln["concept"] or ""):
            d["format"] = "num2"
        elif SHARES.search(ln["concept"] or ""):
            d["format"] = "num1"
        if kind_of and "history" in d:
            d["kind"] = kind_of(ln)
            # v1.21 (outside review, Deere): the list of us-gaap debt tags missed Deere's securitization
            # borrowings (us-gaap:SecuredDebt) and its long-term borrowings (a tag of its own), 50 billion of 64.
            # A liability line is debt when its concept in any namespace, or its label, says it is borrowed money.
            if (DEBT.search(ln["concept"] or "") or _rules_debt.is_borrowing(ln["concept"], ln["label"])) \
                    and d["kind"] == "liability":
                d["debt"] = True          # the terminal bridge and the debt tie-out read these
        if ln["restated"]:
            d["note"] = "restated: " + "; ".join(f"{y} {t}" for y, t in ln["restated"].items())
        out.append(d)
    return out, problems


def first_with(lines, concepts, member=None):
    for c in concepts:
        for ln in lines:
            if ln["concept"] == c and ln["member"] == member and not ln["header"]:
                return ln
    return None


# ---------------------------------------------------------------- payouts on the reported cash flow (v1.21)
DIV_PAID_CONCEPTS = ("us-gaap:PaymentsOfDividends", "us-gaap:PaymentsOfDividendsCommonStock",
                     "us-gaap:PaymentsOfOrdinaryDividends")
BUYBACK_CONCEPTS = ("us-gaap:PaymentsForRepurchaseOfCommonStock", "us-gaap:PaymentsForRepurchaseOfEquity")
SBC_CONCEPTS = ("us-gaap:ShareBasedCompensation", "us-gaap:AllocatedShareBasedCompensationExpense")
PROCEEDS_CONCEPTS = ("us-gaap:ProceedsFromStockOptionsExercised", "us-gaap:ProceedsFromStockPlans",
                     "us-gaap:ProceedsFromIssuanceOfSharesUnderIncentiveAndShareBasedCompensationPlansIncluding"
                     "StockOptions", "us-gaap:ProceedsFromIssuanceOfCommonStock",
                     "us-gaap:ProceedsFromSaleOfTreasuryStock", "us-gaap:ProceedsFromIssuanceOrSaleOfEquity")
_OTHER_OWNERS = re.compile(r"noncontrolling|non-controlling|minority|preferred|preference|MinorityInterest|"
                           r"PreferredStock|subsidiar|partners|redeemable", re.I)
_DIV_LABEL = re.compile(r"\bdividends?\b", re.I)
_NOT_PAID = re.compile(r"received|declared,? but|not yet paid|payable|accrued|equivalents? accru", re.I)
_BUY_LABEL = re.compile(
    r"(repurchases?|purchases?|buy-?backs?|reacqui\w+) of (the company's |company |its |our )?"
    r"(common |ordinary |class [a-c] |treasury |capital |own )*(stock|shares)|"
    r"(common |ordinary |treasury )?(stock|shares) (repurchased|purchased|reacquired|bought back)|"
    r"(share|stock) (repurchases?|buy-?backs?)|treasury (stock|shares) (purchases?|purchased|acquired)|"
    r"purchases? of stock for treasury|payments? to (purchase|repurchase|acquire) (common |treasury )?(stock|shares)",
    re.I)
_NOT_BUY = re.compile(r"\btax|withh|excise|preferred|noncontrolling|minority|warrants?|notes|debt|employee|"
                      r"proceeds|issuance|settlement of (equity )?awards", re.I)
_SBC_LABEL = re.compile(r"(stock|share|equity)[- ]based (compensation|payments?)|stock compensation|"
                        r"share-based awards", re.I)
_PROCEEDS_LABEL = re.compile(
    r"proceeds from [^|]{0,40}(exercise|stock options?|employee stock|stock plans?|share-based|stock-based|"
    r"issuance of (common )?(stock|shares)|treasury (stock|shares))|(common )?stock issued|"
    r"issuances? of (common )?(stock|shares)|re-?issuance of treasury", re.I)
_NOT_PROCEEDS = re.compile(r"debt|notes|preferred|noncontrolling|minority|initial public offering|\bIPO\b|"
                           r"subsidiar|borrowings?", re.I)


def payout_lines(cf_lines):
    """The lines of the reported cash flow statement that separate the company's cash flow from what it paid its
    shareholders: {dividends, buybacks, other_owners, unused, stock_comp, proceeds}. Tags first; then, inside the
    financing section, labels. Nothing is guessed: a line that looks like a payout and fits neither list is
    returned as `unused` for the run to reconcile."""
    out = {"dividends": [], "buybacks": [], "other_owners": [], "unused": [], "stock_comp": None, "proceeds": []}
    section = ""
    for d in cf_lines:
        name, concept = str(d.get("label") or d.get("name") or ""), d.get("concept") or ""
        if d.get("header"):
            m_ = re.search(r"operating|investing|financing|supplement|non-?cash|cash paid", name, re.I)
            if m_:
                section = m_.group(0).lower()
            continue
        if re.search(r"net cash[^|]{0,40}financing", name, re.I) or "sum" in d or "formula" in d:
            if re.search(r"financing", name, re.I):
                section = "after financing"
            continue
        if "history" not in d:
            continue
        fin = section == "financing"
        if concept in SBC_CONCEPTS or (section == "operating" and _SBC_LABEL.search(name)):
            out["stock_comp"] = out["stock_comp"] or d
            continue
        other = bool(_OTHER_OWNERS.search(name) or _OTHER_OWNERS.search(concept.split(":")[-1]))
        looks_div = bool(_DIV_LABEL.search(name)) and not _NOT_PAID.search(name)
        looks_buy = bool(_BUY_LABEL.search(name)) and not _NOT_BUY.search(name)
        if concept in DIV_PAID_CONCEPTS or (fin and looks_div and not other):
            out["dividends"].append(d)
        elif concept in BUYBACK_CONCEPTS or (fin and looks_buy and not other):
            out["buybacks"].append(d)
        elif (fin or concept.startswith("us-gaap:PaymentsOfDividends")) and other and (looks_div or "Dividends" in concept):
            out["other_owners"].append(d)
        elif concept in PROCEEDS_CONCEPTS or (fin and _PROCEEDS_LABEL.search(name) and not _NOT_PROCEEDS.search(name)):
            out["proceeds"].append(d)
        elif fin and (looks_div or (_BUY_LABEL.search(name) and not re.search(r"\btax|withh|excise|proceeds|issuance",
                                                                               name, re.I))):
            out["unused"].append(d)
    return out


# ---------------------------------------------------------------- debt bridge (v1.21)
def page_debt(page):
    """The borrowing lines on one balance-sheet page, newest column, in millions: [{line, concept, member, value}].
    Liabilities only (rows after total assets). A line shown both as a total and by member counts once; a
    'Total debt' row that repeats the lines above it is left out."""
    if not page:
        return []
    rows, usd = page.get("rows") or [], page.get("scale_to_millions", 1.0)
    i_ta = next((i for i, r in enumerate(rows) if r.get("concept") == "us-gaap:Assets" and not r.get("member")), -1)
    i_tle = next((i for i, r in enumerate(rows) if r.get("concept") == "us-gaap:LiabilitiesAndStockholdersEquity"
                  and not r.get("member")), len(rows))
    asset_side = {r.get("concept") for r in rows[:i_ta + 1] if r.get("concept")}
    cand = []
    for i, r in enumerate(rows):
        if i <= i_ta or i == i_tle:
            continue
        # Caterpillar's page lists the rows of each business (Financial Products, Machinery) after the statement:
        # they count when the concept is not one of the asset side's
        if i > i_tle and (not r.get("member") or r.get("concept") in asset_side):
            continue
        if r.get("header") or not r.get("values") or r["values"][0] is None:
            continue
        if SHARES.search(r.get("concept") or "") or PER_SHARE.search(r.get("concept") or ""):
            continue
        if _rules_debt.is_borrowing(r.get("concept"), r.get("label")) or DEBT.search(r.get("concept") or ""):
            cand.append({"line": re.sub(r"\s+", " ", str(r.get("label") or "")).strip(), "concept": r.get("concept"),
                         "member": r.get("member"), "value": round(r["values"][0] * usd, 3)})
    out = []
    by_concept = {}
    for x in cand:
        by_concept.setdefault(x["concept"], []).append(x)
    for x in cand:
        same = by_concept[x["concept"]]
        tot = [y for y in same if not y["member"]]
        mem = [y for y in same if y["member"]]
        if x["concept"] and tot and mem and not x["member"] \
                and abs(sum(y["value"] for y in mem) - x["value"]) <= max(1.5, 0.002 * abs(x["value"])):
            continue                         # the total of its own member rows
        if out and len(out) >= 2 and re.match(r"\s*total\b", x["line"], re.I):
            run = 0.0
            for y in reversed(out):
                run += y["value"]
                if abs(run - x["value"]) <= max(1.5, 0.002 * abs(x["value"])):
                    break
            else:
                run = None
            if run is not None:
                continue                     # a subtotal of the lines above it
        if x["member"]:
            x = dict(x, line=f"{x['member']}: {x['line']}")
        out.append(x)
    return out


def debt_bridge(st, bs_lines, cs, src_of_filing, years):
    """v1.21 (outside review of v1.18). The debt behind the company's debt-to-equity ratio came from a list of XBRL
    tags and was never set against the balance sheet. Adobe tags its long-term debt line us-gaap:LongTermDebt and
    its current debt us-gaap:DebtCurrent, so the ratio used 4,766 of 6,363 million (5.62% in place of 7.51%).
    The figure is now reconciled to the borrowing lines of the newest balance sheet in the pull, line by line.
    Returns (fields for cost_of_equity.company_capital_structure, to-do notes)."""
    todo = []
    with_bs = [(k, v) for k, v in st.items() if (v.get("statements") or {}).get("BS")]
    if not with_bs:
        return {}, todo
    fname, f = max(with_bs, key=lambda kv: kv[1]["period_end"])
    rows = page_debt(f["statements"]["BS"])
    as_of, src = f["period_end"], src_of_filing.get(fname, "")
    tagged, mcap = cs.get("debt_musd"), cs.get("market_cap_musd")
    total = round(sum(x["value"] for x in rows), 3)
    tie = lambda a, b: abs(a - b) <= max(1.0, _rules_debt.DEBT_TIE * max(abs(a), abs(b)))   # noqa: E731
    lines_txt = " + ".join(f"{x['line']} {x['value']:,.0f}" for x in rows)
    parts_txt = "; ".join(cs.get("debt_parts") or []) or "no standard debt tag"
    out = {"debt_as_of": as_of, "debt_tagged_musd": tagged, "market_cap_musd": mcap,
           "debt_lines": [{"line": x["line"], "value": x["value"],
                           **({"arm": "finance arm"} if _rules_debt.finance_arm_line(x["concept"], x["line"]) else {})}
                          for x in rows]}
    if not rows:
        out.update(debt_musd=tagged, debt_basis="tagged facts")
        out["debt_note"] = (f"debt {tagged:,.0f} from tagged facts ({parts_txt}); the {as_of} balance sheet shows no "
                            f"line named as a borrowing" if tagged else
                            f"no borrowing line on the {as_of} balance sheet and no tagged debt")
        if tagged and tagged > 1:
            todo.append(f"debt: the tagged facts give {tagged:,.0f} of debt ({parts_txt}) but the {as_of} balance "
                        f"sheet has no line named as a borrowing: find the line that holds it and flag it "
                        f"`debt: true`")
    elif tagged is None:
        out.update(debt_musd=total, debt_basis="balance sheet")
        out["debt_note"] = f"debt {total:,.0f} = {lines_txt} on the {as_of} balance sheet ({src}); no standard debt tag"
    elif tie(total, tagged):
        out.update(debt_musd=tagged, debt_basis="tagged facts, tied to the balance sheet")
        out["debt_note"] = (f"debt {tagged:,.0f} ({parts_txt}) ties to the {as_of} balance sheet: {lines_txt} "
                            f"= {total:,.0f} ({src})")
    elif total > tagged:
        out.update(debt_musd=total, debt_basis="balance sheet")
        out["debt_note"] = (f"debt {total:,.0f} = {lines_txt} on the {as_of} balance sheet ({src}); the tagged facts "
                            f"gave {tagged:,.0f} ({parts_txt}), which leaves out {total - tagged:,.0f} of those lines")
    else:
        out.update(debt_musd=tagged, debt_basis="tagged facts, above the balance-sheet lines")
        out["debt_note"] = (f"debt {tagged:,.0f} from tagged facts ({parts_txt}); the {as_of} balance sheet's "
                            f"borrowing lines give {total:,.0f} ({lines_txt}; {src})")
        todo.append(f"debt: the tagged figure {tagged:,.0f} ({parts_txt}) is {tagged - total:,.0f} above the "
                    f"borrowing lines of the {as_of} balance sheet ({lines_txt} = {total:,.0f}). The tagged figure "
                    f"is kept. Check the debt note (leases inside the tag, or a borrowing line with another name) "
                    f"and set cost_of_equity.company_capital_structure to the figure you can tie, with the reason")
    if out.get("debt_musd") is not None and mcap:
        out["debt_to_equity"] = round(out["debt_musd"] / mcap, 4)
    # the same reader on the last 10-K page against the model's own debt lines: they must be the same lines
    try:
        last_k = max(((k, v) for k, v in with_bs if k.startswith("10-K")), key=lambda kv: kv[1]["period_end"])
        k_tot = sum(x["value"] for x in page_debt(last_k[1]["statements"]["BS"]))
        m_tot = sum((d["history"][-1] or 0) for d in bs_lines if d.get("debt") and d.get("history")
                    and d.get("role") != "credit_line")
        if not tie(k_tot, m_tot):
            todo.append(f"debt: the model's debt lines total {m_tot:,.0f} at the {years[-1]} year end but the "
                        f"10-K balance sheet's borrowing lines total {k_tot:,.0f}; a borrowing line is missing its "
                        f"`debt: true` flag or sits inside another line")
    except (ValueError, KeyError, TypeError, IndexError):
        pass
    # a finance arm: lending to customers is a tenth or more of total assets, or a borrowing line names the arm
    try:
        ta_last = next(((d.get("reported") or d.get("history") or [0])[-1] or 0 for d in bs_lines
                        if d.get("concept") == "us-gaap:Assets"), 0)
        fin = [d for d in bs_lines if d.get("kind") == "asset" and d.get("history")
               and _rules_debt.financing_receivable(d.get("concept"), d.get("label") or d["name"])]
        fin_tot = sum((d["history"][-1] or 0) for d in fin)
        arm = [x for x in out["debt_lines"] if x.get("arm")]
        if (ta_last and fin_tot >= _rules_debt.CAPTIVE_SHARE * ta_last) or arm:
            out["finance_arm"] = True
            out["debt_basis_reason"] = ""
            todo.append(
                f"debt (finance arm): the balance sheet carries {fin_tot:,.0f} of lending to customers "
                f"({', '.join(d['name'] for d in fin[:3]) or 'see the borrowing lines'}) and {total:,.0f} of "
                f"borrowings ({lines_txt}). The statements are consolidated, so the draft keeps every borrowing "
                f"line as debt: interest expense covers all of them, each line's change reaches cash flow once, "
                f"and the debt-to-equity ratio for the comparable beta uses the consolidated total, as the peers' "
                f"tagged figures do. State the basis in cost_of_equity.company_capital_structure.debt_basis_reason "
                f"with a source id. If you leave the finance arm's borrowings out of the ratio, name the lines and "
                f"the note that splits them (the 10-K's consolidating data), do the same for each peer that has a "
                f"finance arm, and leave the interest and cash-flow lines consolidated. Two things to keep "
                f"consistent: (1) the arm borrows to lend, so forecast its borrowings and the lending they fund on "
                f"one basis (both held, or borrowings as a share of the lending); the draft starts both held flat "
                f"(every debt line, the lending to customers and equipment leased to them), so when you grow one, "
                f"grow the other the same way: a gap between the two lands in owners' cash "
                f"flow (the checker shows it; reason key dcf.finance_arm_funding_reason). (2) If you build pretax "
                f"income from segment profit, the arm's segment profit is already after its own interest: do not "
                f"take that interest off a second time")
    except (TypeError, IndexError, KeyError):
        pass
    return out, todo




# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("data_dir")
    ap.add_argument("out")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--review", action="store_true", help="review mode: two stops for a person's approval")
    ap.add_argument("--no-defaults", action="store_true",
                    help="leave every forecast line empty instead of writing a draft default method")
    a = ap.parse_args(argv)
    load = lambda n: json.load(open(os.path.join(a.data_dir, n), encoding="utf-8"))  # noqa: E731
    pull, st, facts, market = load("pull.json"), load("statements.json"), load("facts.json"), load("market.json")
    years = pull["history_years"]
    fy_by_end = {k: int(v) for k, v in pull["fiscal_year_by_period_end"].items()}
    if len(set(fy_by_end.values())) < len(fy_by_end):
        # v1.13: a pull made before the fiscal-year fix can give two period ends one label (January year-ends).
        # Stop here rather than draft a model with a year missing and another twice.
        raise SystemExit("PULL ERROR: two fiscal years share a label in pull.json " + str(fy_by_end) +
                         ". Run pull_data.py again with this skill version; do not edit the scripts.")
    last = years[-1]
    todo = []
    # forecast horizon (rule 0.16): seven forecast years for every company (v2.5, Sravan, Dec 15: "Always 7
    # years"; before, five, or six when the valuation date fell late in a fiscal year). The checker still asks for
    # 4.5 years after the valuation date, which seven years always give.
    last_end = dt.date.fromisoformat(max(fy_by_end))
    # the valuation date: today for live data; a demo pack's price date, so the price and the discounting match
    demo_date = pull.get("price_date") if pull.get("demo_pack") else None
    today = dt.date.fromisoformat(demo_date) if demo_date else dt.date.today()
    # v1.21 (outside review of v1.18): the forecast year ends are worked out here, from the company's reported year
    # ends, and carried in the model; the DCF sheet used to rebuild them from the year label and dated Home Depot's
    # and Johnson & Johnson's forecast years a year early (see rules.project_period_ends)
    import rules as _rules_pe
    nf = FORECAST_YEARS
    period_ends, period_basis = _rules_pe.project_period_ends(list(fy_by_end), nf)

    # sources: one id per filing and data set
    sources, src_of_filing = [], {}

    def add_source(title, date, url, pages=""):
        sid = f"S{len(sources) + 1}"
        sources.append({"id": sid, "title": title, "date": date, "pages": pages, "url": url})
        return sid

    for fname, f in sorted(st.items(), key=lambda kv: kv[1]["period_end"], reverse=True):
        kinds = ", ".join(sorted(f["statements"]))
        src_of_filing[fname] = add_source(f"{pull['name']} Form {fname} (period ending {f['period_end']}): "
                                          f"statements {kinds}", f["filed"], f["url"])
    for r in pull["releases"]:
        add_source(f"{pull['name']} earnings release (8-K exhibit 99.1)", r["filed"], r["url"])
    s_facts = add_source(f"SEC XBRL company facts for {pull['name']} (CIK {pull['cik']}): reported annual figures",
                         pull["pulled"][:10], pull["facts_url"])
    rf = market["risk_free"]
    if rf.get("value") is not None:
        if rf.get("source") and rf["source"] != "FRED":       # v1.21: FRED failed and the fallback answered
            s_rf = add_source(f"{rf['source']}, {rf.get('series', '10-year Treasury yield')}, {rf['value']:.2%} on "
                              f"{rf['date']} (FRED DGS10 did not answer; this is the series FRED republishes)",
                              rf["date"], rf["url"])
        else:
            s_rf = add_source(f"FRED DGS10, 10-year Treasury constant maturity, {rf['value']:.2%} on {rf['date']}",
                              rf["date"], rf["url"])
    else:
        s_rf = ""
        todo.append("Ke: no risk-free rate in the pull; cite the 10-year Treasury yield (FRED DGS10) and its date")
    me = market["companies"].get(pull["ticker"], {})
    snap = market.get("price_snapshot")
    feed = (f"Price snapshot as of {snap.get('as_of')}: {snap.get('source')}" if snap else
            f"{me.get('price_source', 'Nasdaq')} daily closes")
    s_px = add_source(f"{feed} ({pull['ticker']} {me.get('last_close')} on {me.get('last_date')}; "
                      f"peers) and FRED SP500 index; 60-month betas computed from month-end closes",
                      me.get("last_date"), me.get("price_url", ""))
    s_peer = add_source("Peer and company debt, shares and tax rates: SEC XBRL company facts (latest 10-K/10-Q)",
                        pull["pulled"][:10], "https://data.sec.gov/api/xbrl/companyfacts/")
    s_dam = add_source("Damodaran, historical returns on stocks, bonds and bills (equity risk premium; the method "
                       "fixes 6.5%)", "", "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/histretSP.html")

    # statements
    used = set()
    IS = merge("IS", st, fy_by_end, years, src_of_filing)
    BS = merge("BS", st, fy_by_end, years, src_of_filing)
    CF = merge("CF", st, fy_by_end, years, src_of_filing, canon={"us-gaap:ProfitLoss": "us-gaap:NetIncomeLoss"})
    fold_members(BS, years)
    for block in (IS, BS, CF):
        if block is BS:
            reorder_contra(block, years)
        find_totals(block, years, force=block is BS)      # balance-sheet totals must be formulas to balance
    names(IS, used), names(BS, set()), names(CF, set())
    for need, block in (("income statement", IS), ("balance sheet", BS), ("cash flow statement", CF)):
        if not [ln for ln in block if not ln["header"]]:
            raise SystemExit(f"no {need} lines found in the pull")

    # balance sheet: kinds by position (assets until total assets, equity from the equity heading)
    ta = first_with(BS, ("us-gaap:Assets",))
    tle = first_with(BS, ("us-gaap:LiabilitiesAndStockholdersEquity",))
    if not ta or not tle:
        raise SystemExit("balance sheet: total assets or total liabilities and equity not found")
    pos_ta = BS.index(ta)
    eq_start = next((i for i, ln in enumerate(BS) if i > pos_ta and ln["header"]
                     and re.search(r"equity|stockholders|shareholders|deficit", ln["label"], re.I)
                     and not re.search(r"liabilities and", ln["label"], re.I)), None)
    eq_concepts = re.compile(r"StockholdersEquity|CommonStock|PreferredStock|AdditionalPaidInCapital|RetainedEarnings|"
                             r"TreasuryStock|AccumulatedOtherComprehensive|MinorityInterest|NoncontrollingInterest")

    for ln in BS:
        for note in ln.get("notes", []):
            todo.append("balance sheet: " + note)
    for ln in BS + IS + CF:
        if ln.get("forced"):
            todo.append(f"'{ln['label']}' does not equal the sum of its section's lines in every year; it is set to "
                        f"that sum, so its history tie shows the gap: check the filing and fix the line that differs")
    for total in (ta, tle):          # the two totals must be formulas, or the forecast cannot balance
        if not total.get("children") and not total.get("minus"):
            kids = total.get("open_before") or []
            total["children"] = kids
            todo.append(f"balance sheet: '{total['label']}' was not found as a sum of its lines; set to the sum of "
                        f"{[k['label'] for k in kids]}. The checker shows whether history still ties")

    def kind_of(ln):
        i = BS.index(ln)
        if i < pos_ta:
            kind = "asset"
        elif (eq_start is not None and i > eq_start) or eq_concepts.search(ln["concept"] or ""):
            kind = "equity"
        else:
            kind = "liability"
        if ln.get("contra"):        # subtracted inside its total, so its cash effect runs the other way
            kind = "liability" if kind == "asset" else "asset"
        return kind

    invest = re.compile(r"PropertyPlantAndEquipment|Goodwill|IntangibleAssets|FiniteLivedIntangible|"
                        r"IndefiniteLivedIntangible")

    is_lines, prob_is = emit(IS, years, facts)
    bs_lines, prob_bs = emit(BS, years, facts, kind_of)
    cf_lines, prob_cf = emit(CF, years, facts)
    for d in bs_lines:
        if "history" in d and invest.search(d.get("concept") or "") and d.get("kind") == "asset":
            d["cf_section"] = "investing"          # Claude adds cf_split for depreciation and capex
    # v1.20 (DE live: depreciation in the model was total D&A, which includes the equipment Deere leases to
    # customers; JNJ live: amortization of acquired intangibles counted as depreciation, cash flow four times its
    # history). The cash-flow statement's depreciation line covers every depreciating asset. When the balance sheet
    # carries leased-out equipment or intangibles worth a fifth or more of property, the to-do says so.
    try:
        da = next((d for d in cf_lines if "history" in d and re.search(r"depreciation", d["name"], re.I)
                   and not re.search(r"deferred|tax", d["name"], re.I)), None)
        ppe_d = next((d for d in bs_lines if "history" in d and re.search(
            r"^us-gaap:PropertyPlantAndEquipment(Net|AndFinanceLease)", d.get("concept") or "")
            or ("history" in d and re.match(r"(net )?property", d["name"], re.I) and d.get("kind") == "asset")), None)
        _lastv = lambda d: next((v for v in reversed(d["history"]) if isinstance(v, (int, float))), 0)   # noqa: E731
        other = [d for d in bs_lines if "history" in d and d.get("kind") == "asset" and d is not ppe_d
                 and (re.search(r"SubjectToOrAvailableForOperatingLease|IntangibleAssetsNet|FiniteLivedIntangible",
                                d.get("concept") or "")
                      or re.search(r"on operating leases|intangible", d["name"], re.I))
                 and not re.search(r"goodwill|right.of.use", d["name"], re.I)]
        if da and ppe_d and _lastv(ppe_d) > 0:
            big = [d for d in other if _lastv(d) >= 0.2 * _lastv(ppe_d)]
            if big:
                todo.append(
                    f"depreciation: the cash-flow line '{da['name']}' ({_lastv(da):,.0f} in {years[-1]}) covers more "
                    f"than property: the balance sheet also carries "
                    + ", ".join(f"'{d['name']}' {_lastv(d):,.0f}" for d in big[:3])
                    + f" beside '{ppe_d['name']}' {_lastv(ppe_d):,.0f}. Take property depreciation alone from the "
                      f"property note for the PP&E schedule, and give each of the other assets its own "
                      f"depreciation or amortization line (cf_split), so the PP&E balance is not written down "
                      f"by charges that belong to other assets")
    except (KeyError, TypeError, StopIteration):
        pass
    for d in cf_lines:
        sec = {"us-gaap:NetCashProvidedByUsedInOperatingActivities": "operating",
               "us-gaap:NetCashProvidedByUsedInInvestingActivities": "investing",
               "us-gaap:NetCashProvidedByUsedInFinancingActivities": "financing"}.get(d.get("concept"))
        if sec:
            d.update(forecast=f"{{CF:Cash from {sec} activities}}", step_check=False)
    problems = prob_is + prob_bs + prob_cf

    def find(lst, ln):
        return next((d for d in lst if d["name"] == ln["name"]), None) if ln else None

    # roles on the income statement
    rev = first_with(IS, REVENUE)
    ni = first_with(IS, NET_INCOME)
    if not rev or not ni:
        raise SystemExit("income statement: revenue or net income not found")
    find(is_lines, rev)["role"] = "revenue"
    # v1.18 (MCD live, Dec 9 2026, both runs): McDonald's shows company-operated sales, franchised revenues and
    # other revenues on the income statement with "Total revenues" as their sum. The total then came out as a sum
    # line (no history), and the Revenue sheet, which takes its history from this line, crashed the draft; both
    # runs patched the script by hand. Revenue is built on the Revenue sheet in every model, so the total is the
    # reported line with its history and the component rows leave the income statement (left there they would be
    # forecast a second time beside {Rev:Total revenue}). They are named in the to-do list as a possible split.
    _rv = find(is_lines, rev)
    if "history" not in _rv:
        def _parts(d, seen=None):
            seen = seen if seen is not None else []
            for nm in d.get("sum") or re.findall(r"\{([^{}]+)\}", d.get("formula") or ""):
                c = next((x for x in is_lines if x["name"] == nm), None)
                if c is not None and c not in seen and c is not _rv:
                    seen.append(c)
                    _parts(c, seen)
            return seen
        parts = _parts(_rv)
        _rv["history"] = list(_rv.get("reported") or [rev["values"].get(y) for y in years])
        _rv["history_source"] = _rv.get("reported_source") or ", ".join(
            sorted(set(rev["sources"].values()), key=lambda s: int(s[1:])))
        _rv.pop("sum", None)
        _rv.pop("formula", None)
        if parts:
            shown = "; ".join(f"{c['name']} {[v for v in (c.get('history') or c.get('reported') or [])]}"
                              for c in parts if not c.get("header"))
            is_lines[:] = [d for d in is_lines if d not in parts]
            todo.append(f"revenue (v1.18): the income statement shows '{_rv['name']}' as the sum of its own lines "
                        f"({shown}; {years[0]}-{years[-1]}). The total is kept as one line fed by the Revenue sheet "
                        f"and those rows are left off the income statement. Build the Revenue sheet on the reportable "
                        f"segments as usual; use this split only if it is the better driver view, and cite the 10-K")
    find(is_lines, rev)["forecast"] = "{Rev:Total revenue}"
    for role, concepts in ROLES_IS.items():
        ln = first_with(IS, concepts)
        if ln:
            find(is_lines, ln)["role"] = role
        elif role == "pretax_income":
            # v1.13 (COST): the line is tagged with another concept; take it by its label, so tax gets a rate
            cand = next((d for d in is_lines if not d.get("header") and "role" not in d
                         and re.search(r"before (provision for |the provision for )?(income )?tax", d["name"], re.I)),
                        None)
            if cand:
                cand["role"] = role
            else:
                todo.append(f"income statement: no line for role {role}")
        else:
            todo.append(f"income statement: no line for role {role}")
    # weighted shares: add from XBRL facts when the statement does not show them; EPS becomes a formula
    eps = next((d for d in is_lines if d.get("role") == "eps_diluted"), None)
    at = is_lines.index(eps) + 1 if eps else len(is_lines)
    for role, concept, label in (("shares_basic", "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic",
                                  "Weighted average shares, basic (millions)"),
                                 ("shares_diluted", "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
                                  "Weighted average shares, diluted (millions)")):
        if any(d.get("role") == role for d in is_lines):
            continue
        rec = facts.get(concept, {})
        eps_c = "us-gaap:EarningsPerShareBasic" if role == "shares_basic" else "us-gaap:EarningsPerShareDiluted"

        def millions(r_, y):         # v1.23 (MCD live): a count tagged in millions or thousands is scaled first
            return round(single_shares(r_[str(y)]["val"], implied_shares(facts, y, eps_c)) / 1e6, 3)
        vals = [millions(rec, y) if str(y) in rec else None for y in years]
        one_count = ""
        if sum(v is not None for v in vals) < 3:
            # v1.20 (XOM live): Exxon reports one weighted share count and one earnings-per-share figure (it has no
            # dilution), so there was no diluted share line and each run added one by hand. A company that tags a
            # single basic-and-diluted count, or whose basic and diluted earnings per share are the same figure in
            # every year, has one count: both lines take it.
            rec2 = facts.get("us-gaap:WeightedAverageNumberOfShareOutstandingBasicAndDiluted", {})
            vals2 = [millions(rec2, y) if str(y) in rec2 else None for y in years]
            if sum(v is not None for v in vals2) >= 3:
                vals, one_count = vals2, " (the company reports one count, basic and diluted)"
            elif role == "shares_diluted":
                b_ = next((d for d in is_lines if d.get("role") == "shares_basic" and d.get("history")), None)
                eb = next((d for d in is_lines if d.get("concept") == "us-gaap:EarningsPerShareBasic"), None)
                ed = next((d for d in is_lines if d.get("concept") == "us-gaap:EarningsPerShareDiluted"), None)
                eh = [(x, y_) for x, y_ in zip((eb or {}).get("history") or [], (ed or {}).get("history") or [])
                      if x is not None and y_ is not None]
                if b_ and sum(v is not None for v in b_["history"]) >= 3 \
                        and ((eb and ed and len(eh) >= 2 and all(abs(x - y_) < 0.005 for x, y_ in eh))
                             or (not (eb and ed) and (eb or ed))):
                    vals = list(b_["history"])
                    one_count = (" (no diluted count is reported and basic and diluted earnings per share are "
                                 "the same figure: the basic count is used)")
        if sum(v is not None for v in vals) >= 3:
            is_lines.insert(at, {"name": label.split(" (")[0].replace("Weighted average shares, ", "").capitalize()
                                 + " shares", "label": label, "role": role, "format": "num1", "history": vals,
                                 "history_source": s_facts, "reported": vals, "reported_source": s_facts,
                                 "concept": concept, **({"note": one_count.strip(" ()")} if one_count else {})})
            at += 1
            todo[:] = [t for t in todo if role not in t]
    basic = next((d for d in is_lines if d.get("role") == "shares_basic"), None)
    dil = next((d for d in is_lines if d.get("role") == "shares_diluted"), None)
    if basic and "history" in basic:
        basic["forecast"] = "({Eq:Share count@prev} + {Eq:Share count}) / 2"
        basic["reason"] = "average of opening and closing share count on Changes in Equity"
    if dil and basic and "history" in dil:
        dil["forecast"] = f"{{{basic['name']}}} + {{param}}"
        dil["param"] = {"label": "Dilutive effect (millions of shares)", "format": "num1",
                        "history": f"{{{dil['name']}}} - {{{basic['name']}}}", "base": [None] * nf, "reason": "",
                        "source": ""}
    if eps and dil:
        eps["forecast"] = f"{{{ni['name']}}} / {{{dil['name']}}}"
    eps_b = next((d for d in is_lines if d.get("concept") == "us-gaap:EarningsPerShareBasic"), None)
    if eps_b and basic:
        eps_b["forecast"] = f"{{{ni['name']}}} / {{{basic['name']}}}"

    # balance sheet roles; companies that retire bought-back shares get a zero treasury-stock line
    for role, concepts in ROLES_BS.items():
        ln = first_with(BS, concepts)
        if ln:
            find(bs_lines, ln)["role"] = role
            if role == "cash":
                find(bs_lines, ln).pop("forecast", None)
        elif role in ("treasury_stock", "apic"):
            name = {"treasury_stock": "Treasury stock (model)", "apic": "Additional paid-in capital (model)"}[role]
            i = bs_lines.index(find(bs_lines, tle))
            bs_lines.insert(i, {"name": name, "kind": "equity", "role": role, "history": [0] * len(years),
                                "history_source": "model: not on the company's balance sheet; buybacks or stock "
                                                  "compensation accumulate here in the forecast"})
        else:
            todo.append(f"balance sheet: no {role} line found")
    for role, eq_name, fc in (("retained_earnings", None, "{Eq:Closing retained earnings}"),
                              ("treasury_stock", None, "{Eq:Treasury stock}"),
                              ("apic", None, "{Eq:Additional paid-in capital}")):
        d = next((x for x in bs_lines if x.get("role") == role), None)
        if d and "history" in d:
            d["forecast"] = fc
    # a model-added equity line sits inside the equity total, next to retained earnings
    re_d = next((x for x in bs_lines if x.get("role") == "retained_earnings"), None)
    eq_tot = next((x for x in bs_lines if re_d and re_d["name"] in (x.get("sum") or [])), None)
    for d in [x for x in bs_lines if x["name"].endswith("(model)")]:
        if eq_tot:
            bs_lines.remove(d)
            bs_lines.insert(bs_lines.index(eq_tot), d)
            eq_tot["sum"].append(d["name"])
        else:
            todo.append(f"balance sheet: added '{d['name']}' at zero; add it to the equity total sum")

    # a ProfitLoss line shown only in older filings becomes net income + the minority interest, every year
    pl, nil = first_with(IS, ("us-gaap:ProfitLoss",)), first_with(IS, ("us-gaap:NetIncomeLoss",))
    nci = first_with(IS, ("us-gaap:NetIncomeLossAttributableToNoncontrollingInterest",))
    pl_d = find(is_lines, pl)
    if pl and nil and pl_d and "history" in pl_d and any(v is None for v in pl_d["history"]):
        both = [y for y in years if y in pl["values"] and y in nil["values"]]
        for sgn in (1, -1):
            ok = both and all(abs(nil["values"][y] + sgn * (nci["values"].get(y, 0) if nci else 0) - pl["values"][y])
                              <= TOL for y in both)
            if ok:
                f = f"{{{nil['name']}}}" + (f" {'+' if sgn == 1 else '-'} {{{nci['name']}}}" if nci else "")
                pl_d.pop("history"), pl_d.pop("history_source", None)
                pl_d["formula"] = f
                pl_d["reason"] = "net income plus the minority interest's share; later filings show no minority " \
                                 "interest"
                break
    # reported cash flow: links to the model's forecast where the line has a counterpart
    cfd = {ln["concept"]: find(cf_lines, ln) for ln in CF if ln["concept"] and not ln["member"]
           and not ln["header"] and find(cf_lines, ln)}
    # the cash flow statement may start from consolidated net income (with minority interests): link like to like
    ni_cf_row = next((ln for ln in CF if ln["concept"] in NET_INCOME and not ln["member"] and find(cf_lines, ln)), None)
    ni_is = first_with(IS, (ni_cf_row["concept"], "us-gaap:ProfitLoss")) if ni_cf_row else None
    if ni_cf_row and pl_d and "formula" in pl_d and ni_cf_row["concept"] == "us-gaap:NetIncomeLoss":
        ni_is = pl            # the cash flow starts from consolidated net income
    if ni_cf_row and ni_is:
        ni_cf = find(cf_lines, ni_cf_row)
        ni_cf["ties_to"] = f"IS:{ni_is['name']}"
        ni_cf["forecast"] = f"{{IS:{ni_is['name']}}}"
    elif ni_cf_row:
        todo.append("reported cash flow: its net income line has no counterpart on the income statement")
    # v1.21 (outside review of v1.18, Johnson & Johnson). The dividend line was looked up by two tags and the
    # buyback line by one. J&J tags "Dividends to shareholders" us-gaap:PaymentsOfOrdinaryDividends, so 12.4 billion
    # a year stayed inside its reported FCFE (three-year average 6.3 billion in place of 18.3) and the first
    # forecast year looked like 3.6 times history. Payout lines are now found by tag or, in the financing section,
    # by label; a line that looks like a payout and is not used is named for reconciliation; a company with no
    # payout line is confirmed against the facts before it is called a non-payer.
    pay = payout_lines(cf_lines)
    divs, buys = pay["dividends"], pay["buybacks"]
    div, buy = (divs[0] if divs else None), (buys[0] if buys else None)
    if div and len(divs) == 1:
        div["forecast"] = "-{Eq:Dividends}"
    if buy and len(buys) == 1:
        buy["forecast"] = "{CF:Repurchases}"
    change = next((cfd[c] for c in cfd if "PeriodIncreaseDecrease" in c), None)
    cash_rows = [ln for ln in CF if ln["concept"] and re.search(r"^us-gaap:Cash(CashEquivalents|AndCashEquivalents)"
                                                                 r"[A-Za-z]*(AtCarryingValue|Equivalents)$",
                                                                 ln["concept"]) and not ln["header"]]
    begin = next((find(cf_lines, ln) for ln in cash_rows if re.search(r"begin", ln["label"], re.I)
                  and find(cf_lines, ln)), None)
    end = next((find(cf_lines, ln) for ln in cash_rows if re.search(r"end", ln["label"], re.I)
                and find(cf_lines, ln)), None)
    bs_cash = next((x for x in bs_lines if x.get("role") == "cash"), None)
    if change:
        change.update(forecast="{CF:Net cash flow}", step_check=False)
    if begin:
        begin.update(forecast="{CF:Opening cash}", step_check=False)
    if end:
        end.update(forecast="{CF:Closing cash}", step_check=False)
        if bs_cash:
            end["ties_to"] = f"BS:{bs_cash['name']}"
    confirmed = []
    if change:
        def _paid_as_negative(x):            # payments are printed as negatives on nearly every statement
            return sum(v for v in (x.get("history") or []) if isinstance(v, (int, float))) <= 0
        terms = "".join(f" {'-' if _paid_as_negative(x) else '+'} {{{x['name']}}}" for x in divs + buys)
        sbc, proceeds = pay["stock_comp"], pay["proceeds"]
        bridge = [x for x in ([sbc] if sbc else []) + proceeds]
        fcfe = {"name": "FCFE", "label": "FCFE as reported: net change in cash before dividends and buybacks",
                "bold": True, "role": "fcfe", "blank_before": True, "formula": f"{{{change['name']}}}" + terms,
                "forecast": "{CF:FCFE}" + (" + {Eq:Stock compensation}" if sbc else "")
                            + (" + {Eq:Option exercise proceeds}" if proceeds else ""),
                "step_check": False}
        cf_lines.append(fcfe)
        if bridge:
            # the forecast's FCFE is after stock compensation and before cash from option exercises (rule 0.15b);
            # the reported figure above is before both, so the two are bridged line by line
            parts = []
            if sbc:
                cf_lines.append({"name": "Less stock compensation",
                                 "label": "Less: stock compensation (a cost to today's owners, rule 0.15b)",
                                 "formula": f"-{{{sbc['name']}}}", "forecast": "-{Eq:Stock compensation}",
                                 "step_check": False})
                parts.append("Less stock compensation")
            if proceeds:
                cf_lines.append({"name": "Less cash from stock plans",
                                 "label": "Less: cash from option exercises and stock plans (cash from new "
                                          "shareholders)",
                                 "formula": "".join(f"-{{{x['name']}}}" if i == 0 else f" - {{{x['name']}}}"
                                                    for i, x in enumerate(proceeds)),
                                 "forecast": "-{Eq:Option exercise proceeds}", "step_check": False})
                parts.append("Less cash from stock plans")
            cf_lines.append({"name": "FCFE on the forecast's definition",
                             "label": "FCFE on the forecast's definition (the Derived Cash Flow's FCFE)",
                             "bold": True, "role": "fcfe_comparable",
                             "formula": "{FCFE}" + "".join(f" + {{{n}}}" for n in parts),
                             "forecast": "{CF:FCFE}", "step_check": False})
        # payouts: found, confirmed absent, or to reconcile
        yrs3 = years[-3:]

        def _facts_total(concepts):
            return sum(abs(facts.get(c, {}).get(str(y), {}).get("val") or 0) for c in concepts for y in yrs3) / 1e6
        f_div = _facts_total(DIV_PAID_CONCEPTS)
        f_buy = _facts_total(BUYBACK_CONCEPTS)
        for what, found, in_facts in (("dividend", divs, f_div), ("buyback", buys, f_buy)):
            if found:
                confirmed.append(f"reported cash flow: {what} line " + ", ".join(f"'{x['name']}'" for x in found)
                                 + " is taken out of reported FCFE")
            elif in_facts > 0:
                todo.append(f"reported cash flow: the tagged facts show {in_facts:,.0f} of {what}s paid over "
                            f"{yrs3[0]}-{yrs3[-1]} but no {what} line was found on the cash flow statement. Find the "
                            f"line and put it in the FCFE line's formula (reported FCFE is before {what}s), or the "
                            f"history is understated")
            else:
                confirmed.append(f"reported cash flow: no {what} line on the statement and none in the tagged facts "
                                 f"for {yrs3[0]}-{yrs3[-1]}: confirmed, the company "
                                 + ("paid no dividend" if what == "dividend" else "bought back no stock"))
        for x in pay["unused"]:
            todo.append(f"reported cash flow: '{x['name']}' looks like a payout to shareholders and is not used in "
                        f"reported FCFE ({', '.join(f'{v:,.0f}' for v in (x.get('history') or [])[-3:] if isinstance(v, (int, float)))}). "
                        f"Reconcile it: add it to the FCFE line's formula if it is a dividend or a buyback of "
                        f"common stock, or leave it and say what it is")
        for x in pay["other_owners"]:
            confirmed.append(f"reported cash flow: '{x['name']}' is paid to other owners (noncontrolling or "
                             f"preferred holders), so it stays inside reported FCFE as a use of cash")
        if not sbc and _facts_total(("us-gaap:ShareBasedCompensation",)) > 0:
            todo.append("reported cash flow: no stock compensation line was found on the statement, so reported "
                        "FCFE is before stock compensation and the forecast after it: add the bridge line by hand "
                        "or compare the two with that in mind")
    else:
        todo.append("reported cash flow: net change in cash not found; FCFE line not added")
    if end and bs_cash:
        mine = end.get("history") or end.get("reported") or []
        pairs = [(x, y) for x, y in zip(mine, bs_cash.get("history") or []) if x is not None and y is not None]
        if any(abs(x - y) > 1 for x, y in pairs):
            end.pop("ties_to", None)
            todo.append("reported cash flow: ending cash differs from balance-sheet cash (restricted cash?); "
                        "no tie-out link")

    # equity inputs from facts
    def fact(concept, year=last):
        r = facts.get(concept, {}).get(str(year))
        return r["val"] if r else None
    # v1.23 (MCD live): every share count from the facts is brought to single shares first (single_shares above)
    shares, dil_w, share_scale = year_end_shares(facts, last, pull.get("cover_shares"), todo)
    bought_usd = fact("us-gaap:PaymentsForRepurchaseOfCommonStock")
    bought_sh = fact("us-gaap:TreasuryStockSharesAcquired") or fact("us-gaap:StockRepurchasedDuringPeriodShares")
    bought_sh = single_shares(bought_sh, (abs(bought_usd) / me["last_close"]) if bought_usd and me.get("last_close")
                              else None, like=share_scale, lo=0.2, hi=5.0)
    dps = fact("us-gaap:CommonStockDividendsPerShareDeclared") or fact("us-gaap:CommonStockDividendsPerShareCashPaid")
    if dps is None:
        # v2.4 (Stryker live, Dec 14: no per-share dividend tag, so the draft said 0 and the Cover showed no dividend):
        # dividends paid over the year's average basic shares, as a starting point the run confirms
        paid = fact("us-gaap:PaymentsOfDividends") or fact("us-gaap:PaymentsOfDividendsCommonStock")
        basic = single_shares(fact("us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"), dil_w, like=share_scale)
        if paid and basic and paid > 0 and basic > 0:
            dps = round(abs(paid) / basic, 2)
            todo.append(f"equity: dividend per share is not tagged; {dps:,.2f} = dividends paid {abs(paid) / 1e6:,.0f}M "
                        f"/ average basic shares {basic / 1e6:,.1f}M ({last}). Confirm it from the 10-K and give the "
                        f"newest dividend declaration under cover.dividend_declaration")
    buy_px = round(bought_usd / bought_sh, 2) if bought_usd and bought_sh else None
    for what, v in (("year-end share count", shares), ("dividend per share", dps), ("average buyback price", buy_px)):
        if v is None:
            todo.append(f"equity: {what} not in XBRL facts; take it from the 10-K")
    blank = [None] * nf

    def param(base=None):
        return {"base": base or list(blank), "reason": "", "source": ""}

    equity = {"last_dividend_per_share": dps, "dividend_growth": param(),
              "repurchase_value": param(), "last_buyback_price": buy_px,
              "buyback_price_growth": {"base": "ke", "start": "current_price",
                                       "reason": "first year at the current price; then grows at the cost of equity "
                                                 "(v2.1 spec)"},
              "shares_issued": param(), "stock_compensation": param(), "option_proceeds": param(),
              "treasury_reissued": param(),
              "last_share_count": round(shares / 1e6, 3) if shares else None}
    # draft defaults for the equity inputs, from the last three years of reported cash flows (speed: AMZN run 5
    # blocked once on empty equity inputs). Each is held flat and says so; Claude replaces the ones that matter.
    if not (a.smoke or a.no_defaults):
        def hist(concepts, scale=1e-6, conv=None):
            for c in concepts:
                vals = [fact(c, y) for y in years[-3:]]
                vals = [(conv(v) if conv else v) * scale for v in vals if v is not None]
                if vals:
                    return vals, c.split(":")[1]
            return [], None
        dd = "(draft default; replace if it matters)"
        for field, concepts, what in (
                ("repurchase_value", ("us-gaap:PaymentsForRepurchaseOfCommonStock",), "cash buybacks"),
                ("stock_compensation", ("us-gaap:ShareBasedCompensation", "us-gaap:AllocatedShareBasedCompensationExpense"),
                 "stock compensation expense"),
                ("option_proceeds", ("us-gaap:ProceedsFromStockOptionsExercised",
                                     "us-gaap:ProceedsFromIssuanceOfCommonStock"), "cash from option exercises")):
            vals, c = hist(concepts)
            if field == "repurchase_value":
                bb_hist = [round(abs(v), 1) for v in vals]
            if field == "stock_compensation" and vals:
                v = round(vals[-1], 1)
                reason = f"{v:,.0f}: last reported {what} ({c}), held {dd}"
            elif vals:
                v = round(sum(vals) / len(vals), 1)
                reason = f"{v:,.0f}: {len(vals)}-year average of {what} ({c}), held {dd}"
            else:
                v, reason = 0.0, f"0: no {what} reported in the XBRL facts {dd}"
            equity[field] = {"base": [v] * nf, "reason": reason, "source": s_facts}
        sh, c = hist(("us-gaap:StockIssuedDuringPeriodSharesShareBasedCompensation",
                      "us-gaap:StockIssuedDuringPeriodSharesStockOptionsExercised"),
                     conv=lambda v: single_shares(v, like=share_scale))      # v1.23: in the company's own unit
        v = round(sum(sh) / len(sh), 3) if sh else 0.0
        equity["shares_issued"] = {"base": [v] * nf, "source": s_facts,
                                   "reason": (f"{v:,.2f}M: {len(sh)}-year average of shares issued for equity awards "
                                              f"({c}) {dd}") if sh else f"0: not reported in the XBRL facts {dd}"}
        equity["treasury_reissued"] = {"base": [0.0] * nf, "source": s_facts,
                                       "reason": f"0: treasury shares reissued for awards not modeled {dd}"}
        dps_h = [fact("us-gaap:CommonStockDividendsPerShareDeclared", y) or
                 fact("us-gaap:CommonStockDividendsPerShareCashPaid", y) for y in years[-4:]]
        dps_h = [x for x in dps_h if x]
        gr = round((dps_h[-1] / dps_h[0]) ** (1 / (len(dps_h) - 1)) - 1, 4) if len(dps_h) >= 2 and dps_h[0] > 0 else 0.0
        if equity["last_dividend_per_share"] is None:
            equity["last_dividend_per_share"] = 0.0
        if equity["last_buyback_price"] is None:
            equity["last_buyback_price"] = me.get("last_close")
        equity["dividend_growth"] = {"base": [gr] * nf, "source": s_facts,
                                     "reason": f"{gr:.1%}: dividend per share growth over the last {max(len(dps_h) - 1, 0)} "
                                               f"years {dd}"}
    cs_me = me.get("capital_structure", {})
    # v2.5.2 (Salesforce live, Dec 15 2026): the cover count (796M) was set aside for last year's diluted average
    # (956M) because it sat 17% lower; the gap was the 25 billion buyback already completed (144M shares this year,
    # 10-Q). Shares already repurchased this year come off the comparison, so a completed buyback stays counted.
    bought = 0.0
    try:
        import skeleton as _sk
        _qn, _q = _sk.latest_10q(st, max(fy_by_end))
        if _q:
            bought = _sk.shares_repurchased_ytd(_q["statements"].get("EQ"), str(max(fy_by_end)),
                                                _q["period_end"]) or 0.0
    except Exception:                       # noqa: BLE001
        bought = 0.0
    expect = dil_w - bought * 1e6 if dil_w else dil_w
    if expect is not None and expect <= 0:
        expect = dil_w
    if bought and dil_w and cs_me.get("shares_m") and abs(cs_me["shares_m"] * 1e6 - expect) <= 0.15 * expect \
            and abs(cs_me["shares_m"] * 1e6 - dil_w) > 0.15 * dil_w:
        cs_me = dict(cs_me, shares_source=f"{cs_me.get('shares_source', 'cover page')}; {bought:,.1f}M shares "
                                          f"already repurchased this year (10-Q) explain the drop from last year")
    if dil_w and (not cs_me.get("shares_m") or abs(cs_me["shares_m"] * 1e6 - expect) > 0.15 * expect):
        was = cs_me.get("shares_m")
        cs_me = dict(cs_me, shares_m=dil_w / 1e6,
                     shares_source=f"last year's diluted weighted average (XBRL facts); the cover figure "
                                   f"{'was not found' if not was else f'{was:,.1f}M did not fit'}")
        todo.append("equity: current share count set to last year's diluted weighted average "
                    f"({dil_w / 1e6:,.1f}M); replace it with the latest cover-page count (all classes added)")
    if cs_me.get("shares_m"):
        latest_src = next(iter(src_of_filing.values()))           # the newest filing (a 10-Q when there is one)
        equity["current_share_count"] = {"value": round(cs_me["shares_m"], 6), "source": latest_src,
                                         "reason": f"shares outstanding at the latest cover "
                                                   f"({cs_me.get('shares_source', '')})"}

    # cost of equity from the pull
    peers = [t for t in market["companies"] if t != pull["ticker"]]
    cs = me.get("capital_structure", {})
    peer_rows = []
    for t in peers:
        rec = market["companies"][t]
        pcs = rec.get("capital_structure", {})
        peer_rows.append({"ticker": t, "levered_beta": (rec.get("beta_60m") or {}).get("beta"),
                          "debt_to_equity": pcs.get("debt_to_equity"), "tax_rate": pcs.get("tax_rate"),
                          "source": f"{s_px}, {s_peer}", "reason": ""})
        if pcs.get("missing"):
            todo.append(f"Ke peer {t}: " + "; ".join(pcs["missing"]))
    beta_data = None
    sp = market.get("sp500", {}).get("monthly_closes", {})
    tick = [pull["ticker"]] + peers
    if sp and all(market["companies"].get(t, {}).get("monthly_closes") for t in tick):
        this_month = today.strftime("%Y-%m")
        by_month = {t: {d[:7]: v for d, v in market["companies"][t]["monthly_closes"].items()} for t in tick}
        keys = [k for k in sorted(sp) if k[:7] < this_month and all(k[:7] in by_month[t] for t in tick)][-61:]
        if len(keys) >= 25:
            beta_data = {"source": s_px, "months": keys, "index": [sp[k] for k in keys],
                         "series": {t: [by_month[t][k[:7]] for k in keys] for t in tick}}
    if beta_data is None:
        todo.append("Ke: no month-end prices for a Beta Data sheet; betas stay typed")
    ccs = {"debt_to_equity": cs.get("debt_to_equity"), "tax_rate": cs.get("tax_rate"), "source": f"{s_px}, {s_peer}"}
    try:
        bridge, bridge_todo = debt_bridge(st, bs_lines, cs, src_of_filing, years)
        if bridge:
            used_bs = str(bridge.get("debt_basis", "")).startswith("balance sheet") \
                or "tied to the balance sheet" in str(bridge.get("debt_basis", ""))
            nb = next((v for k, v in sorted(src_of_filing.items(),
                                            key=lambda kv: st[kv[0]]["period_end"], reverse=True)
                       if (st[k].get("statements") or {}).get("BS")), "")
            if bridge.get("debt_to_equity") is None:
                bridge.pop("debt_to_equity", None)
            ccs.update(bridge)
            if used_bs and nb and nb not in _rules_debt.source_ids(ccs["source"]):
                ccs["source"] += f", {nb}"
            todo.extend(bridge_todo)
    except Exception as err:               # noqa: BLE001 - a bridge that cannot be built is said, never guessed
        todo.append(f"debt: the debt behind the debt-to-equity ratio could not be set against the balance sheet "
                    f"({type(err).__name__}); check it against the newest balance sheet by hand")
    ke = {"sp500": {"forward_pe": None, "eps_growth": None, "source": ""},
          "risk_free_rate": market["risk_free"]["value"], "risk_free_source": s_rf,
          "current_price": me.get("last_close"), "price_source": s_px,
          "forward_beta": {"available": False, "reason": ""},
          "comparable_peers": peer_rows,
          "company_capital_structure": ccs,
          "historical_beta": {"value": (me.get("beta_60m") or {}).get("beta"), "source": s_px},
          "erp": 0.065, "erp_source": s_dam,
          "weights": "auto", "weights_reason": ""}
    et_pull = market.get("erp_today") if isinstance(market, dict) else None
    if isinstance(et_pull, dict) and isinstance(et_pull.get("value"), (int, float)):
        # v1.17: read by the pull from Damodaran's home page, so the figure does not depend on a web tool
        ke["erp_today"] = {"value": et_pull["value"], "asof": et_pull["asof"], "quote": et_pull["quote"],
                           "source": add_source("Damodaran, implied equity risk premium for the S&P 500 (home page, "
                                                "trailing 12 month with adjusted payout)", et_pull["asof"],
                                                et_pull.get("url", ""))}
    todo.append("revenue (v1.11): build the largest line(s) as volume x price from the company's operating metrics or "
                "a cited estimate (SKILL.md step 3); or set `revenue.driver_reason`")
    todo.append("Ke (v1.10): keep `erp` 6.5%; "
                + ("`erp_today` is filled from Damodaran's page by the pull (keep it)" if ke.get("erp_today") else
                   "add `erp_today: {value, asof, source, quote}` (Damodaran's implied equity risk premium, the "
                   "first of his five figures, dated)") + " for the second value line; set `lead` (historical or comparable), "
                "`lead_tests` and `lead_reason`; cite `analyst_range` (what analysts use for this company's cost of "
                "equity)")
    if beta_data:
        ke["beta_data"] = beta_data
    # cited Ke inputs shipped with a demo pack (S&P 500 forward P/E, consensus EPS): fill them, with their pages
    cited_path = os.path.join(a.data_dir, "cited_inputs.json")
    if os.path.exists(cited_path):
        with open(cited_path, encoding="utf-8") as fh:
            cited = json.load(fh)
        spc = cited.get("sp500") or {}
        if spc.get("forward_pe") is not None:
            sv = spc.get("source") or {}
            sid = add_source(sv.get("title", "S&P 500 forward P/E"), sv.get("date", ""), sv.get("url", ""))
            ke["sp500"] = {"forward_pe": spc["forward_pe"], "eps_growth": spc.get("eps_growth"), "source": sid,
                           "horizon": spc.get("horizon", "1y")}
            if ke["sp500"]["horizon"] != "5y":
                todo.append("Ke: the pack's S&P 500 EPS growth is a one-year figure; replace it with a cited 5-year "
                            "consensus growth rate and set `horizon: 5y` (rule 0.3)")
        ce = cited.get("consensus_eps") or {}
        if ce.get("forward_eps") is not None:
            ids = [add_source(sv.get("title", "consensus EPS"), sv.get("date", ""), sv.get("url", ""))
                   for sv in ce.get("sources", [])]
            ke["forward_beta"] = {"available": True, "forward_eps": ce["forward_eps"],
                                  "eps_growth": ce.get("eps_growth"), "horizon": ce.get("horizon", "1y"),
                                  "source": ", ".join(ids),
                                  "reason": "consensus from the demo pack's cited_inputs.json; replace it with a "
                                            "newer cited page if you can reach one"}
            if ke["forward_beta"]["horizon"] != "5y":
                todo.append("Ke: the pack's company EPS growth is next year's growth; replace it with the cited "
                            "consensus 5-year EPS growth rate and set `horizon: 5y` (rule 0.3, v1.5)")

    if not peers:
        todo.append("Ke: no peers pulled; rerun pull_data.py with --peers")

    # brand: colours and logo for the house style (scripts/house_style.py); a demo pack ships its colours
    brand = {"primary": None, "secondary": None, "logo": None, "source": ""}
    bpath = os.path.join(a.data_dir, "brand.json")
    if os.path.exists(bpath):
        with open(bpath, encoding="utf-8") as fh:
            brand.update(json.load(fh))
    if not brand["primary"]:
        todo.append("brand: the company's primary and secondary colours (hex) and a PNG logo saved as "
                    "brand/logo.png in the run folder, with the page they came from (SKILL.md step 4, Cover)")
    elif not brand["logo"]:
        todo.append("brand: no logo yet; save a PNG as brand/logo.png in the run folder if you can get one")

    # terminal return on new equity (Sravan, Dec 6 2026): a draft from reported ROE; Claude sets the cited value
    roes = []
    for y in years[-5:]:
        ni_v, e1, e0 = fact("us-gaap:NetIncomeLoss", y), fact("us-gaap:StockholdersEquity", y), \
            fact("us-gaap:StockholdersEquity", y - 1)
        if ni_v is not None and e1 and e0 and (e0 + e1) > 0:
            roes.append(ni_v / ((e0 + e1) / 2))
    if roes:
        r_avg = round(sum(roes) / len(roes), 4)
        # v1.15: a starting point computed the same way on every run (rules.terminal_return_anchor). The draft
        # uses the cost of equity it can see (risk-free + past beta x 6.5%); the checker recomputes with the final.
        import rules as _rules
        r_med = round(_rules.median(roes), 4)
        beta_h = (me.get("beta_60m") or {}).get("beta")
        ke_est = (rf["value"] + beta_h * 0.065) if rf.get("value") is not None and beta_h else None
        anchor, how = _rules.terminal_return_anchor(r_med, ke_est)
        start = anchor if anchor is not None else r_avg
        roe_draft = {"value": start, "default_value": r_avg, "roe_median": r_med, "source": s_facts,
                     "reason": (f"{start:.1%}: {how}" if anchor is not None else
                                f"{r_avg:.1%}: average reported return on equity over {len(roes)} years")
                               + " (draft default: keep it within 3 points unless the company gives a named reason "
                                 "to expect more or less on new investment forever, and say why)"}
    else:
        roe_draft = {"value": None, "source": "", "reason": ""}
        todo.append("DCF: no ROE history in the XBRL facts; set dcf.terminal_return_on_equity with a source")
    import rules as _rules2
    _rev = next((ln for ln in is_lines if ln.get("role") == "revenue"), None)
    g_anchor, g_how = _rules2.terminal_growth_anchor((_rev or {}).get("history") or [])
    fye = pull["fiscal_year_end"] or "12-31"
    model = {
        # v2.4 (look review, Sravan "apply"): the name a reader knows (Stryker, McDonald's), from the 10-K cover's
        # registrant name or the SEC's (pull.json keeps the SEC's own)
        "company": {"name": _rules_debt.display_name(pull.get("registrant_name"), pull["name"]),
                    "ticker": pull["ticker"], "exchange": (pull.get("exchanges") or [""])[0],
                    "sector": sector_of(pull.get("sic")), "industry": pull.get("sic_description") or "",
                    "fiscal_year_end": fye,
                    "units": "USD millions", "valuation_date": today.isoformat(),
                    "valuation_date_reason": (f"demo pack: prices as of {demo_date}, so the model is valued on that "
                                              f"date" if demo_date else
                                              f"draft date: prices pulled on {today.isoformat()}; fixed so a "
                                              f"resumed run keeps the same date"),
                    "history_years": years,
                    "forecast_years": [f"{last + i}E" for i in range(1, nf + 1)],
                    "last_actual_period_end": max(fy_by_end),
                    "forecast_period_ends": period_ends,
                    "forecast_period_ends_basis": period_basis},
        "brand": brand,
        "sources": sources, "review_mode": a.review,
        **({"stop_1_approved": False, "stop_2_approved": False} if a.review else {}),
        "revenue": {"title": "Revenue model", "depth": "",
                    "lines": [{"name": "Total revenue", "role": "total_revenue", "bold": True,
                               "history": find(is_lines, rev)["history"],
                               "history_source": find(is_lines, rev)["history_source"],
                               "reported": find(is_lines, rev).get("reported") or find(is_lines, rev)["history"],
                               "reported_source": find(is_lines, rev).get("reported_source", "")}]},
        "income_statement": {"title": "Income statement", "net_income_line": ni["name"], "lines": is_lines},
        "balance_sheet": {"title": "Balance sheet", "total_assets_line": ta["name"],
                          "total_liabilities_and_equity_line": tle["name"], "lines": bs_lines},
        "cash_flow_history": {"title": "Reported cash flow statement (10-K)", "lines": cf_lines},
        "schedules": {"title": "Schedules", "lines": []},
        "equity": equity, "cost_of_equity": ke,
        "dcf": {"terminal_return_on_equity": roe_draft, "terminal_growth": g_anchor, "terminal_growth_default": g_anchor,
                "terminal_growth_basis": g_how, "terminal_growth_reason": g_how, "terminal_policy": "constant_leverage",
                "terminal_policy_reason": "terminal-year debt grows at g, so leverage stays constant (Sravan, "
                                          "December 4)"},
        "cover": {"dividend_yield": round(dps / me["last_close"], 4) if dps and me.get("last_close") else None,
                  "rating_rationale": ""},
    }
    defaulted = [] if (a.smoke or a.no_defaults) else draft_defaults(model)
    skel = []
    if not (a.smoke or a.no_defaults):
        import glob
        import skeleton
        notes = {}
        for fn in glob.glob(os.path.join(a.data_dir, "notes_*.md")):
            key = os.path.basename(fn)[6:-3].replace("_", " ", 1)
            with open(fn, encoding="utf-8") as fh:
                notes[key] = fh.read()
        try:
            skel = skeleton.apply(model, st, notes, fy_by_end, src_of_filing)
        except Exception as err:              # the skeleton is a speed-up; a draft without it is still a draft
            skel = [f"skeleton: skipped ({type(err).__name__}: {err}); build revenue and year 1 by hand"]
        try:                                  # v2.3: report only (earnings quality scan)
            pd_ = skeleton.property_depreciation(model, facts, years, s_facts)
            if pd_:
                skel.append(pd_)
        except Exception:                     # noqa: BLE001
            pass
        try:                                  # v2.5.1: intangibles run off on the Schedules sheet (GD pattern)
            it_ = skeleton.intangibles_schedule(model, facts, years, s_facts)
            if it_:
                skel.append(it_)
        except Exception as err:              # noqa: BLE001
            skel.append(f"intangibles: no schedule drafted ({type(err).__name__}: {err}); build it by hand")
        # lines the schedules now drive are no longer on a draft default
        sch_driven = {f"{w}: {d['name']}" for w, sec in (("income statement", "income_statement"),
                                                          ("balance sheet", "balance_sheet"))
                      for d in model[sec]["lines"] if "{Sch:" in str(d.get("forecast", ""))}
        defaulted = [x for x in defaulted if x not in sch_driven]
    stakes = []
    if not a.smoke:
        try:
            ta_h = next((d.get("history") or d.get("reported") for d in bs_lines
                         if d.get("name") == model["balance_sheet"]["total_assets_line"]), None) or []
            ta_last = next((v for v in reversed(ta_h) if isinstance(v, (int, float))), None)
            stakes = skeleton.stake_candidates(notes, ta_last)
        except Exception:                  # noqa: BLE001
            stakes = []
    # v1.16 (CRM $12.2B, DAL $3.8B live): one run added the stakes and the other never listed them. Material
    # candidates now sit in the model as entries that are shown and not added until the run answers the tests.
    try:
        import rules as _r16
        mcap = (cs_me.get("market_cap_musd") or (cs_me.get("shares_m") or 0) * (me.get("last_close") or 0))
        model["dcf"]["stake_candidates"] = [dict(x, source=src_of_filing.get(x["filing"], "")) for x in stakes]
        # v1.21 (review): the candidates below 2% are judged together, as the three tests judge listed stakes;
        # when they add up to 2% or more each takes a call. Repeated disclosures of one stake are counted once.
        call_, how_ = _r16.stakes_to_call(stakes, mcap)
        own_ = [x for x in call_ if abs(x["value_musd"]) >= _r16.MATERIAL_STAKE * mcap][:3]
        big = own_ + [x for x in call_ if abs(x["value_musd"]) < _r16.MATERIAL_STAKE * mcap]
        if big and not model["dcf"].get("non_operating_assets"):
            model["dcf"]["non_operating_assets"] = [
                {"name": x["name"], "value_musd": x["value_musd"], "basis": "filing", "include": None,
                 "earnings_in_forecast": None, "reason": "", "source": src_of_filing.get(x["filing"], ""),
                 "quote": x["quote"]} for x in big]
            todo.append("stakes (v1.16): " + "; ".join(f"{x['name']} {x['value_musd']:,.0f}" for x in big)
                        + " found in the newest filing and at least 2% of the market value"
                        + (f" (alone or together: {how_})" if how_ else "") + ". Each is listed under "
                        "dcf.non_operating_assets, shown and not added. Answer `earnings_in_forecast`, set `include` "
                        "as the three tests say (or give `override_reason`), write the reason; delete an entry only "
                        "when it repeats another (a total and its parts), and say so in `dcf.stakes_reason`")
        hint = _r16.volume_hint(pull.get("sic"))
        if hint:
            model["revenue"]["volume_hint"] = hint
            todo.append(f"revenue (v1.16): companies in this industry ({pull.get('sic_description') or pull.get('sic')}) "
                        f"report {hint}. Build the largest line from it")
    except Exception:                  # noqa: BLE001
        pass
    try:
        if bb_hist:
            model["company"].setdefault("year1_evidence", {})["repurchase_history"] = bb_hist
    except NameError:
        pass
    model["company"].setdefault("guidance", {k: {"found": None, "text": "", "quote": "", "source": ""}
                                             for k in ("revenue", "margin_or_eps", "tax_rate", "capex", "buybacks")})
    model["company"]["guidance"]["tax_rate"].setdefault("basis", "")     # v1.17: gaap | non_gaap
    model["company"]["guidance"]["tax_rate"].setdefault("rate", None)
    # v1.13: the two lead-beta tests, answered from the filings so every run starts from the same answer
    try:
        import rules
        hist = lambda nm, lst: next((d.get("history") for d in lst if d.get("name") == nm), None)  # noqa: E731
        debt_h = [d.get("history") for d in bs_lines if d.get("debt") and d.get("role") != "credit_line"
                  and d.get("history")]
        debt_tot = [sum(v for v in col if isinstance(v, (int, float))) for col in zip(*debt_h)] if debt_h else []
        rev_h = next((d.get("history") for d in is_lines if d.get("role") == "revenue"), None)
        tests, evid = rules.lead_tests_auto(
            rev_h, hist(model["income_statement"]["net_income_line"], is_lines) or
            next((d.get("reported") for d in is_lines
                  if d.get("name") == model["income_statement"]["net_income_line"]), None),
            debt_tot, hist(model["balance_sheet"]["total_assets_line"], bs_lines) or
            next((d.get("reported") for d in bs_lines
                  if d.get("name") == model["balance_sheet"]["total_assets_line"]), None),
            len((ke.get("beta_data") or {}).get("months") or []) - 1 if ke.get("beta_data") else None)
        if rules.lead_from(tests):
            ke["lead"] = rules.lead_from(tests)
            ke["lead_tests"] = tests
            ke["lead_tests_basis"] = evid
            ke["lead_reason"] = ""
    except Exception:                  # noqa: BLE001 - the tests are then Claude's to answer
        pass
    need_fc = [f"{sec}: {d['name']}" for sec, lst in (("income statement", is_lines), ("balance sheet", bs_lines))
               for d in lst if not d.get("header") and "sum" not in d and "formula" not in d
               and "forecast" not in d and d.get("role") != "cash"]
    if a.smoke:
        smoke(model, need_fc)
    with open(a.out, "w", encoding="utf-8") as fh:
        note = "SMOKE TEST: placeholders, not a model." if a.smoke else ""
        fh.write(f"# Draft from scripts/draft_model.py, {dt.date.today().isoformat()}. History is copied from the "
                 f"statement pages;\n# Claude makes every forecast call. {note}\n")
        yaml.safe_dump(model, fh, sort_keys=False, width=140, allow_unicode=True)
    # v1.2: the draft is also kept unchanged as model.draft.yaml, with a short decisions.yaml listing the open calls;
    # scripts/compile_model.py applies decisions.yaml to the draft and rewrites model.yaml (the audit trail)
    if not a.smoke:
        rd = os.path.dirname(os.path.abspath(a.out))
        with open(os.path.join(rd, "model.draft.yaml"), "w", encoding="utf-8") as fh:
            fh.write("# The draft. Do not edit: write your calls in decisions.yaml and run scripts/compile_model.py\n")
            yaml.safe_dump(model, fh, sort_keys=False, width=140, allow_unicode=True)
        # v1.21: the figures read from the filings, apart from the model and read-only. The compiler and the
        # checker compare the model with this file, so a figure retyped in passing no longer goes unseen.
        try:
            import json as _json
            import stat as _stat
            ex_p = os.path.join(rd, _rules_debt.EXTRACT_FILE)
            if os.path.exists(ex_p):
                os.chmod(ex_p, _stat.S_IRUSR | _stat.S_IWUSR | _stat.S_IRGRP | _stat.S_IROTH)
            with open(ex_p, "w", encoding="utf-8", newline="\n") as fh:
                _json.dump(_rules_debt.filing_extract(model), fh, indent=1)
            os.chmod(ex_p, _stat.S_IRUSR | _stat.S_IRGRP | _stat.S_IROTH)
        except OSError as err:
            print(f"note: could not write {_rules_debt.EXTRACT_FILE} ({err}); the compiler compares with the draft")
        dpath = os.path.join(rd, "decisions.yaml")
        if os.path.exists(dpath):
            print(f"kept the existing {dpath} (your calls); delete it to start from the template")
        else:
            with open(dpath, "w", encoding="utf-8") as fh:
                fh.write(decisions_template(model))
    rep = os.path.splitext(a.out)[0] + ".draft.md"
    # rule 0.17a: the draft never has it, and the checker blocks a model without it
    if not any("{Rev:Operating income}" in str(d.get("forecast", "")) for d in is_lines):
        if any(d.get("name") == "Operating income" for d in (model.get("revenue") or {}).get("lines") or []):
            # v2.4: segment profit drafted from the note for a company with no operating income line
            todo.insert(0, "revenue: segment operating income is drafted from the 10-K segment note, but the income "
                           "statement has no operating income line to tie it to. Add corporate items from the note's "
                           "reconciliation to pretax income as their own line(s) in `Operating income`, and balance one "
                           "income statement cost line to `{Rev:Operating income}` (SKILL.md step 3)")
        else:
            todo.insert(0, "revenue: add operating income by segment (a margin per segment the 10-K reports profit "
                           "for, or one total margin), sum it to `Operating income`, and balance one income statement "
                           "cost line to `{Rev:Operating income}` (SKILL.md step 3)")
    with open(rep, "w", encoding="utf-8") as fh:
        import runlog
        fh.write(f"# Draft notes: {pull['name']} ({pull['ticker']}), skill version {runlog.VERSION}\n\n")
        fh.write(f"- Income statement {len([d for d in is_lines if not d.get('header')])} lines, balance sheet "
                 f"{len([d for d in bs_lines if not d.get('header')])}, reported cash flow "
                 f"{len([d for d in cf_lines if not d.get('header')])}; totals found as sums: "
                 f"{sum('sum' in d for d in is_lines + bs_lines + cf_lines)}\n")
        fh.write(f"- Lines needing a forecast call: {len(need_fc)}\n")
        fh.write("".join(f"- {x}\n" for x in skel))
        fh.write("".join(f"- {x}\n" for x in confirmed))
        if stakes:
            fh.write("\n## Stakes and investments found in the newest filing (v1.13)\n\n"
                     "Use these figures and quotes when a stake goes into `dcf.non_operating_assets` (`basis: "
                     "filing`). Whether to add one is your call from the three tests (rule 0.22); a line here is not "
                     "a recommendation to add it.\n\n| Balance | $ millions | Filing | Quote | Page |\n|---|---|---|---|---|\n")
            fh.write("".join(f"| {x['name']} | {x['value_musd']:,.1f} | {x['filing']} | {x['quote']} | {x['url']} |\n"
                             for x in stakes))
        fh.write("\n## To do\n\n")
        fh.write("\n".join(f"- {t}" for t in todo + [f"statement vs XBRL: {p}" for p in problems]) or "- nothing")
        fh.write("\n\n## Lines needing a forecast\n\n" + "\n".join(f"- {n}" for n in need_fc) + "\n")
        if defaulted:
            fh.write("\n## Lines on a draft default (3-year average ratio, or held flat)\n\nKeep a default only "
                     "where the line is small or steady. Replace it with a call (reason + source) where the line "
                     "moves value: working capital for a retailer, capex-linked lines, anything with guidance.\n\n"
                     + "\n".join(f"- {n}" for n in defaulted) + "\n")
    try:        # v1.8 (speed): the layout Claude otherwise dumps the draft to learn, one line per model line
        with open(rep, "a", encoding="utf-8") as fh:
            fh.write(line_map(model))
    except Exception:                  # noqa: BLE001 - the map is a convenience
        pass
    import runlog
    print(f"skill version {runlog.VERSION}")
    print(f"wrote {a.out} and {rep}: {len(defaulted)} lines on draft defaults; {len(need_fc)} lines need a forecast; {len(todo)} to-do; "
          f"{len(problems)} statement/XBRL disagreements")
    return 0



FLAT_WORDS = ("goodwill", "trademark", "intangible", "investment", "deferred", "held for sale", "noncurrent",
              "non-current", "other assets", "other liabilities", "pension", "lease")


def line_map(model):
    """Every line's key in decisions.yaml (`Sheet:Name`), how it forecasts, and its assumption row, so the draft
    and the scripts need not be read to learn the layout (AMZN v1.6/v1.7: more than half the commands before the
    first compile were such dumps)."""
    out = ["\n## Line map (keys for decisions.yaml `params:`; format in references/format.md)\n",
           "`Sheet:Line name` | how it forecasts | assumption row (draft base, first and last year)\n"]
    for tag, sec in (("Rev", "revenue"), ("IS", "income_statement"), ("Sch", "schedules"), ("BS", "balance_sheet")):
        lines = (model.get(sec) or {}).get("lines") or []
        if not lines:
            continue
        out.append(f"\n**{tag}** ({sec})\n")
        for ln in lines:
            if ln.get("header"):
                out.append(f"- _{ln.get('name')}_ (header)")
                continue
            how = ("sum of " + ", ".join(map(str, ln["sum"])) if "sum" in ln else
                   ln.get("forecast") or ln.get("formula") or ("history only" if ln.get("history_only") else
                                                                 "NO FORECAST YET"))
            p = ln.get("param") or {}
            base = p.get("base")
            b_txt = (f"{base[0]} .. {base[-1]}" if isinstance(base, list) and base else str(base)) if p else ""
            tags = ", ".join(f"{k}: {ln[k]}" for k in ("role", "debt", "cf_section") if ln.get(k))
            out.append(f"- `{tag}:{ln.get('name')}` | {how}" + (f" | {p.get('label', 'param')}: {b_txt}" if p else "")
                       + (f" | {tags}" if tags else ""))
    out.append("\n**Other inputs** (set under `set:` by dotted path): " + "; ".join(
        f"`{sec}`: " + ", ".join(sorted(k for k in (model.get(sec) or {}) if k != "lines"))
        for sec in ("dcf", "equity", "cost_of_equity", "cover", "revenue", "income_statement") if model.get(sec)))
    return "\n".join(out) + "\n"


def _avg_ratio(num_hist, den_hist, n=3):
    pairs = [(a, b) for a, b in zip(num_hist, den_hist) if isinstance(a, (int, float)) and isinstance(b, (int, float))
             and b][-n:]
    return round(sum(a / b for a, b in pairs) / len(pairs), 4) if pairs else 0.0


def member_share(d, is_lines, nf):
    """v2.5.2 (Delta live, Dec 15 2026: passenger, cargo and other revenue came to 88.67 billion in year 1 against
    total revenue of 73.13 billion). A line that splits a reported total by member (passenger, cargo, other) is a
    share of that total, so the parts add up in every forecast year: last year's share, held (draft default)."""
    face = next((x for x in is_lines if x.get("concept") == d.get("concept") and not x.get("member")
                 and not x.get("header") and (x.get("history") or x.get("reported"))), None)
    if not face:
        return False
    tot = _last(face.get("history") or face.get("reported"))
    v = _last(d["history"])
    if not tot or not isinstance(v, (int, float)):
        return False
    sh = round(v / tot, 4)
    d["forecast"] = f"{{{face['name']}}} * {{param}}"
    d["param"] = {"label": f"Share of {face.get('label') or face['name']}".replace("Share of Total", "Share of total"),
                  "format": "pct",
                  "history": f"{{{d['name']}}} / {{{face['name']}}}", "base": [sh] * nf,
                  "reason": f"{sh:.1%}: last year's share of {face['name']}, held, so the parts add up to the total "
                            f"every year (draft default; replace if it matters)",
                  "source": d.get("history_source", "")}
    return True


def _last(hist):
    vals = [v for v in hist if isinstance(v, (int, float))]
    return vals[-1] if vals else 0.0


def _stale(d):
    """v1.16 (UPS, XOM, DAL live): a line with figures in earlier years and none in the latest year is one the
    company stopped reporting (renamed, merged into another line). `_last` gave its old amount, so UPS carried
    $2.4B a year of 'Investment income and other' from 2022, Exxon $32B of 2021 liabilities and Delta its inventory
    three times; every run zeroed them by hand."""
    h = d.get("history") or []
    return bool(h) and not isinstance(h[-1], (int, float)) and any(isinstance(v, (int, float)) and v for v in h)


def draft_defaults(model):
    """A starting method for every line that needs a forecast, so Claude edits the calls that matter instead of
    typing every line (speed: the AMZN run spent ~17 of 23 minutes writing the model file). Each default says so in
    its reason; the checker lists them. Operating income, pretax income and debt schedules stay for Claude."""
    nf = len(model["company"]["forecast_years"])
    is_lines, bs_lines = model["income_statement"]["lines"], model["balance_sheet"]["lines"]
    rev = next((d for d in is_lines if d.get("role") == "revenue"), None)
    pre = next((d for d in is_lines if d.get("role") == "pretax_income"), None)
    if not rev:
        return []
    done = []
    seen_oi = False

    def needs(d):
        return not (d.get("header") or "sum" in d or "formula" in d or "forecast" in d or d.get("role") == "cash"
                    or "history" not in d)

    def ratio(d, driver, label, expr_driver, what):
        r = _avg_ratio(d["history"], driver.get("history") or driver.get("reported"))
        d["forecast"] = f"{expr_driver} * {{param}}"
        d["param"] = {"label": label, "history": f"{{{d['name']}}} / {expr_driver}", "base": [r] * nf,
                      "reason": f"{r:.1%}: 3-year average of {what} (draft default; replace if it matters)",
                      "source": d.get("history_source", "")}

    # v1.13 (COST, Dec 8 2026): net income shown after a 'net income including noncontrolling interests' line was
    # left as a typed amount held flat, so profit did not move with revenue. It is the line above less (or plus)
    # the lines between, whichever the reported years show.
    ni_name = model["income_statement"].get("net_income_line")
    ni = next((d for d in is_lines if d.get("name") == ni_name), None)
    if ni is not None and needs(ni):
        i = is_lines.index(ni)
        j = next((k for k in range(i - 1, max(i - 4, -1), -1)
                  if "formula" in is_lines[k] or "sum" in is_lines[k]), None)
        mid = [d for d in is_lines[j + 1:i] if not d.get("header")] if j is not None else None
        top_h = None
        if j is not None:
            t = is_lines[j]
            top_h = t.get("reported") or t.get("history")
        if j is not None and len(mid) <= 2 and top_h:
            import itertools
            for signs in itertools.product((-1, 1), repeat=len(mid)):
                ok = all(abs((a or 0) + sum(sg * ((m_.get("history") or [0] * 9)[y] or 0)
                                            for sg, m_ in zip(signs, mid)) - b) <= 1.5
                         for y, (a, b) in enumerate(zip(top_h, ni["history"]))
                         if isinstance(a, (int, float)) and isinstance(b, (int, float)))
                if ok:
                    ni["formula"] = "{%s}" % is_lines[j]["name"] + "".join(
                        f" {'+' if sg > 0 else '-'} {{{m_['name']}}}" for sg, m_ in zip(signs, mid))
                    ni["reported"] = list(ni.pop("history"))
                    ni["reported_source"] = ni.pop("history_source", "")
                    done.append(f"income statement: {ni['name']} (formula from the line above)")
                    break
    for d in is_lines:
        if d.get("role") == "operating_income":
            seen_oi = True
        if not needs(d) or d.get("role") in ("operating_income", "pretax_income", "revenue"):
            continue
        if _stale(d) and not d.get("role"):
            yr = [y for y, v in zip(model["company"]["history_years"], d["history"]) if isinstance(v, (int, float))][-1]
            d["forecast"] = "{param}"
            d["param"] = {"label": "Amount", "base": [0.0] * nf,
                          "reason": f"0: not reported after {yr}; the latest 10-K no longer shows this line, so "
                                    f"nothing is carried forward (draft default; replace if it matters)",
                          "source": d.get("history_source", "")}
            done.append(f"income statement: {d['name']} (stale, zero)")
            continue
        # v1.21 (outside review, Deere): an income statement with no operating income line gave every line below
        # it the "% of revenue" default, the per-share lines included: dividends declared per share came out as
        # 4.77 in the first forecast year beside 6.48 on Changes in Equity. A per-share figure is never a share of
        # sales. A dividend per share is the equity schedule's figure (one driver for both sheets); any other
        # per-share line is held at its last reported amount.
        if d.get("format") == "num2" or PER_SHARE.search(d.get("concept") or "") \
                or re.search(r"per (common |ordinary |diluted |basic )?share|\(in dollars per share\)|\(usd per share\)",
                             d["name"], re.I):
            if re.search(r"dividend", d["name"] + " " + (d.get("concept") or ""), re.I):
                paid = re.search(r"\bpaid\b|CashPaid", d["name"] + " " + (d.get("concept") or ""), re.I)
                d["forecast"] = "{Eq:Dividend per share}"
                h = [v for v in d["history"] if isinstance(v, (int, float))]
                d["reason"] = ("the dividend per share on Changes in Equity, so the two sheets show one figure"
                               + (f"; the filing's paid figure trails the declared one by a quarter (last "
                                  f"reported {h[-1]:,.2f} paid), and the model pays what it declares within "
                                  f"the year" if paid and h else "") + " (draft default)")
                d["source"] = d.get("history_source", "")
                done.append(f"income statement: {d['name']} (linked to the equity schedule)")
            else:
                v = round(_last(d["history"]), 4)
                d["forecast"] = "{param}"
                d["param"] = {"label": "Amount per share", "format": "num2", "base": [v] * nf,
                              "reason": f"{v:,.2f}: a per-share figure, held at the last reported amount (draft "
                                        f"default; replace if it matters)", "source": d.get("history_source", "")}
                done.append(f"income statement: {d['name']} (per share, held)")
            continue
        # v1.13: a pretax line that is a sum has `reported`, not `history`; tax was then held as a flat amount
        if d.get("role") == "tax" and pre and (pre.get("history") or pre.get("reported")):
            ratio(d, pre, "Effective tax rate", f"{{{pre['name']}}}", "the effective tax rate")
        elif not seen_oi:
            ratio(d, rev, "% of revenue", f"{{{rev['name']}}}", f"{d['name'].lower()} / revenue")
        elif d.get("member") and member_share(d, is_lines, nf):
            done.append(f"income statement: {d['name']} (share of its total)")
            continue
        else:
            v = round(_last(d["history"]), 3)
            d["forecast"] = "{param}"
            d["param"] = {"label": "Amount", "base": [v] * nf,
                          "reason": f"{v:,.0f}: held at the last reported amount (draft default; replace if it "
                                    f"matters)", "source": d.get("history_source", "")}
        done.append(f"income statement: {d['name']}")
    dil = next((d for d in is_lines if d.get("role") == "shares_diluted"), None)
    bas = next((d for d in is_lines if d.get("role") == "shares_basic"), None)
    if dil and bas and dil.get("param") and dil["param"].get("base", [None])[0] is None \
            and dil.get("history") and bas.get("history"):
        v = round(_last(dil["history"]) - _last(bas["history"]), 3)
        dil["param"].update(base=[v] * nf, reason=f"{v:,.1f}M: the last reported dilutive effect, held (draft "
                                                  f"default; replace if it matters)",
                            source=dil.get("history_source", ""))
        done.append(f"income statement: {dil['name']}")
    # v1.22 (Sravan, Dec 13 2026: "Hold both flat to start"). A finance arm borrows to lend. The draft held every
    # borrowing line flat and grew the lending with sales (the receivables default), so the two started on different
    # bases and the gap landed in owners' cash flow; on Deere's published model the same mismatch, the other way
    # round, moved the value by 9.5%. With a finance arm flagged, the lines the arm funds with borrowings (lending
    # to customers, equipment leased out to them) start held flat as the borrowings do. A starting point only: the
    # run changes either side with a reason, and the checker still compares the two.
    arm = bool(((model.get("cost_of_equity") or {}).get("company_capital_structure") or {}).get("finance_arm"))
    for d in bs_lines:
        name = d["name"].lower()
        if not needs(d) or "property" in name or "pp&e" in name:     # PP&E needs its schedule (capex, depreciation)
            continue
        if _stale(d) and not d.get("role") and not d.get("debt"):
            yr = [y for y, v in zip(model["company"]["history_years"], d["history"]) if isinstance(v, (int, float))][-1]
            d["forecast"] = "{prev}"
            d["reason"] = (f"0: not reported after {yr}; the latest 10-K no longer shows this line, so it stays "
                           f"empty (draft default; replace if it matters)")
            done.append(f"balance sheet: {d['name']} (stale, zero)")
            continue
        if arm and d.get("kind") == "asset" and not d.get("role") \
                and _rules_debt.finance_arm_lending(d.get("concept"), d.get("label") or d["name"]):
            d["forecast"] = "{prev}"
            d["reason"] = ("held flat at the last reported value, as the borrowings that fund it are: the finance "
                           "arm borrows to lend, so the two start on one basis (draft default; if you grow this "
                           "line, grow the arm's borrowings on the same basis and give the reason)")
            done.append(f"balance sheet: {d['name']} (finance arm: held, like the borrowings)")
            continue
        if d.get("debt") or d.get("kind") == "equity" or any(w in name for w in FLAT_WORDS):
            d["forecast"] = "{prev}"
            why = ("replace with the debt schedule" if d.get("debt") else "replace if it matters")
            d["reason"] = f"held flat at the last reported value (draft default; {why})"
        elif "receivable" in name:
            r = round(_avg_ratio(d["history"], rev["history"]) * 365, 1)
            d["forecast"] = f"{{IS:{rev['name']}}} * {{param}} / 365"
            d["param"] = {"label": "Days of revenue", "format": "num1",
                          "history": f"{{{d['name']}}} / {{IS:{rev['name']}}} * 365", "base": [r] * nf,
                          "reason": f"{r:.1f} days: 3-year average (draft default; replace if it matters)",
                          "source": d.get("history_source", "")}
        else:
            ratio(d, rev, "% of revenue", f"{{IS:{rev['name']}}}", f"{d['name'].lower()} / revenue")
        done.append(f"balance sheet: {d['name']}")
    return done

SIC_SECTORS = ((100, 999, "Materials"), (1000, 1499, "Materials"), (1500, 1799, "Industrials"),
               (2000, 2199, "Consumer Staples"), (2200, 2399, "Consumer Discretionary"),
               (2400, 2799, "Materials"), (2800, 2829, "Materials"), (2830, 2836, "Health Care"),
               (2837, 2899, "Materials"), (2900, 2999, "Energy"), (3000, 3569, "Industrials"),
               (3570, 3579, "Information Technology"), (3580, 3659, "Industrials"),
               (3660, 3679, "Information Technology"), (3680, 3699, "Industrials"),
               (3700, 3719, "Consumer Discretionary"), (3720, 3799, "Industrials"),
               (3800, 3849, "Health Care"), (3850, 3999, "Industrials"), (4000, 4799, "Industrials"),
               (4800, 4899, "Communication Services"), (4900, 4999, "Utilities"), (5000, 5199, "Industrials"),
               (5200, 5399, "Consumer Discretionary"), (5400, 5499, "Consumer Staples"),
               (5500, 5999, "Consumer Discretionary"), (6000, 6499, "Financials"), (6500, 6799, "Real Estate"),
               (7000, 7299, "Consumer Discretionary"), (7300, 7379, "Information Technology"),
               (7380, 7399, "Industrials"), (7800, 7999, "Communication Services"), (8000, 8099, "Health Care"),
               (8100, 8999, "Industrials"))
SIC_OVERRIDES = {5961: "Consumer Discretionary", 7370: "Information Technology", 7372: "Information Technology",
                 7374: "Information Technology", 2080: "Consumer Staples", 2086: "Consumer Staples",
                 4512: "Industrials", 3531: "Industrials", 3721: "Industrials", 3730: "Industrials"}


def sector_of(sic):
    """A sector name for the Cover from the SEC's SIC code (a draft; Claude may change it)."""
    try:
        code = int(sic)
    except (TypeError, ValueError):
        return ""
    if code in SIC_OVERRIDES:
        return SIC_OVERRIDES[code]
    return next((name for lo, hi, name in SIC_SECTORS if lo <= code <= hi), "")


def decisions_template(model):
    """decisions.yaml as the draft leaves it: every call the checker needs from Claude, pre-filled with the draft
    value so a call is an edit in place. Minor-line defaults are listed as comments; add one to `params` to change it."""
    sh_of = {"revenue": "Rev", "income_statement": "IS", "balance_sheet": "BS", "schedules": "Sch"}
    params, minor = {}, []
    for sec, sh in sh_of.items():
        for ln in model.get(sec, {}).get("lines", []):
            p = ln.get("param")
            if not isinstance(p, dict) or not isinstance(p.get("base"), list):
                continue
            key = f"{sh}:{ln['name']}"
            if sec == "revenue" or ln.get("role") == "capex":
                params[key] = {k: p[k] for k in ("base", "bull", "bear", "switch", "switch_basis", "reason", "source")
                               if k in p}
            elif "draft default" in str(p.get("reason", "")):
                b = p["base"]
                shown = ", ".join(f"{v:.4g}" if isinstance(v, float) else str(v) for v in b[:2])
                minor.append(f"#   {key}: {p.get('label', '')} [{shown}, ...] {str(p.get('reason', ''))[:70]}")
    for sec, sh in (("income_statement", "IS"), ("balance_sheet", "BS")):
        for ln in model[sec]["lines"]:
            if not (ln.get("header") or "sum" in ln or "formula" in ln or "forecast" in ln or ln.get("role") == "cash"):
                params[f"{sh}:{ln['name']}"] = {"forecast": "TODO: a formula with {param}", "base": [None],
                                                "reason": "", "source": ""}
    k = model["cost_of_equity"]
    # v1.12: every input the checker asks for has a slot here, so none is found one rerun at a time. An empty slot
    # ('' or null) is ignored by the compiler and listed under STILL TO FILL until it holds a value.
    sp = dict(k.get("sp500") or {})
    for f in ("growth_basis", "growth_quote", "growth_asof"):
        sp.setdefault(f, "")
    ko = model["cost_of_equity"]
    sets = {"company.sector": model["company"].get("sector", ""),
            "dcf.terminal_return_on_equity": model["dcf"].get("terminal_return_on_equity"),
            "dcf.terminal_growth": model["dcf"].get("terminal_growth"),
            "dcf.terminal_growth_reason": model["dcf"].get("terminal_growth_reason", ""),
            "cost_of_equity.sp500": sp,
            "cost_of_equity.forward_beta": k.get("forward_beta"),
            "cost_of_equity.comparable_peers": k.get("comparable_peers"),
            "cost_of_equity.lead": ko.get("lead", ""),
            "cost_of_equity.lead_tests": ko.get("lead_tests") or {"stable_mature": None,
                                                                   "business_or_debt_changed": None},
            "cost_of_equity.lead_reason": ko.get("lead_reason", ""),
            "cost_of_equity.erp_today": ko.get("erp_today") or {"value": None, "asof": "", "source": "",
                                                                "quote": ""},
            "company.guidance": model["company"].get("guidance"),
            "dcf.non_operating_assets": model["dcf"].get("non_operating_assets") or [],
            "income_statement.year1_net_income_reason": "",
            # v1.13: each published figure listed; low and high are taken from the list by the compiler
            "cost_of_equity.analyst_range": ko.get("analyst_range") or {
                "estimates": [{"who": "", "value": None, "kind": "ke", "asof": "", "source": ""},
                              {"who": "", "value": None, "kind": "ke", "asof": "", "source": ""}]},
            "cover.rating_rationale": model["cover"].get("rating_rationale", ""),
            "brand": model.get("brand")}
    if (model.get("equity") or {}).get("last_dividend_per_share"):
        # v2.5.1: a payer's Cover dividend is the newest declaration, from the company's own release
        sets["cover.dividend_declaration"] = {"per_payment": None, "payments_per_year": None, "declared": "",
                                              "source": ""}
    head = ("# decisions.yaml: your calls, applied to model.draft.yaml by scripts/compile_model.py (see its header for\n"
            "# the format). Every value below is the draft's; replace it and its reason (start with the number, then\n"
            "# why; cite source ids). Add new sources under `sources:`, structure changes under `lines:`.\n"
            "#\n"
            "# Work in passes and compile after each one (a compile takes a second and lists what is still open):\n"
            "#   PASS 1  revenue: the Rev: entries under params, driver lines under lines   -> compile_model.py RUN\n"
            "#   PASS 2  margins, capital expenditure, other params; dcf reasons under set  -> compile_model.py RUN --check\n"
            "#   PASS 3  cost of equity, terminal value, cover (the set: block)            -> compile_model.py RUN --check\n"
            "#   PASS 4  scenario switches (bull = the case that RAISES value)              -> compile_model.py RUN --full\n"
            "# Do not write the whole file before the first compile.\n"
            "#\n"
            "# Format rules that cost reruns when missed:\n"
            "#   - Put every reason, title and quote in double quotes (a bare `36% in 2026: ...` is not valid YAML).\n"
            "#   - Volume x price on a draft line: under params give only `forecast: \"{Units line} * {Price line}\"`\n"
            "#     (no base); the line keeps its reported history. Never retype history the draft already has.\n"
            "#   - A figure the draft read from the filings that is WRONG is corrected under `corrections:` only:\n"
            "#     `- {line: \"BS:<line>\", year: 2025, value: 123, reason: \"...\", source: S1}` (v1.21). Retyping\n"
            "#     it under lines:, params: or set: stops the compile.\n"
            "#   - Write each key once (one `set:` block, one `reason:` per entry) and spell fields as they are\n"
            "#     below: a key written twice or a field that does not exist stops the compile and names the fix.\n"
            "#   - For a cost, capex or tax line the bull value is the LOWER one. `switch: null` removes a draft switch.\n"
            "#   - Empty slots ('' or null) under set: are ignored until filled; the compile lists them as STILL TO FILL.\n"
            "#   - lead and lead_tests are answered from the filings (see lead_tests_basis). Keep them; to answer\n"
            "#     differently add cost_of_equity.lead_tests_reason. lead_reason is yours to write.\n"
            "#   - analyst_range: list published cost of equity figures (alphaspread, valueinvesting.io, GuruFocus,\n"
            "#     a named fund or broker), each with who, value, kind (ke or wacc), asof, source. No inferred ranges.\n"
            "#   - erp_today: Damodaran's implied premium for the first of THIS month (asof within 45 days). His\n"
            "#     home page lists five figures for the date: take the FIRST, '(Trailing 12 month, with adjusted\n"
            "#     payout)', and copy that line into `quote`. No other site, no other of the five.\n"
            "#   - company.guidance: read the latest earnings release and 10-Q outlook once, before PASS 1. For each\n"
            "#     of revenue, margin_or_eps, tax_rate, capex, buybacks set found: true with text, quote, source, or\n"
            "#     found: false. Year 1 follows guidance where there is any; tax_rate also takes `rate: 0.xx` and\n"
            "#     `basis: gaap` or `non_gaap`. The model's tax line is GAAP: use the GAAP effective rate the company\n"
            "#     guides. If it guides only an adjusted (non-GAAP) rate, write basis: non_gaap; year 1 then follows\n"
            "#     the 10-Q's year-to-date rate.\n"
            "#   - To give a draft line its proper name: lines: [{rename: \"old\", to: \"new\"}]. History and every\n"
            "#     reference follow, and no reason is needed. Removing or replacing a reported revenue line needs\n"
            "#     revenue.segment_change_reason first.\n"
            "#   - An interest line whose year 1 moves more than 50%: under params give that line\n"
            "#     year1_reason: \"<year-1 figure> in <year>: why\".\n"
            "#   - Later buybacks: start from the share of net income paid out over the last three years.\n"
            "#   - Peers: the largest U.S.-listed companies in the same line of business, U.S. filers first, four\n"
            "#     to six, the same list every run; say how you chose in peers_basis. Company EPS growth: the 5-year\n"
            "#     consensus from Yahoo Finance (Analysis, next 5 years), then Zacks, then Finviz; name it.\n"
            "#   - dcf.non_operating_assets: entries the draft lists are shown, not added. For each set\n"
            "#     earnings_in_forecast (true when its income, dividends or gains are a forecast line that is not\n"
            "#     zero), include (as the three tests say, or with override_reason) and reason.\n"
            "#   - Buybacks: cash already paid this year stays in year 1 (the draft's year 1 is from the 10-Q); what\n"
            "#     is left of an authorisation is spread over the term the company gives, else at the 3-year pace.\n"
            "#   - income_statement.year1_net_income_reason: one line with the figure, written before the first full\n"
            "#     run: what year-1 net income will be against last year and why (the checker asks when it moves 25%).\n"
            "#   - A new source takes the next free id (the compile names it). A line under lines: is\n"
            "#     {section, line: {name, ...}, after|before|replace}. Model fields go under set: by dotted path.\n"
            "#   - Same sources on every run. analyst_range: look up valueinvesting.io, alphaspread and GuruFocus,\n"
            "#     in that order, and list every cost of equity they publish (kind: ke); add another source only\n"
            "#     when fewer than two of the three publish one. sp500 growth: Yardeni's S&P 500 LTEG first, then\n"
            "#     FactSet, then LSEG; name the publisher in growth_quote.\n"
            "#   - Terminal value: dcf.terminal_growth and terminal_return_on_equity.value start from figures\n"
            "#     computed from the filings (see their reasons). Keep them unless this company gives a specific,\n"
            "#     named reason; then change the value and say why. Growth moves in steps of 0.5 point.\n"
            "#   - Year-1 net income: if the compile prints LIKELY for it, give the net income line a reason now.\n")
    class Flow(yaml.SafeDumper):
        pass

    def lists(d, v):        # number lists on one line: [0.05, 0.06, ...]
        flow = all(isinstance(x, (int, float)) or x is None for x in v)
        return d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=flow)
    Flow.add_representer(list, lists)
    body = yaml.dump({"sources": [], "params": params, "lines": [], "remove": [], "set": sets}, Dumper=Flow,
                     sort_keys=False, width=120, allow_unicode=True)
    for f, v in model.get("equity", {}).items():
        if isinstance(v, dict) and "draft default" in str(v.get("reason", "")) and isinstance(v.get("base"), list):
            minor.append(f"#   set equity.{f}: {v['base'][0]:,.4g} a year. {str(v.get('reason', ''))[:70]}")
        elif isinstance(v, dict) and f == "repurchased_to_date":       # v2.5.2: a completed buyback, as reported
            minor.append(f"#   set equity.{f}: {v.get('value', 0):,.0f} paid for {v.get('shares', 0):,.1f}M shares "
                         f"to {v.get('period_end', '?')} (10-Q); year 1 retires them as reported")
    tail = ("\n# Minor lines on a draft default (keep them, or add an entry under params to change one):\n"
            + "\n".join(minor) + "\n") if minor else ""
    return head + body + tail


def smoke(model, need_fc):
    """Placeholders so the draft builds: hold every line flat and fill every input. Never a model."""
    for sec in ("income_statement", "balance_sheet"):
        for d in model[sec]["lines"]:
            if not d.get("header") and "sum" not in d and "formula" not in d and "forecast" not in d \
                    and d.get("role") != "cash":
                d["forecast"] = "{prev}"
    r = model["revenue"]["lines"][0]
    r["forecast"] = "{prev}"
    for sec in ("income_statement", "balance_sheet"):
        for d in model[sec]["lines"]:
            if "param" in d:
                d["param"].update(base=[0] * len(d["param"]["base"]), reason="smoke", source="smoke")
    eq = model["equity"]
    for k, v in eq.items():
        if isinstance(v, dict):
            if v.get("base") != "ke":
                v.update(base=[0] * len(model["company"]["forecast_years"]))
            v.update(reason="smoke", source="smoke")
    eq["last_dividend_per_share"] = eq["last_dividend_per_share"] or 1.0
    eq["last_buyback_price"] = eq["last_buyback_price"] or 1.0
    eq["last_share_count"] = eq["last_share_count"] or 1.0
    k = model["cost_of_equity"]
    k["sp500"].update(forward_pe=20.0, eps_growth=0.1, source="smoke")
    k["forward_beta"]["reason"] = "smoke"
    for p in k["comparable_peers"]:
        p["levered_beta"] = p["levered_beta"] if p["levered_beta"] is not None else 1.0
        p["debt_to_equity"] = p["debt_to_equity"] if p["debt_to_equity"] is not None else 0.3
        p["tax_rate"] = p["tax_rate"] if p["tax_rate"] is not None else 0.21
    if not k["comparable_peers"]:
        k["comparable_peers"] = [{"ticker": "SMOKE", "levered_beta": 1.0, "debt_to_equity": 0.3, "tax_rate": 0.21,
                                  "source": "smoke"}]
    cs = k["company_capital_structure"]
    cs["debt_to_equity"] = cs["debt_to_equity"] if cs["debt_to_equity"] is not None else 0.3
    cs["tax_rate"] = cs["tax_rate"] if cs["tax_rate"] is not None else 0.21
    k["historical_beta"]["value"] = k["historical_beta"]["value"] or 1.0
    model["dcf"]["terminal_growth_reason"] = "smoke"
    model["cover"]["dividend_yield"] = model["cover"]["dividend_yield"] or 0.0


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("draft_model", lambda: main(),
                          os.path.dirname(os.path.abspath(sys.argv[2])) if len(sys.argv) > 2 else None))
