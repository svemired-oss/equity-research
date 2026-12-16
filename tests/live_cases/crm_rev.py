import sys, glob, re
sys.path.insert(0, __import__('os').environ.get('SKILL_SCRIPTS', __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..', '..', 'plugin', 'skills', 'equity-research', 'scripts')))
import pull_data, skeleton as S
def page(path, members=()):
    p = pull_data.parse_r_page(open(path).read()); member = None
    for r in p["rows"]:
        if r["header"] and r["label"] in members:
            r["axis"] = True; member = r["label"]; r["member"] = None
        else:
            r["member"] = member
    p["url"] = "x"; p["short_name"] = p["title"].split(" - USD")[0]
    return p
isp = page(glob.glob(__import__("os").path.dirname(__import__("os").path.abspath(__file__)) + "/pages/*000060_R5.htm")[0], ("Subscription and support", "Professional services and other"))
note = pull_data.page_markdown(page(glob.glob(__import__("os").path.dirname(__import__("os").path.abspath(__file__)) + "/pages/*000060_R42.htm")[0]))
fy = {"2026-01-31": 2025, "2025-01-31": 2024, "2024-01-31": 2023}
total = {2025: 41525.0, 2024: 37895.0, 2023: 34857.0}
timing = """### Revenues - Timing (Details)
x  
_Revenues - USD ($) $ in Millions_

| Line | 12 Months Ended Jan. 31, 2026 | 12 Months Ended Jan. 31, 2025 | 12 Months Ended Jan. 31, 2024 |
|---|---|---|---|
| **Transferred over time** |  |  |  |
| Total revenues | 38,000 | 34,895 | 32,000 |
| **Transferred at a point in time** |  |  |  |
| Total revenues | 3,525 | 3,000 | 2,857 |
"""
face = S.face_revenue_md(isp)
print(face)
for label, md in (("notes only", note + timing), ("notes + face", note + timing + face)):
    print(label, S.segment_table(md, total, fy))
