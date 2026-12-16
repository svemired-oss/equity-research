"""Rebuild the GD example with the skill's scripts and compare it to approved.yaml; compare any run's checks too.

    python tests/run_regression.py                         rebuild GD example, full checker, compare
    python tests/run_regression.py runs/KO "KO model"      compare an existing run's checks.json to its approved value
    python tests/run_regression.py --skill PATH            the same on another copy of the skill (its equity-research folder)

Exit 0 when every compared value is within tolerance, 1 otherwise.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
if "--skill" in sys.argv:                 # test another copy of the skill: --skill PATH
    _i = sys.argv.index("--skill")
    SKILL = os.path.abspath(sys.argv[_i + 1])
    del sys.argv[_i:_i + 2]


def number(text):
    m = re.search(r"-?[\d,]+\.?\d*", str(text))
    return float(m.group().replace(",", "")) if m else None


def compare(ticker, facts, approved, tol, status=None):
    """True only when an approved baseline exists, the checker passed, and every configured metric is within
    tolerance. No baseline is SKIPPED (returns None), never a pass."""
    row = next((r for r in approved if r["ticker"] == ticker), None)
    if not row or row.get("value_per_share") is None:
        print(f"{ticker}: SKIPPED, no approved baseline (value {facts.get('Value per share')})")
        return None
    ok = True
    if status is not None and not str(status).startswith("PASSED"):
        print(f"{ticker}: checker status {status}")
        ok = False
    for key, fact, rel in (("value_per_share", "Value per share", tol), ("target_12m", "12-month target", tol),
                           ("cost_of_equity", "Cost of equity", None)):
        if row.get(key) is None:
            continue
        got, want = number(facts.get(fact)), float(row[key])
        if rel is None and want < 1:
            want *= 100
        if got is None:
            print(f"{ticker}: {fact} missing from the report")
            ok = False
            continue
        if rel is None:                      # a rate in percent: compare in points
            good = abs(got - want) <= 0.01
            print(f"{ticker}: {fact} {got:.2f}% vs approved {want:.2f}% {'ok' if good else 'OUTSIDE TOLERANCE'}")
        else:
            diff = (got - want) / want
            good = abs(diff) <= rel
            print(f"{ticker}: {fact} {got:.2f} vs approved {want:.2f} ({diff:+.2%}) "
                  f"{'ok' if good else 'OUTSIDE TOLERANCE'}")
        ok = ok and good
    return ok


def main(argv):
    with open(os.path.join(HERE, "approved.yaml"), encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if len(argv) == 3:
        with open(os.path.join(argv[1], argv[2] + ".checks.json"), encoding="utf-8") as fh:
            rep = json.load(fh)
        r = compare(os.path.basename(argv[1].rstrip("/")).upper(), rep["facts"], cfg["models"], cfg["tolerance"],
                    rep.get("status"))
        return 0 if r else 2 if r is None else 1
    with tempfile.TemporaryDirectory() as tmp:
        model = os.path.join(tmp, "model.yaml")
        with open(os.path.join(SKILL, "references", "examples", "GD.model.yaml"), encoding="utf-8") as fh:
            gd = yaml.safe_load(fh)
        gd["company"]["valuation_date"] = "2026-12-05"     # pinned: the approved value was set on this date
        with open(model, "w", encoding="utf-8") as fh:
            yaml.safe_dump(gd, fh, sort_keys=False, allow_unicode=True)
        out = os.path.join(tmp, "GD model.xlsx")
        res = subprocess.run([sys.executable, os.path.join(SKILL, "scripts", "verify_model.py"), model, out,
                              "--budget", "0"], capture_output=True, text=True)
        lines = res.stdout.strip().splitlines()
        print(lines[-1] if lines else "(no output)")
        if res.returncode != 0:
            print(f"GD: checker exit code {res.returncode}\n{res.stderr.strip()[-2000:]}")
            return 1
        with open(os.path.join(tmp, "GD model.checks.json"), encoding="utf-8") as fh:
            rep = json.load(fh)
    return 0 if compare("GD", rep["facts"], cfg["models"], 0.0005, rep.get("status")) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
