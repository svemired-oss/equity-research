"""UPS balance sheet from the three real 10-K pages (concepts re-attached by label; Firecrawl drops them)."""
import sys, glob, json, re
sys.path.insert(0, __import__('os').environ.get('SKILL_SCRIPTS', __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..', '..', 'plugin', 'skills', 'equity-research', 'scripts')))
import pull_data, draft_model as D
C = {"cash and cash equivalents":"CashAndCashEquivalentsAtCarryingValue","marketable securities":"MarketableSecuritiesCurrent",
"accounts receivable":"AccountsReceivableGrossCurrent","less: allowance for credit losses":"AllowanceForDoubtfulAccountsReceivableCurrent",
"accounts receivable, net":"AccountsReceivableNetCurrent","assets held for sale":"AssetsHeldForSaleNotPartOfDisposalGroupCurrent",
"other current assets":"OtherAssetsCurrent","total current assets":"AssetsCurrent","property, plant and equipment, net":"PropertyPlantAndEquipmentNet",
"operating lease right-of-use assets":"OperatingLeaseRightOfUseAsset","goodwill":"Goodwill","intangible assets, net":"IntangibleAssetsNetExcludingGoodwill",
"investments and restricted cash":"RestrictedCashAndInvestmentsNoncurrent","deferred income tax assets":"DeferredIncomeTaxAssetsNet",
"other non-current assets":"OtherAssetsNoncurrent","total assets":"Assets","current maturities of long-term debt":"DebtCurrent",
"current maturities of operating leases":"OperatingLeaseLiabilityCurrent","accounts payable":"AccountsPayableCurrent",
"accrued wages and withholdings":"EmployeeRelatedLiabilitiesCurrent","self-insurance reserves":"SelfInsuranceReserveCurrent",
"accrued group welfare":"AccruedGroupWelfare","liabilities to be disposed of":"LiabilitiesOfDisposalGroup","other current liabilities":"OtherLiabilitiesCurrent",
"total current liabilities":"LiabilitiesCurrent","long-term debt and finance leases":"LongTermDebtAndCapitalLeaseObligations",
"non-current operating leases":"OperatingLeaseLiabilityNoncurrent","pension and postretirement":"PensionLiabNoncurrent",
"deferred income tax liabilities":"DeferredIncomeTaxLiabilitiesNet","other non-current liabilities":"OtherLiabilitiesNoncurrent",
"additional paid-in capital":"AdditionalPaidInCapitalCommonStock","retained earnings":"RetainedEarningsAccumulatedDeficit",
"accumulated other comprehensive loss":"AccumulatedOtherComprehensiveIncomeLossNetOfTax","deferred compensation obligations":"CompensationAndBenefitsTrust",
"less: treasury stock":"TreasuryStockCommonValue","total equity for controlling interests":"StockholdersEquity","noncontrolling interests":"MinorityInterest",
"total shareowners":"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest","total liabilities and shareowners":"LiabilitiesAndStockholdersEquity",
"treasury stock (in shares)":"TreasuryStockCommonShares","common stock":"CommonStockValue"}
def concept(label):
    l = label.lower().replace("’", "'")
    best = max((k for k in C if l.startswith(k)), key=len, default=None)
    return "us-gaap:" + C[best] if best else None
def page(path):
    p = pull_data.parse_r_page(open(path).read()); member = None
    for r in p["rows"]:
        if r["header"] and r["label"].startswith("Common Class"):
            r.update(axis=True, concept="us-gaap:Common" + r["label"][-7:].replace(" ", "") + "Member"); member = r["label"]; r["member"] = None
        else:
            r["member"] = member
            r["concept"] = None if r["header"] else concept(r["label"])
            if r["header"]: r["concept"] = "us-gaap:XAbstract"
    return p
st = {}
for acc, fy in (("000162828026008432", 2025), ("000109072724000008", 2023), ("000109072722000007", 2021)):
    st[f"10-K FY{fy}"] = {"period_end": f"{fy}-12-31", "statements": {"BS": page(glob.glob(__import__("os").path.dirname(__import__("os").path.abspath(__file__)) + f"/pages/*{acc}_R3.htm")[0])}}
years = [2021, 2022, 2023, 2024, 2025]
fy = {f"{y}-12-31": y for y in range(2020, 2026)}
BS = D.merge("BS", st, fy, years, {k: "S1" for k in st})
D.fold_members(BS, years)
moved = D.reorder_contra(BS, years)
D.find_totals(BS, years, force=True)
D.names(BS, set())
for ln in BS:
    tag = "H" if ln["header"] else ("SUM" if ln.get("children") else ("MIN" if ln.get("minus") else ("FORCED" if ln.get("forced") else "")))
    print(f"{tag:6} {ln.get('name', ln['label'])[:55]:55} {[ln['values'].get(y) for y in years]}", ("<- " + ", ".join(c["label"][:14] for c in ln.get("children", []))) if ln.get("children") else "")
print("reordered/dropped:", moved)
