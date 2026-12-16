#!/usr/bin/env python3
"""Before and after, on identical frozen inputs: the bundled GD example (valuation date 2026-12-05) and the four
demo packs that carry test decisions (KO, COST, ADBE, and CAT for a company with a finance arm), each built and
recalculated by two versions of the skill. Needs LibreOffice.

    python3 tests/before_after.py OLD_SKILL_FOLDER [--skill NEW_SKILL_FOLDER] [--report FILE.json]

For each company: forecast year ends, FCFE by year, the share of each year the DCF counts, cost of equity, terminal
value, shares, value per share, 12-month target and rating, old against new, and the cause of each difference. A
difference in value is split by rebuilding the old workbook's cash flows on the new dates at the old cost of
equity (timing), the rest being the cost of equity (the debt behind the leverage ratio).

The decisions in the demo packs are test decisions (tests/fill_test_decisions.py), the same for both versions: the
values show what the code changes, not what an analyst would conclude.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_tests as T  # noqa: E402


def gd(skill, tmp):
    import yaml
    d = os.path.join(tmp, "GD")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(skill, "references", "examples", "GD.model.yaml"), encoding="utf-8") as fh:
        m = yaml.safe_load(fh)
    m["company"]["valuation_date"] = "2026-12-05"          # pinned: the approved value was set on this date
    model, out = os.path.join(d, "model.yaml"), os.path.join(d, "GD model.xlsx")
    with open(model, "w", encoding="utf-8") as fh:
        yaml.safe_dump(m, fh, sort_keys=False, allow_unicode=True)
    subprocess.run([sys.executable, os.path.join(skill, "scripts", "verify_model.py"), model, out, "--budget", "0"],
                   capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    with open(os.path.join(d, "GD model.checks.json"), encoding="utf-8") as fh:
        return out, json.load(fh)


def read(xlsx, rep):
    import openpyxl
    n = T.sheet_numbers(xlsx)
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    ws = next(w for w in wb.worksheets if w.title.strip().upper().startswith("DCF"))
    rows = sorted(r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").strip() == "Fiscal year end")
    cols = [c for c in range(3, 16) if ws.cell(rows[0], c).value not in (None, "")]
    labels = [f"year {i + 1}" for i in range(len(cols))]
    counted = [[float(ws.cell(r + 3, c).value or 0) for c in cols] for r in rows]
    ke_ws, de = wb["Ke"], None
    for r in range(1, ke_ws.max_row + 1):
        if "(company)" in str(ke_ws.cell(r, 10).value or ""):
            de = ke_ws.cell(r, 12).value
    today, tm = n["blocks"]
    t_last = max((today["ends"][-1] - n["date"]).days / 365.0, 0.0)
    tv = n["tfcfe"] / (n["ke"] - n["g"])
    f = rep["facts"]
    return {"date": n["date"], "ends": today["ends"], "labels": labels, "fcfe": today["fcfe"],
            "share_today": [c / x if x else 0.0 for c, x in zip(counted[0], today["fcfe"])],
            "share_12m": [c / x if x else 0.0 for c, x in zip(counted[1], tm["fcfe"])],
            "ke": n["ke"], "g": n["g"], "tfcfe": n["tfcfe"], "tv": tv, "pv_tv": tv / (1 + n["ke"]) ** t_last,
            "pv_fcfe": sum(today["pv"]), "noa": n["noa"], "shares": n["shares"], "shares12": n["shares12"],
            "value": today["value"], "target": tm["value"], "de": de, "rating": f.get("Rating"),
            "status": rep.get("status"), "n": n,
            "arm": next((i["detail"] for i in rep.get("items", []) if i["check"].startswith("Finance arm:")), None)}


def explain(o, w):
    """The value on the old cash flows and old cost of equity, moved to the new dates: the timing effect."""
    said = []
    n_old = o["n"]
    if o["ends"] != w["ends"] or any(abs(a - b) > 1e-9 for a, b in zip(o["share_today"], w["share_today"])):
        blk = dict(n_old["blocks"][0], ends=w["ends"])
        mid = T.rebuild(n_old, o["ke"], blk, o["date"], o["shares"])
        said.append(("forecast dates and the part of each year counted", o["value"], mid))
    else:
        mid = o["value"]
    if abs(o["ke"] - w["ke"]) > 1e-7:
        said.append((f"cost of equity {o['ke']:.4%} -> {w['ke']:.4%} (debt-to-equity "
                     f"{o['de']:.4f} -> {w['de']:.4f})" if o["de"] is not None and w["de"] is not None else
                     f"cost of equity {o['ke']:.4%} -> {w['ke']:.4%}", mid, w["value"]))
    elif abs(mid - w["value"]) > 0.004:
        moved = any(abs(a - b) > 0.05 for a, b in zip(o["fcfe"], w["fcfe"]))
        said.append(("FCFE by year (the forecast's starting methods differ; see the FCFE rows)" if moved else "other",
                     mid, w["value"]))
    return said


def main(argv):
    if "--skill" in argv:
        i = argv.index("--skill")
        new = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    else:
        new = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
    report = None
    if "--report" in argv:
        i = argv.index("--report")
        report = argv[i + 1]
        del argv[i:i + 2]
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        print(__doc__)
        return 2
    old = os.path.abspath(argv[0])
    sys.path.insert(0, os.path.join(new, "scripts"))
    import verify_model as V
    if not V.can_recalc():
        print("LibreOffice is not installed here: nothing was recalculated, so there is nothing to compare.")
        return 4
    got = {}
    with tempfile.TemporaryDirectory(prefix="erba_") as tmp:
        for name, skill in (("old", old), ("new", new)):
            S = T.Ctx(skill, os.path.join(tmp, name))
            os.makedirs(S.tmp, exist_ok=True)
            got[name] = {"GD": read(*gd(skill, S.tmp))}
            for t in ("KO", "COST", "ADBE", "CAT"):
                b = S.built(t)
                got[name][t] = read(b["xlsx"], b["rep"])
    vo, vn = T.version_of(old), T.version_of(new)
    print(f"Before and after on identical frozen inputs: version {vo} -> {vn}\n")
    out = {}
    for t in ("GD", "KO", "COST", "ADBE", "CAT"):
        o, w = got["old"][t], got["new"][t]
        kind = {"GD": "bundled example", "CAT": "demo pack with test decisions and a stand-in terminal return of "
                "25%, because the draft gives Caterpillar no anchor"}.get(t, "demo pack with test decisions")
        print(f"{t}  (valued {w['date']}; {kind})")
        print(f"  {'':<28}" + "".join(f"{x:>12}" for x in w["labels"]))
        for key, lab, fmt in (("ends", "year end, before", "{}"), ("ends", "year end, after", "{}"),
                              ("fcfe", "FCFE, before", "{:,.0f}"), ("fcfe", "FCFE, after", "{:,.0f}"),
                              ("share_today", "share counted, before", "{:.3f}"),
                              ("share_today", "share counted, after", "{:.3f}"),
                              ("share_12m", "12-month share, before", "{:.3f}"),
                              ("share_12m", "12-month share, after", "{:.3f}")):
            src = o if lab.endswith("before") else w
            print(f"  {lab:<28}" + "".join(f"{fmt.format(x):>12}" for x in src[key]))
        for lab, key, fmt in (("cost of equity", "ke", "{:.2%}"), ("debt-to-equity (company)", "de", "{:.4f}"),
                              ("terminal-year FCFE", "tfcfe", "{:,.1f}"), ("terminal value", "tv", "{:,.0f}"),
                              ("PV of terminal value", "pv_tv", "{:,.0f}"), ("PV of forecast FCFE", "pv_fcfe", "{:,.0f}"),
                              ("non-operating assets", "noa", "{:,.0f}"), ("shares (millions)", "shares", "{:,.1f}"),
                              ("shares, one year out", "shares12", "{:,.1f}"), ("value per share", "value", "{:,.2f}"),
                              ("12-month target", "target", "{:,.2f}"), ("rating", "rating", "{}"),
                              ("checker", "status", "{}")):
            a, b = (fmt.format(x[key]) if x[key] is not None else "n/a" for x in (o, w))
            print(f"  {lab:<28}{a:>24}  ->  {b:<24}" + ("" if a == b else "  changed"))
        for lab, x in (("finance arm, before", o), ("finance arm, after", w)):
            if x.get("arm"):
                print(f"  {lab:<28}{x['arm']}")
        why = explain(o, w)
        if not why:
            print("  cause: nothing changed (a December 31 year end valued before it, and the same debt)"
                  if abs(o["value"] - w["value"]) < 0.005 else "  cause: see the rows marked changed")
        for what, a, b in why:
            print(f"  cause: {what}: {a:,.2f} -> {b:,.2f} ({b - a:+.2f}, {b / a - 1:+.2%})")
        print()
        out[t] = {"old": {k: v for k, v in o.items() if k != "n"}, "new": {k: v for k, v in w.items() if k != "n"},
                  "causes": [{"what": x, "from": a, "to": b} for x, a, b in why]}
    if report:
        with open(report, "w", encoding="utf-8") as fh:
            json.dump({"old_version": vo, "new_version": vn, "companies": out}, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
