"""Deere's balance sheet from the three 10-K pages a live pull reads: fiscal 2025, 2023 and 2021 (v1.23).
The 2021 page has "Financing receivables - net" and "Financing receivables securitized - net" on the face, each with a
standard tag. From 2023 both are one company tag (de:NotesReceivableAndNetInvestmentInLeaseNet) split by member
(Unrestricted, Securitized) and shown after the statement. v1.22 dropped the member rows as a breakdown of the 2021
face line, so both lines were empty from 2022 (live run, December 13 2026: eight figures typed back in by hand).
pg_de_bs.py missed it: it reads 2025, 2024 and 2023 (no 2021 page) and names concepts by label. Here each row has
its true concept, taken from the definition blocks on the page itself.
Run: SKILL_SCRIPTS=<scripts dir> python3 de_bs3.py check      (or no argument to print the drafted statement)"""
import os, re, sys
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import pull_data, draft_model as D
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.environ.get("PAGES") or os.path.join(HERE, "pages")
U = "us-gaap:"
# label prefix -> the concepts Deere has used for it; the one defined on the page is the row's concept
CANDIDATES = [
    ("cash and cash equivalents", [U + "CashAndCashEquivalentsAtCarryingValue"]),
    ("marketable securities", [U + "MarketableSecurities"]),
    ("receivables from unconsolidated", [U + "DueFromRelatedParties"]),
    ("trade accounts and notes receivable", [U + "AccountsReceivableNet"]),
    ("financing receivables securitized", [U + "LoansPledgedAsCollateral"]),
    ("financing receivables", [U + "LoansAndLeasesReceivableNetReportedAmount", "de:NotesReceivableAndNetInvestmentInLeaseNet"]),
    ("other receivables", [U + "OtherReceivables"]),
    ("equipment on operating leases", [U + "PropertySubjectToOrAvailableForOperatingLeaseNet"]),
    ("inventories", [U + "InventoryNet"]),
    ("property and equipment", ["de:PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetExcludingLessorAssetUnderOperatingLeaseAfterAccumulatedDepreciationAndAmortization"]),
    ("investments in unconsolidated", [U + "InvestmentsInAffiliatesSubsidiariesAssociatesAndJointVentures"]),
    ("goodwill", [U + "Goodwill"]),
    ("other intangible assets", [U + "FiniteLivedIntangibleAssetsNet"]),
    ("retirement benefits and other liabilities", ["de:PensionAndOtherPostretirementDefinedBenefitPlansAndOtherLiabilitiesCurrentAndNoncurrent"]),
    ("retirement benefits", [U + "DefinedBenefitPlanAssetsForPlanBenefitsNoncurrent"]),
    ("deferred income taxes", [U + "DeferredIncomeTaxAssetsNet", U + "DeferredIncomeTaxLiabilitiesNet"]),      # by order
    ("other assets", [U + "OtherAssets"]),
    ("assets held for sale", [U + "AssetsOfDisposalGroupIncludingDiscontinuedOperation"]),
    ("total assets", [U + "Assets"]),
    ("short-term borrowings", [U + "DebtCurrent"]),
    ("short-term securitization borrowings", [U + "SecuredDebt"]),
    ("payables to unconsolidated", [U + "DueToRelatedPartiesCurrentAndNoncurrent"]),
    ("accounts payable and accrued", [U + "AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent"]),
    ("long-term borrowings", [U + "LongTermDebtNoncurrent", "de:LongTermDebtAndFinanceLeasesNoncurrent"]),
    ("liabilities held for sale", [U + "LiabilitiesOfDisposalGroupIncludingDiscontinuedOperation"]),
    ("total liabilities and", [U + "LiabilitiesAndStockholdersEquity"]),
    ("total liabilities", [U + "Liabilities"]),
    ("commitments and contingencies", [U + "CommitmentsAndContingencies"]),
    ("redeemable noncontrolling", [U + "RedeemableNoncontrollingInterestEquityCarryingAmount"]),
    ("common stock in treasury", [U + "TreasuryStockValue", U + "TreasuryStockCommonValue"]),
    ("common stock", [U + "CommonStockValue"]),
    ("retained earnings", [U + "RetainedEarningsAccumulatedDeficit"]),
    ("accumulated other comprehensive", [U + "AccumulatedOtherComprehensiveIncomeLossNetOfTax"]),
    ("total deere", [U + "StockholdersEquity"]),
    ("noncontrolling interests", [U + "MinorityInterest"]),
    ("total stockholders", [U + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]),
    ("location of liability", [U + "FinancingReceivablePledgingPurposeExtensibleEnumeration"]),
]
HEAD = {"assets": U + "AssetsAbstract", "liabilities": U + "LiabilitiesAbstract",
        "stockholders' equity": U + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterestAbstract"}
FILES = [("315189_000110465925122321_R4.htm", "2025-11-02"), ("315189_000155837023019812_R4.htm", "2023-10-29"),
         ("315189_000155837021016864_R4.htm", "2021-10-31")]


def page(path):
    html = open(path, encoding="utf-8").read()
    defined = {f"{ns}:{c}" for ns, c in re.findall(r'id="defref_([A-Za-z0-9-]+)_([A-Za-z0-9]+)"', html)}
    p = pull_data.parse_r_page(html)
    used = {}
    for r in p["rows"]:
        raw = r["label"]
        lab = raw.lower().replace("’", "'").replace("&amp;", "&")
        if r.get("axis"):
            r["concept"] = U + re.sub(r"\W", "", raw) + "Member"
        elif r["header"]:
            r["concept"] = HEAD.get(lab) or "x:" + re.sub(r"\W", "", raw)[:40] + "Abstract"
        else:
            cands = next((c for k, c in CANDIDATES if lab.startswith(k)), None)
            assert cands, f"no concept for {raw!r}"
            here = [c for c in cands if c in defined]
            assert here, f"{raw!r}: none of {cands} is defined on {os.path.basename(path)}"
            if len(here) > 1 and r["member"] is None:        # the same label twice on the face: in page order
                n = used.get(lab, 0)
                used[lab] = n + 1
                here = [here[min(n, len(here) - 1)]]
            r["concept"] = here[0]
    return p


def build(show=True):
    st, fy = {}, {}
    for g, pe in FILES:
        y = int(pe[:4])
        st[f"10-K FY{y}"] = {"period_end": pe, "statements": {"BS": page(os.path.join(PAGES, g))}}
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
                  f"{[ln['values'].get(y) for y in years]}  {str(ln.get('concept'))[:38]}")
    return BS, years


WANT = {"financing receivables - net": [33799.0, 36634.0, 43673.0, 44309.0, 44575.0],
        "financing receivables securitized - net": [4659.0, 5936.0, 7335.0, 8723.0, 6831.0]}


def checks():
    BS, years = build(show=False)
    hist = [y for y in years if y >= 2021]
    for name, want in WANT.items():
        ln = [x for x in BS if not x["header"] and x.get("name", x["label"]).lower() == name]
        assert len(ln) == 1, f"{name}: {len(ln)} lines"
        got = [ln[0]["values"].get(y) for y in hist]
        assert got == want, f"{name}: drafted {got}; the filings give {want}"
    for start in ("total assets", "total liabilities and"):
        t = next(x for x in BS if x.get("name", x["label"]).lower().startswith(start))
        kids = t.get("children") or []
        assert kids and not t.get("forced"), f"{t['label']} is not the sum of its lines"
        for y in years:
            got = sum(c["values"].get(y, 0) for c in kids)
            assert abs(got - t["values"][y]) <= 2.5, f"{t['label']} {y}: lines give {got}, filing {t['values'][y]}"
    assert not any(x.get("member") for x in BS if not x["header"]), "member rows left after the statement"
    print("Deere 2025, 2023 and 2021 pages: both financing receivables lines complete for 2021 to 2025, total assets "
          "and total liabilities and equity foot in every year: OK")


if __name__ == "__main__":
    checks() if sys.argv[1:] == ["check"] else build()
