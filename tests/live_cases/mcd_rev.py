"""MCD layout (v1.18): total revenue shown on the income statement as the sum of component lines.

Builds a data folder from the COST demo pack with the revenue line split into three face-of-statement components
(as McDonald's shows company-operated sales, franchised revenues and other revenues above "Total revenues"), runs
draft_model.py on it and checks the draft. SEC is blocked from the build sandbox, so this is the layout, not the
real filing.

    python tests/live_cases/mcd_rev.py <skill scripts dir> <work dir>
"""
import copy, json, os, shutil, subprocess, sys

import yaml

scripts, work = sys.argv[1], sys.argv[2]
src = os.path.join(os.path.dirname(scripts), "data", "demo", "COST")
dst = os.path.join(work, "MCDLIKE")
shutil.rmtree(dst, ignore_errors=True)
shutil.copytree(src, dst)
p = os.path.join(dst, "statements.json")
st = json.load(open(p))
for filing in st.values():
    for key, page in filing["statements"].items():
        rows = page["rows"]
        i = next((k for k, r in enumerate(rows) if r["label"] == "Total revenue" and not r["header"]), None)
        if i is None:
            continue
        tot = rows[i]
        tot["label"], tot["concept"] = "Total revenues", "us-gaap:Revenues"
        parts = []
        for label, concept, share in (("Sales by Company-owned and operated restaurants",
                                       "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", 0.36),
                                      ("Revenues from franchised restaurants", "us-gaap:FranchiseRevenue", 0.62)):
            r = copy.deepcopy(tot)
            r.update(label=label, concept=concept,
                     values=[None if v is None else round(v * share) for v in tot["values"]])
            parts.append(r)
        other = copy.deepcopy(tot)
        other.update(label="Other revenues", concept="us-gaap:OtherIncome",
                     values=[None if v is None else v - sum(x["values"][k] for x in parts)
                             for k, v in enumerate(tot["values"])])
        rows[i:i] = parts + [other]
json.dump(st, open(p, "w"), indent=1)
out = os.path.join(work, "mcdlike.yaml")
r = subprocess.run([sys.executable, os.path.join(scripts, "draft_model.py"), dst, out], capture_output=True, text=True)
print(r.stdout[-600:], r.stderr[-1500:])
if r.returncode:
    sys.exit("DRAFT FAILED")
m = yaml.safe_load(open(out))
isl = m["income_statement"]["lines"]
rev = next(d for d in isl if d.get("role") == "revenue")
tot = next(d for d in m["revenue"]["lines"] if d.get("role") == "total_revenue")
names = [d["name"] for d in isl]
print("IS revenue line:", {k: v for k, v in rev.items() if k not in ("reported",)})
print("IS lines:", names[:8])
print("Rev total:", {k: v for k, v in tot.items() if k != "reported"})
assert rev.get("forecast") == "{Rev:Total revenue}" and "sum" not in rev, "revenue line must come from the Revenue sheet"
assert rev.get("history") and all(v is not None for v in rev["history"][-3:]), "revenue line needs its history"
assert not any(n in names for n in ("Sales by Company-owned and operated restaurants",
                                    "Revenues from franchised restaurants", "Other revenues")), \
    "component lines must not stay on the income statement beside the total"
print("OK")
