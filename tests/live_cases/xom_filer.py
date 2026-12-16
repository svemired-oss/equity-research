"""XOM: the ticker list names ExxonMobil Holdings Corp (CIK 2115436, no 10-K); the annual reports are filed by EXXON
MOBIL CORP (CIK 34088), which is not in the ticker list. EDGAR's name search answers "Exxon" with the real page saved
here and "ExxonMobil" with nothing. Run: SKILL_SCRIPTS=<scripts dir> python3 xom_filer.py"""
import os, sys
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import pull_data as P
HERE = os.path.dirname(os.path.abspath(__file__))
ATOM = open(os.path.join(os.environ.get("PAGES") or os.path.join(HERE, "pages"), "edgar_exxon_atom.xml")).read()
P.cik_for = lambda t: ("2115436", "ExxonMobil Holdings Corp")
P.fetch_json = lambda url: {"0": {"cik_str": 2115436, "ticker": "XOM", "title": "ExxonMobil Holdings Corp"}}
P.filing_list = lambda cik: (({"name": "EXXON MOBIL CORP"}, [{"form": "10-K", "filingDate": "2026-02-18", "reportDate": "2025-12-31"}])
                             if str(cik) == "34088" else ({"name": "ExxonMobil Holdings Corp"}, [{"form": "4", "filingDate": "2026-11-30"}]))
P.fetch_text = lambda url: ATOM if "company=Exxon&" in url else '<?xml version="1.0"?><feed></feed>'
try:
    u = P.company_unit("XOM")
except SystemExit as err:
    raise SystemExit(f"FAILED: {err}")
assert str(u["cik"]) == "34088", u["cik"]
print("XOM resolves to EXXON MOBIL CORP (CIK 34088) in one pull: OK")
