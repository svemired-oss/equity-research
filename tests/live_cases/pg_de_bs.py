"""P&G and Deere balance sheets from their real 10-K pages (v1.20). The web connector drops the XBRL concept of each
row, so they are re-attached by label (P&G's FY2023 page prints standard labels, later ones the company's own).
Run: SKILL_SCRIPTS=<scripts dir> python3 pg_de_bs.py check      (or `pg` / `de` to print the drafted statement)"""
import os, sys, re, glob
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import pull_data, draft_model as D
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.environ.get("PAGES") or os.path.join(HERE, "pages")
U = "us-gaap:"
PG = [("cash", U + "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"), ("accounts receivable", U + "AccountsReceivableNetCurrent"),
      ("materials and supplies", U + "InventoryRawMaterialsAndSuppliesNetOfReserves"), ("inventory, raw", U + "InventoryRawMaterialsAndSuppliesNetOfReserves"),
      ("work in process", U + "InventoryWorkInProcessNetOfReserves"), ("inventory, work", U + "InventoryWorkInProcessNetOfReserves"),
      ("finished goods", U + "InventoryFinishedGoodsNetOfReserves"), ("inventory, finished", U + "InventoryFinishedGoodsNetOfReserves"),
      ("total inventories", U + "InventoryNet"), ("inventory, net", U + "InventoryNet"), ("prepaid", U + "PrepaidExpenseAndOtherAssetsCurrent"),
      ("total current assets", U + "AssetsCurrent"), ("assets, current", U + "AssetsCurrent"), ("property", U + "PropertyPlantAndEquipmentNet"),
      ("goodwill", U + "Goodwill"), ("trademarks", U + "IntangibleAssetsNetExcludingGoodwill"), ("intangible", U + "IntangibleAssetsNetExcludingGoodwill"),
      ("other noncurrent assets", U + "OtherAssetsNoncurrent"), ("other assets, noncurrent", U + "OtherAssetsNoncurrent"), ("total assets", U + "Assets"),
      ("assets", U + "Assets"), ("accounts payable", U + "AccountsPayableCurrent"), ("accrued", U + "AccruedLiabilitiesCurrent"),
      ("debt due", U + "DebtCurrent"), ("debt, current", U + "DebtCurrent"), ("total current liabilities", U + "LiabilitiesCurrent"),
      ("liabilities, current", U + "LiabilitiesCurrent"), ("long-term debt", U + "LongTermDebtNoncurrent"), ("deferred income tax", U + "DeferredIncomeTaxLiabilitiesNet"),
      ("other noncurrent liabilities", U + "OtherLiabilitiesNoncurrent"), ("other liabilities, noncurrent", U + "OtherLiabilitiesNoncurrent"),
      ("total liabilities and", U + "LiabilitiesAndStockholdersEquity"), ("liabilities and equity", U + "LiabilitiesAndStockholdersEquity"),
      ("total liabilities", U + "Liabilities"), ("liabilities", U + "Liabilities"),
      ("common stock, shares, issued", U + "CommonStockSharesIssued"), ("common stock, par", U + "CommonStockParOrStatedValuePerShare"),
      ("common stock, shares authorized", U + "CommonStockSharesAuthorized"), ("common stock", U + "CommonStockValue"),
      ("additional paid", U + "AdditionalPaidInCapital"), ("reserve for esop", "pg:ReserveForEsopDebtRetirement"),
      ("accumulated other", U + "AccumulatedOtherComprehensiveIncomeLossNetOfTax"), ("treasury stock, shares", U + "TreasuryStockShares"),
      ("treasury stock, value", U + "TreasuryStockValue"), ("treasury stock", U + "TreasuryStockCommonValue"), ("retained earnings", U + "RetainedEarningsAccumulatedDeficit"),
      ("noncontrolling", U + "MinorityInterest"), ("stockholders' equity attributable to noncontrolling", U + "MinorityInterest"),
      ("total shareholders", U + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
      ("stockholders' equity, including", U + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
      ("preferred stock, par", U + "PreferredStockParOrStatedValuePerShare"), ("preferred stock, shares authorized", U + "PreferredStockSharesAuthorized"),
      ("preferred stock", U + "PreferredStockValue")]
HEAD = {"current assets": U + "AssetsCurrentAbstract", "inventories": U + "InventoryNetAbstract", "current liabilities": U + "LiabilitiesCurrentAbstract",
        "shareholders' equity": U + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterestAbstract"}


def page(path, cmap=()):
    p = pull_data.parse_r_page(open(path).read())
    seen = {}
    for r in p["rows"]:
        raw = r["label"]
        lab = raw.lower().replace("’", "'")
        if r.get("axis"):
            r["concept"] = "us-gaap:" + re.sub(r"\W", "", raw) + "Member"
        elif r["header"]:
            r["concept"] = HEAD.get(lab) or "x:" + re.sub(r"\W", "", raw)[:40] + "Abstract"
        else:
            c = next((c for k, c in cmap if lab.startswith(k)), "x:" + re.sub(r"\W", "", re.sub(r"\(.*", "", raw))[:50])
            if r["member"] is None:
                seen[c] = seen.get(c, 0) + 1
                c += "" if seen[c] == 1 else str(seen[c])
            r["concept"] = c
    return p


def build(files, cmap=(), show=True):
    """files: [(file name pattern, period end)] newest first."""
    st, fy = {}, {}
    for g, pe in files:
        y = int(pe[:4])
        st[f"10-K FY{y}"] = {"period_end": pe, "statements": {"BS": page(glob.glob(f"{PAGES}/{g}")[0], cmap)}}
        fy[pe] = y
        for c in st[f"10-K FY{y}"]["statements"]["BS"]["columns"]:
            fy.setdefault(str(D.parse_date(c["date"])), y - 1)
    years = sorted(set(fy.values()))
    BS = D.merge("BS", st, fy, years, {k: "S1" for k in st})
    D.fold_members(BS, years)
    D.reorder_contra(BS, years)
    D.find_totals(BS, years, force=True)
    D.names(BS, set())
    if show:
        for ln in BS:
            tag = "H" if ln["header"] else ("SUM" if ln.get("children") else ("MIN" if ln.get("minus") else ""))
            print(f"{tag:4}{'F' if ln.get('forced') else ' '} {str(ln.get('member'))[:10]:10} {ln.get('name', ln['label'])[:44]:44} "
                  f"{[ln['values'].get(y) for y in years]}",
                  ("<- " + ", ".join(c["label"][:10] for c in ln.get("children", []))) if ln.get("children") else "")
    return BS, years


PG_FILES = [("80424_000008042426000103_R6.htm", "2026-06-30"), ("80424_000008042425000076_R6.htm", "2025-06-30"),
            ("80424_000008042424000083_R6.htm", "2024-06-30"), ("80424_000008042423000073_R5.htm", "2023-06-30")]
DE_FILES = [("315189_000110465925122321_R4.htm", "2025-11-02"), ("315189_000155837024016169_R4.htm", "2024-10-27"),
            ("315189_000155837023019812_R4.htm", "2023-10-29")]


def foots(BS, years, start, tol=2.5):
    t = next(ln for ln in BS if ln.get("name", ln["label"]).lower().startswith(start))
    kids = t.get("children") or []
    assert kids, f"{t['label']} is not a sum"
    for y in years:
        got = sum(c["values"].get(y, 0) for c in kids)
        assert abs(got - t["values"][y]) <= tol, f"{t['label']} {y}: lines give {got}, filing {t['values'][y]} ({[c['label'] for c in kids]})"
    return kids


def checks():
    BS, years = build(PG_FILES, PG, show=False)
    kids = [c["label"].lower() for c in foots(BS, years, "total current assets")]
    assert any(k.startswith("cash") for k in kids) and any("receivable" in k for k in kids), kids
    eq = foots(BS, years, "total shareholders")
    assert not any(re.search(r"Shares|PerShare", c["concept"]) for c in eq), [c["concept"] for c in eq]
    assert not any(re.search(r"Shares|PerShare", ln["concept"] or "") for ln in BS), "share counts left on the balance sheet"
    for k in ("preferred", "reserve for esop", "treasury"):
        ln = [c for c in eq if k in c["label"].lower()]
        assert ln and all(any(y in c["values"] for c in ln) for y in years), f"{k}: a year is missing"
    foots(BS, years, "total liabilities and")
    foots(BS, years, "total assets")
    BS, years = build(DE_FILES, show=False)
    kids = [c.get("name", c["label"]) for c in foots(BS, years, "total assets")]
    assert sum("Financing receivables" in k for k in kids) == 2, kids
    foots(BS, years, "total liabilities and")
    print("P&G and Deere real pages: every subtotal foots in every year, preferred / ESOP / treasury complete, "
          "financing receivables on the face: OK")


if __name__ == "__main__":
    a = sys.argv[1:] or ["check"]
    checks() if a == ["check"] else build(PG_FILES if a[0] == "pg" else DE_FILES, PG if a[0] == "pg" else ())
