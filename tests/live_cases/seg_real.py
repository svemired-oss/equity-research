"""Deere and Exxon segment notes from their real 10-K pages (v1.20; pages fetched Dec 11 2026).
Deere crosses its segments with the kind of revenue; Exxon gives each business by region, each with the kind of
revenue and its intersegment eliminations. Expect Deere's four segments and Exxon's four businesses.
Run: SKILL_SCRIPTS=<scripts dir> python3 seg_real.py"""
import os, sys, glob
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import pull_data, skeleton
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.environ.get("PAGES") or os.path.join(HERE, "pages")


def md_of(name, short):
    p = pull_data.parse_r_page(open(glob.glob(f"{PAGES}/{name}")[0]).read())
    p["short_name"], p["url"] = short, ""
    return "\n" + pull_data.page_markdown(p)


de = skeleton.segment_table(md_of("315189_000110465925122321_R166.htm", "SEGMENT DATA - Segment Net Sales and Revenues and Operating Profit (Details)"),
                            {2025: 45684.0, 2024: 51716.0, 2023: 61251.0}, {"2025-11-02": 2025, "2024-10-27": 2024, "2023-10-29": 2023})
rev, prof = de[:2]
want = ["Production & Precision Agriculture (PPA)", "Small Agriculture & Turf (SAT)", "Construction & Forestry (CF)", "Financial Services (FS)"]
assert rev and [k for k in rev if k != skeleton.PLUG] == want, list(rev or [])
assert rev[want[0]][2025] > 17000 and all(k in prof for k in want), (rev[want[0]], list(prof))
xo = skeleton.segment_table(md_of("34088_000003408826000045_R56.htm", "Disclosures about Segments and Related Information (Schedule of Segments and Related Information) (Details)"),
                            {2025: 332238.0, 2024: 349585.0, 2023: 344582.0}, {"2025-12-31": 2025, "2024-12-31": 2024, "2023-12-31": 2023})
rev, prof = xo[:2]
want = ["Upstream", "Energy Products", "Chemical Products", "Specialty Products"]
assert rev and [k for k in rev if k != skeleton.PLUG] == want, list(rev or [])
assert abs(rev["Upstream"][2025] - 44745) < 1 and abs(rev.get(skeleton.PLUG, {}).get(2025, 0) - 1034) < 1, rev
assert all(k in prof for k in want), list(prof)
print("Deere: four segments with profit; Exxon: four businesses on external revenue, corporate 1,034 left over: OK")
