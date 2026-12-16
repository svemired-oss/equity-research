"""NKE (v1.16): the segment note nests the reportable segments under 'NIKE Brand'. Expect the four regions, Global
Brand Divisions and Converse, not one NIKE Brand line."""
import os, re, sys
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import skeleton
here = os.path.dirname(os.path.abspath(__file__))
md = "\n" + open(os.path.join(here, "nke_seg.md")).read()
yrs = sorted({int(y) for y in re.findall(r"May 31, (\d{4})", md)})
fy = {f"{y}-05-31": y for y in yrs}
tot = None
for t, _, cols, rows in skeleton.tables(md):
    for mem, lab, vals in rows:
        if not mem and re.match(r"revenues?$", lab.strip(), re.I) and tot is None:
            tot = vals
print("total row:", tot)
total = dict(zip(sorted(yrs, reverse=True), tot)) if tot else {}
rev, prof = skeleton.segment_table(md, total, fy)[:2]
print(list(rev)); print("profit for:", list(prof))
