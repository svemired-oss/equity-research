"""McDonald's balance sheet from the five real 10-K pages (v1.19). Concepts re-attached by label (the web connector
drops them); the FY2023 page tags its lease lines with a 'Revision of Prior Period, Adjustment' member, FY2024 on
uses the company's own lease concepts with new labels."""
import os, sys, re, glob
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import pull_data, draft_model as D
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.environ.get("PAGES") or os.path.join(HERE, "pages")
C = [("cash and equivalents", "us-gaap:CashAndCashEquivalentsAtCarryingValue"), ("accounts and notes receivable", "us-gaap:AccountsNotesAndLoansReceivableNetCurrent"),
     ("inventories", "us-gaap:InventoryNet"), ("prepaid expenses", "us-gaap:PrepaidExpenseAndOtherAssetsCurrent"), ("total current assets", "us-gaap:AssetsCurrent"),
     ("investments in and advances", "us-gaap:InvestmentsInAffiliatesSubsidiariesAssociatesAndJointVentures"), ("goodwill", "us-gaap:Goodwill"),
     ("miscellaneous", "us-gaap:OtherAssetsNoncurrent"), ("total other assets", "mcd:TotalOtherAssets"),
     ("lease right-of use asset, net", "mcd:LeaseRightOfUseAssetNet"), ("lease right-of-use asset, net", "us-gaap:OperatingLeaseRightOfUseAsset"),
     ("property and equipment, at cost", "us-gaap:PropertyPlantAndEquipmentGross"), ("accumulated depreciation", "us-gaap:AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment"),
     ("net property and equipment", "us-gaap:PropertyPlantAndEquipmentNet"), ("total assets", "us-gaap:Assets"), ("debt, current", "us-gaap:DebtCurrent"),
     ("accounts payable", "us-gaap:AccountsPayableCurrent"), ("current lease liability", "mcd:CurrentLeaseLiabilityNet"), ("lease liability", "us-gaap:OperatingLeaseLiabilityCurrent"),
     ("income taxes", "us-gaap:AccruedIncomeTaxesCurrent"), ("other taxes", "us-gaap:AccrualForTaxesOtherThanIncomeTaxesCurrent"), ("accrued interest", "us-gaap:InterestPayableCurrent"),
     ("accrued payroll", "mcd:AccruedExpensesAndOtherCurrentLiabilities"), ("total current liabilities", "us-gaap:LiabilitiesCurrent"), ("long-term debt", "us-gaap:LongTermDebtNoncurrent"),
     ("long-term lease liability (noncurrent), net", "mcd:LongTermLeaseLiabilityNoncurrentNet"), ("long-term lease liability", "us-gaap:OperatingLeaseLiabilityNoncurrent"),
     ("long-term income taxes", "us-gaap:AccruedIncomeTaxesNoncurrent"), ("deferred revenues", "us-gaap:DeferredRevenueNoncurrent"), ("other long-term liabilities", "us-gaap:OtherLiabilitiesNoncurrent"),
     ("deferred income taxes", "us-gaap:DeferredIncomeTaxLiabilitiesNet"), ("preferred stock, issued", "us-gaap:PreferredStockSharesIssued"), ("preferred stock", "us-gaap:PreferredStockValue"),
     ("common stock, $", "us-gaap:CommonStockValue"), ("additional paid-in", "us-gaap:AdditionalPaidInCapital"), ("retained earnings", "us-gaap:RetainedEarningsAccumulatedDeficit"),
     ("accumulated other comprehensive", "us-gaap:AccumulatedOtherComprehensiveIncomeLossNetOfTax"), ("common stock in treasury", "us-gaap:TreasuryStockValue"),
     ("total shareholders", "us-gaap:StockholdersEquity"), ("total liabilities and shareholders", "us-gaap:LiabilitiesAndStockholdersEquity")]


def page(path):
    p = pull_data.parse_r_page(open(path).read())
    member = None
    for r in p["rows"]:
        if r["header"] and "[Member]" in r["label"]:
            r.update(axis=True, concept="srt:RestatementAdjustmentMember")
            member = r["label"]
            r["member"] = None
            continue
        r["member"] = member
        lab = r["label"].lower().replace("’", "'")
        r["concept"] = "us-gaap:XAbstract" if r["header"] else next((c for k, c in C if lab.startswith(k)), None)
    return p


def build(verbose=True):
    st = {}
    for acc, fy in (("000006390826000035", 2025), ("000006390825000012", 2024), ("000006390824000072", 2023),
                    ("000006390823000012", 2022)):
        st[f"10-K FY{fy}"] = {"period_end": f"{fy}-12-31", "statements": {"BS": page(glob.glob(f"{PAGES}/*{acc}_R7.htm")[0])}}
    years = [2021, 2022, 2023, 2024, 2025]
    fy = {f"{y}-12-31": y for y in range(2020, 2026)}
    BS = D.merge("BS", st, fy, years, {k: "S1" for k in st})
    D.fold_members(BS, years)
    moved = D.reorder_contra(BS, years)
    D.find_totals(BS, years, force=True)
    D.names(BS, set())
    if verbose:
        for ln in BS:
            tag = "H" if ln["header"] else ("SUM" if ln.get("children") else ("MIN" if ln.get("minus") else ("FORCED" if ln.get("forced") else "")))
            print(f"{tag:6} {ln.get('name', ln['label'])[:52]:52} {[ln['values'].get(y) for y in years]}",
                  ("<- " + ", ".join(c["label"][:12] for c in ln.get("children", []))) if ln.get("children") else "")
    return BS, years




def checks():
    """Run as `python mcd_bs.py check`: the four faults of the v1.17 and v1.18 live runs, on the real pages."""
    import skeleton
    BS, years = build(verbose=False)
    by = {ln.get("name", ln["label"]): ln for ln in BS}
    full = lambda k: next(all(v.get("values", {}).get(y) is not None for y in years) for n, v in by.items() if n.startswith(k))
    assert full("Lease right-of use asset"), "lease asset has a gap"
    assert full("Current lease liability") and full("Long-term lease liability"), "lease liabilities have a gap"
    assert not any(n == "Lease liability" for n in by), "old lease label still a line of its own"
    tle = next(v for n, v in by.items() if n.startswith("Total liabilities and shareholders"))
    kids = [c["label"] for c in tle.get("children", [])]
    assert kids and not any("assets" in k.lower() for k in kids), f"total liabilities and equity built from {kids}"
    assert next(v for n, v in by.items() if n == "Total assets").get("children"), "total assets is not a sum"
    md = "\n" + open(os.path.join(HERE, "mcd_seg.md")).read()
    fy = {"2025-12-31": 2025, "2024-12-31": 2024, "2023-12-31": 2023}
    rev, prof = skeleton.segment_table(md, {2025: 26885.0, 2024: 25920.0, 2023: 25494.0}, fy)[:2]
    assert "International Developmental Licensed Markets & Corporate" in rev and skeleton.PLUG not in rev, list(rev)
    p = pull_data.parse_r_page(open(glob.glob(f"{PAGES}/*000006390826000035_R3.htm")[0]).read())
    for r in p["rows"]:
        r["member"] = None
        r["concept"] = ("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding" if "diluted" in r["label"] and "Weighted" in r["label"]
                        else "x:" + re.sub(r"\W", "", r["label"])[:40])
    IS = D.merge("IS", {"10-K FY2025": {"period_end": "2025-12-31", "statements": {"IS": p}}}, fy, [2023, 2024, 2025], {"10-K FY2025": "S1"})
    sh = next(l for l in IS if l["concept"].endswith("DilutedSharesOutstanding"))["values"][2025]
    assert 700 < sh < 730, f"diluted shares {sh} (millions expected)"
    print("MCD real pages: balance sheet complete and summed, third segment named, shares", sh, "million: OK")


if __name__ == "__main__" and sys.argv[1:] == ["check"]:
    checks()
elif __name__ == "__main__":
    build()
