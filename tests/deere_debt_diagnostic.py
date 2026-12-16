#!/usr/bin/env python3
"""Diagnostic on the published Deere example workbook: how much of its value comes from each of the three debt
faults the review found, one at a time and together. Needs LibreOffice.

    python3 tests/deere_debt_diagnostic.py "FOLDER/DE model.xlsx"

The published model (v1.17, valued Dec 9 2026) treated only "Short-term borrowings" as debt:
  A  borrowing forecast   "Short-term securitization borrowings" and "Long-term borrowings" were forecast as a share
                          of revenue, like a payable: they fall 5.0 billion in year 1 and then grow with sales;
  B  interest base        interest expense was a rate on short-term borrowings alone (21%);
  C  leverage             the debt-to-equity ratio behind the comparable beta was 0.1844, built on a tagged
                          long-term debt figure from May 2022.
Each is changed here in a copy of the workbook, by editing the cells and recalculating; nothing else moves:
  A  the two lines are held at their last reported balances (the draft's default for a debt line);
  B  the same interest in year 1 as the published model took from the 10-Q, as a rate on all three lines; later
     years at the three-year average rate on all three lines;
  C  the ratio is the consolidated balance sheet's 63,936 of borrowings over the market value.
This is a diagnostic, not a rebuild: the published run's inputs were not saved. What it shows:
  A  is the fault with a value effect. The published model holds the lending flat (financing receivables, the
     securitized receivables, equipment on operating leases) while the two borrowing lines that fund it grow with
     sales, so the new borrowing had no asset behind it and went straight to owners' cash flow.
  B  changes the interest line a reader sees and nothing in the value: this run built pretax income from segment
     operating profit, and Deere's Financial Services profit is already after its own interest (2,923 of the 3,170
     of consolidated interest in fiscal 2025, segment note, saved page 315189_000110465925122321_R166.htm). The
     interest line is a memo line there. Charging interest on every borrowing line a second time, on top of segment
     profit, would count the finance arm's interest twice: v1.21 warns, it does not force it.
  C  shows the consolidated basis. The published peers were on an industrial basis (CNH and PACCAR without their
     finance arms' debt), and the company's own 0.1844 was neither basis. Which basis a company with a finance arm
     uses for the comparable beta, and its peers with it, is the run's stated call in v1.21 (`debt_basis_reason`),
     so C is a size, not the answer. Deere's split of borrowings between equipment operations and financial
     services is in the 10-K's supplemental consolidating data (MD&A), which is not tagged.
The published dates and weights are left as they are here; tests/published_timing.py measures those.
"""
import os
import shutil
import sys
import tempfile

import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import verify_model as V  # noqa: E402

HIST, FCST = "BCDEF", "GHIJKL"


def row(ws, label, col=1):
    for r in range(1, ws.max_row + 1):
        if str(ws.cell(r, col).value or "").strip() == label:
            return r
    raise SystemExit(f"{ws.title}: no row `{label}`")


def edit(path, a=False, b=False, c=False):
    wb = openpyxl.load_workbook(path)
    bs, inc, ke = wb["Balance Sheet"], wb["Income Statement"], wb["Ke"]
    r_st, r_sec, r_lt = (row(bs, x) for x in ("Short-term borrowings", "Short-term securitization borrowings",
                                              "Long-term borrowings"))
    r_int, r_rate = row(inc, "Interest expense"), row(inc, "Interest expense: Rate on average debt")
    hist = {r: [float(bs[f"{col}{r}"].value) for col in HIST] for r in (r_st, r_sec, r_lt)}
    tot = [sum(hist[r][i] for r in hist) for i in range(5)]
    said = {"lines": {bs.cell(r, 1).value: hist[r][-1] for r in hist}, "total": tot[-1]}
    if a:
        for r in (r_sec, r_lt):
            for prev, col in zip("FGHIJK", FCST):
                bs[f"{col}{r}"] = f"={prev}{r}"
    if b:
        interest = [float(inc[f"{col}{r_int}"].value) for col in HIST]
        rates = [interest[i] / ((tot[i - 1] + tot[i]) / 2) for i in range(1, 5)]
        later = sum(rates[-3:]) / 3
        st1 = hist[r_st][-1] + float(bs[f"G{row(bs, 'Short-term borrowings: Change')}"].value)
        year1 = float(inc[f"G{r_rate}"].value) * (hist[r_st][-1] + st1) / 2          # the published year-1 interest
        all3 = lambda col: " + ".join(f"'Balance Sheet'!{col}{r}" for r in (r_st, r_sec, r_lt))   # noqa: E731
        for prev, col in zip("FGHIJK", FCST):
            inc[f"{col}{r_int}"] = f"=(({all3(prev)} + {all3(col)}) / 2) * {col}{r_rate}"
            inc[f"{col}{r_rate}"] = later
        # year 1: the same interest as the published model, as a rate on the average of all three lines
        inc[f"G{r_rate}"] = f"={year1}/(({all3('F')} + {all3('G')}) / 2)"
        said.update(rate_history=rates, rate_later=later, year1_interest=year1,
                    old_rate=float(openpyxl.load_workbook(path, data_only=True)["Income Statement"][f"H{r_rate}"].value))
    if c:
        dcf = openpyxl.load_workbook(path, data_only=True)["DCF"]
        mcap = float(dcf["B4"].value) * float(dcf["B6"].value)
        r_co = next(r for r in range(1, ke.max_row + 1) if "(company)" in str(ke.cell(r, 10).value or ""))
        said.update(old_ratio=float(ke.cell(r_co, 12).value), new_ratio=tot[-1] / mcap, market_value=mcap)
        ke.cell(r_co, 12).value = tot[-1] / mcap
    wb.save(path)
    return said


LENDING = ("Financing receivables - net", "Financing receivables securitized - net",
           "Equipment on operating leases - net")


def read(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    d, inc, bs, ke = wb["DCF"], wb["Income Statement"], wb["Balance Sheet"], wb["Ke"]
    r_int = row(inc, "Interest expense")
    r_ni = row(inc, "Net Income")
    rows = [row(bs, x) for x in ("Short-term borrowings", "Short-term securitization borrowings", "Long-term borrowings")]
    lend = [row(bs, x) for x in LENDING]
    r_cmp = row(ke, "Using Comparable Beta", 3)
    return {"ke": d["B3"].value, "value": d["B8"].value, "target": d["B9"].value,
            "fcfe": [d.cell(16, c).value for c in range(3, 9)],
            "interest": [inc[f"{col}{r_int}"].value for col in FCST],
            "net_income": [inc[f"{col}{r_ni}"].value for col in FCST],
            "debt": [sum(bs[f"{col}{r}"].value for r in rows) for col in "F" + FCST],
            "lending": [sum(bs[f"{col}{r}"].value or 0 for r in lend) for col in "F" + FCST],
            "comparable": (ke.cell(r_cmp, 4).value, ke.cell(r_cmp, 5).value)}


def main(argv):
    if not argv or not os.path.exists(argv[0]):
        print(__doc__)
        return 2
    if not V.can_recalc():
        print("LibreOffice is not installed here: nothing was recalculated.")
        return 4
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, kw in (("published", {}), ("A borrowing forecast", {"a": True}), ("B interest base", {"b": True}),
                         ("C leverage (consolidated basis)", {"c": True}), ("A + B", {"a": True, "b": True}),
                         ("A + B + C", {"a": True, "b": True, "c": True})):
            p = os.path.join(tmp, name.split()[0] + str(len(out)) + ".xlsx")
            shutil.copyfile(argv[0], p)
            said = edit(p, **kw)
            V.recalc(p)
            out.append((name, read(p), said))
    base = out[0][1]
    said = out[-1][2]
    print("Deere, published example workbook: the three borrowing lines at the 2025 year end")
    for k, v in said["lines"].items():
        print(f"  {k:<40} {v:>9,.0f}")
    print(f"  {'total borrowings':<40} {said['total']:>9,.0f}")
    print(f"\nDebt used in each calculation, published -> with the fix")
    print(f"  interest: rate on {said['lines']['Short-term borrowings']:,.0f} of short-term borrowings "
          f"({said['old_rate']:.2%}) -> rate on all {said['total']:,.0f} ({said['rate_later']:.2%}, the average of "
          + ", ".join(f"{x:.2%}" for x in said["rate_history"][-3:]) + ")")
    print(f"  forecast: one line on a debt schedule, two as a share of revenue -> all three on a debt schedule")
    print(f"  leverage: debt-to-equity {said['old_ratio']:.4f} -> {said['new_ratio']:.4f} "
          f"({said['total']:,.0f} / market value {said['market_value']:,.0f}), consolidated basis")
    print(f"\n{'':<34}{'value':>9}{'change':>9}{'target':>9}{'Ke':>8}   total borrowings 2025 -> 2031E      "
          f"interest 2027E   FCFE 2027E")
    for name, r, _ in out:
        print(f"  {name:<32}{r['value']:>9.2f}{r['value'] / base['value'] - 1:>+9.1%}{r['target']:>9.2f}"
              f"{r['ke']:>8.2%}   {r['debt'][0]:>9,.0f} -> {r['debt'][-1]:>9,.0f}   {r['interest'][1]:>12,.0f}"
              f"   {r['fcfe'][1]:>10,.0f}")
    pub, a_, b_, c_ = (out[i][1] for i in (0, 1, 2, 3))
    print(f"\nA  The lending these borrowings fund is held flat in the published model ({', '.join(LENDING)}: "
          f"{pub['lending'][0]:,.0f} in 2025 and {pub['lending'][-1]:,.0f} in 2031E) while borrowings went from "
          f"{pub['debt'][0]:,.0f} to {pub['debt'][-1]:,.0f}. With the two lines held like the lending, borrowings end "
          f"at {a_['debt'][-1]:,.0f} and the value is {a_['value']:.2f} ({a_['value'] / pub['value'] - 1:+.1%}).")
    same = all(abs(x - y) < 0.5 for x, y in zip(pub["net_income"], b_["net_income"]))
    print(f"B  The interest line moves ({pub['interest'][1]:,.0f} to {b_['interest'][1]:,.0f} in 2027E)"
          + (" and net income does not: this run built pretax income from segment operating profit, which is "
             "already after the finance arm's interest, so the line is a memo line here and the value is unchanged."
             if same else f" and net income with it; the value is {b_['value']:.2f}."))
    print(f"C  The comparable estimate goes from {pub['comparable'][0]:.2%} (weight {pub['comparable'][1]:.0%}) to "
          f"{c_['comparable'][0]:.2%} (weight {c_['comparable'][1]:.0%}): more than 2 points from the median of "
          f"the estimates, it counts at half weight (rule 0.2), which is why the cost of equity moves from "
          f"{pub['ke']:.2%} to {c_['ke']:.2%} and not up." if c_["comparable"][1] < pub["comparable"][1] - 1e-9 else
          f"C  The comparable estimate goes from {pub['comparable'][0]:.2%} to {c_['comparable'][0]:.2%}; the cost of "
          f"equity from {pub['ke']:.2%} to {c_['ke']:.2%}.")
    print("The published dates and weights are unchanged in every row (tests/published_timing.py measures those).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
