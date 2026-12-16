"""Parity proof for the decisions path (v1.2): take a finished model, strip every assumption value, reason and source
(the draft side), write them all as a decisions file, compile, and require the compiled model to equal the original
exactly. Then build and check both and compare value, target and Ke.

    python tests/parity_test.py [model.yaml]          (default: the GD example)
    python tests/parity_test.py --skill PATH          the same on another copy of the skill
"""
import copy
import json
import os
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
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import compile_model as C  # noqa: E402


def decompose(model):
    draft, params = copy.deepcopy(model), {}
    nf = len(model["company"]["forecast_years"])
    for sh, sec in C.SECTIONS.items():
        for ln in draft.get(sec, {}).get("lines", []):
            p = ln.get("param")
            if isinstance(p, dict) and isinstance(p.get("base"), list):
                d = {k: p.pop(k) for k in ("base", "bull", "bear", "reason", "source", "switch", "switch_basis")
                     if k in p}
                p["base"] = [None] * nf
                params[f"{sh}:{ln['name']}"] = d
    sets = {}
    for k in ("equity", "cost_of_equity", "dcf", "cover", "brand"):
        if k in draft:
            sets[k] = draft.pop(k)
            draft[k] = {}
    return draft, {"params": params, "set": sets}


def run(model, tmp, name):
    p = os.path.join(tmp, name + ".yaml")
    with open(p, "w", encoding="utf-8") as fh:
        yaml.safe_dump(model, fh, sort_keys=False, allow_unicode=True)
    out = os.path.join(tmp, name + ".xlsx")
    res = subprocess.run([sys.executable, os.path.join(SKILL, "scripts", "verify_model.py"), p, out, "--budget", "0"],
                         capture_output=True, text=True)
    with open(os.path.join(tmp, name + ".checks.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    return res.returncode, rep["status"], {k: rep["facts"].get(k) for k in
                                           ("Value per share", "12-month target", "Cost of equity")}, \
        sorted((i["level"], i["check"]) for i in rep["items"])


def main(argv):
    path = argv[1] if len(argv) > 1 else os.path.join(SKILL, "references", "examples", "GD.model.yaml")
    with open(path, encoding="utf-8") as fh:
        orig = yaml.safe_load(fh)
    orig["company"]["valuation_date"] = "2026-12-05"
    draft, dec = decompose(orig)
    with tempfile.TemporaryDirectory() as tmp:
        rd = os.path.join(tmp, "GD")
        os.makedirs(rd)
        for name, obj in (("model.draft.yaml", draft), ("decisions.yaml", dec)):
            with open(os.path.join(rd, name), "w", encoding="utf-8") as fh:
                yaml.safe_dump(obj, fh, sort_keys=False, allow_unicode=True)
        if C.main([rd]) != 0:
            print("FAIL: compile")
            return 1
        with open(os.path.join(rd, "model.yaml"), encoding="utf-8") as fh:
            comp = yaml.safe_load(fh)
        comp.pop("compiled_from", None)
        same = json.dumps(comp, sort_keys=True, default=str) == json.dumps(orig, sort_keys=True, default=str)
        print(f"compiled model equals the original: {same}; {len(dec['params'])} params as decisions")
        if os.path.isdir(os.path.join(os.path.dirname(path), "brand")):
            shutil.copytree(os.path.join(os.path.dirname(path), "brand"), os.path.join(tmp, "brand"))
        a = run(orig, tmp, "orig")
        b = run(comp, tmp, "compiled")
        print("original:", a[:3])
        print("compiled:", b[:3])
        ok = same and a[:3] == b[:3] and a[3] == b[3]
        print("PARITY OK" if ok else "PARITY FAILED")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
