"""XOM (v1.17), SYNTHETIC note in the layout Exxon uses (each business by region; no line per business). The real
page could not be fetched when this was written. Expect the four businesses, not U.S. / Non-U.S."""
import os, sys
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import skeleton
head = "| Line | 12 Months Ended Dec. 31, 2025 | 12 Months Ended Dec. 31, 2024 | 12 Months Ended Dec. 31, 2023 |\n|---|---|---|---|\n"
segs = {"Upstream": ((9000, 9500, 9800), (16000, 17000, 16500)), "Energy Products": ((98000, 99000, 97000), (158000, 160000, 162000)),
        "Chemical Products": ((8000, 8100, 8200), (14000, 14500, 14200)), "Specialty Products": ((5800, 5900, 6000), (12000, 12100, 12200))}
md = "\n### Disclosures about Segments and Related Information (Details)\nhttps://www.sec.gov/x/R99.htm  \n_Segments (Details) - USD ($) $ in Millions_\n\n" + head
tot = [0, 0, 0]
for s, (us, non) in segs.items():
    for g, v in (("United States", us), ("Non-U.S.", non)):
        md += f"| **Operating Segments | {s} | {g}** |  |  |  |\n| Sales and other operating revenue | {v[0]:,} | {v[1]:,} | {v[2]:,} |\n| Segment income (loss) before income taxes | {v[0]//10:,} | {v[1]//10:,} | {v[2]//10:,} |\n"
        tot = [a + b for a, b in zip(tot, v)]
fy = {"2025-12-31": 2025, "2024-12-31": 2024, "2023-12-31": 2023}
total = {2025: tot[0] + 9000, 2024: tot[1] + 9000, 2023: tot[2] + 9000}
out = skeleton.segment_table(md, total, fy)
print(None if out is None else (list(out[0]), list(out[1])))
