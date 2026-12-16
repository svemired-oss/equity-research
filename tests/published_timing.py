#!/usr/bin/env python3
"""Diagnostic on the four published example workbooks (HD, JNJ, DE, DAL): what the value and the 12-month target
become when only the forecast dates and the cash-flow weights are corrected. Every other figure is the published
workbook's own (FCFE of each year, cost of equity, terminal value, non-operating assets, share counts).

    python3 tests/published_timing.py FOLDER        FOLDER holds "HD model.xlsx", "JNJ model.xlsx", ...

This is not a rebuild of those models: no frozen inputs of the published runs exist, so the workbooks cannot be
rebuilt with a new version. It answers one question, the review's section 1: how much of each published value came
from the dates. Two corrected figures are shown:
  review's test   the published period ends moved to the right fiscal year (one year later for Home Depot and
                  Johnson & Johnson), and each year's cash flow counted for the part still to come;
  v1.21 rule      the period ends v1.21 projects from the company's reported year ends (its own Sundays), and the
                  same weights. This is what a v1.21 build would date the columns.
"""
import datetime as dt
import json
import os
import sys

import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
if "--skill" in sys.argv:
    _i = sys.argv.index("--skill")
    SKILL = os.path.abspath(sys.argv[_i + 1])
    del sys.argv[_i:_i + 2]
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import rules  # noqa: E402

REVIEW = {"HD": (181.88, 187.34), "JNJ": (242.53, 249.52), "DE": (286.36, 291.91), "DAL": (92.86, 99.84)}


def d_(v):
    return v.date() if isinstance(v, dt.datetime) else v


def read(path):
    ws = next(w for w in openpyxl.load_workbook(path, data_only=True).worksheets
              if w.title.strip().upper().startswith("DCF"))
    out = {"ke": ws["B3"].value, "blocks": []}
    for top, date, shares in ((13, ws["G3"].value, ws["I3"].value), (37, ws["G4"].value, ws["I4"].value)):
        cols = [c for c in range(3, 14) if ws.cell(top + 1, c).value is not None]
        pv = [ws.cell(top + 5, c).value for c in cols]
        tv, pvtv, tot, vps = (ws.cell(top + k, 2).value for k in (7, 8, 9, 10))
        out["blocks"].append({"date": d_(date), "shares": shares, "ends": [d_(ws.cell(top + 1, c).value) for c in cols],
                              "fcfe": [ws.cell(top + 3, c).value for c in cols],
                              "counted": [ws.cell(top + 4, c).value for c in cols],
                              "tv": tv, "noa": tot - sum(pv) - pvtv, "value": vps})
    return out


def value(b, ke, ends):
    w = [rules.dcf_weight(e, b["date"]) for e in ends]
    pv = sum(f * share / (1 + ke) ** t for f, (t, share) in zip(b["fcfe"], w))
    return (pv + b["tv"] / (1 + ke) ** w[-1][0] + b["noa"]) / b["shares"], w


def main(argv):
    folder = argv[0] if argv else os.path.join(os.path.dirname(os.path.dirname(HERE)), "examples")
    with open(os.path.join(HERE, "live_cases", "pages", "fiscal_calendars.json"), encoding="utf-8") as fh:
        cals = json.load(fh)
    rows = []
    for t in ("HD", "JNJ", "DE", "DAL"):
        path = os.path.join(folder, f"{t} model.xlsx")
        if not os.path.exists(path):
            print(f"{t}: {path} not found")
            continue
        cal, wb = cals[t], read(path)
        reported = sorted(cal["labels"])
        last = dt.date.fromisoformat(reported[-1])
        n = len(wb["blocks"][0]["ends"])
        own = [dt.date.fromisoformat(x) for x in rules.project_period_ends(reported, n)[0]]
        pub = wb["blocks"][0]["ends"]
        shift = 1 if pub[0] <= last + dt.timedelta(days=30) else 0       # dated in the year already reported
        moved = [e.replace(year=e.year + shift) for e in pub]
        print(f"\n{cal['name']} ({t}), valued {wb['blocks'][0]['date']}, cost of equity {wb['ke']:.2%}; last "
              f"reported year ended {last} ({cal['convention']})")
        print(f"  published period ends : {', '.join(map(str, pub))}")
        print(f"  v1.21 period ends     : {', '.join(map(str, own))}")
        line = [t]
        for name, b in zip(("value today", "12-month target"), wb["blocks"]):
            v_rev, w_rev = value(b, wb["ke"], moved)
            v_own, w_own = value(b, wb["ke"], own)
            was = [c / f if f else 0 for c, f in zip(b["counted"], b["fcfe"])]
            print(f"  {name} at {b['date']}: published {b['value']:.2f}; review's test {v_rev:.2f} "
                  f"({v_rev / b['value'] - 1:+.1%}); v1.21 rule {v_own:.2f} ({v_own / b['value'] - 1:+.1%})")
            print(f"      share of each year's FCFE counted, published: {', '.join(f'{x:.3f}' for x in was)}")
            print(f"      share counted with the dates right          : {', '.join(f'{s:.3f}' for _, s in w_own)}")
            line += [b["value"], v_rev, v_own]
        rows.append(line)
        rv, rt = REVIEW[t]
        print(f"  the review reports {rv:.2f} and {rt:.2f}; this script's review's-test figures are "
              f"{line[2]:.2f} and {line[5]:.2f}")
    print("\nSummary (published -> review's test -> v1.21 rule)")
    for t, v0, v1, v2, t0, t1, t2 in rows:
        print(f"  {t:<4} value {v0:7.2f} -> {v1:7.2f} -> {v2:7.2f}   target {t0:7.2f} -> {t1:7.2f} -> {t2:7.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
