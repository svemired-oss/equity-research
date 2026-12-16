"""McDonald's share counts from its real XBRL facts (v1.23). The SEC's API serves McDonald's weighted average share
counts as 716.4 and 713.4 (the company tags them in millions) beside a cover count of 710,398,642 in single shares.
v1.22 compared the two, called them more than 15% apart, put 716.4 in place of the cover count and drafted a year-end
share count of 0.001 million (live run, December 13 2026).
Run: SKILL_SCRIPTS=<scripts dir> python3 mcd_shares.py"""
import json, os, sys
sys.path.insert(0, os.environ.get("SKILL_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugin", "skills", "equity-research", "scripts")))
import draft_model as D
HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(os.environ.get("PAGES") or os.path.join(HERE, "pages"), "mcd_share_facts.json")) as fh:
    FX = json.load(fh)


def old_reading(facts, last, cover):
    """What a version without year_end_shares drafts: the v1.16 to v1.22 lines, word for word."""
    def fact(c):
        r = facts.get(c, {}).get(str(last))
        return r["val"] if r else None
    shares = fact("us-gaap:CommonStockSharesOutstanding") or fact("dei:EntityCommonStockSharesOutstanding")
    cov = (cover or {}).get("shares")
    if shares and cov and abs(shares - cov) > 0.10 * cov:
        shares = cov
    if shares is None and cover:
        shares = cover["shares"]
    dil_w = fact("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding")
    if dil_w and (not shares or abs(shares - dil_w) > 0.15 * dil_w):
        shares = dil_w
    return shares, dil_w


def checks():
    facts, last, cover = FX["facts"], FX["last_year"], FX["cover_shares"]
    if hasattr(D, "year_end_shares"):
        todo = []
        shares, dil_w, scale = D.year_end_shares(facts, last, cover, todo)
    else:
        (shares, dil_w), scale, todo = old_reading(facts, last, cover), None, []
    drafted = round(shares / 1e6, 3)
    assert abs(drafted - 710.399) < 0.001, f"year-end share count drafted as {drafted} million; the 10-K cover says 710.399"
    assert abs(dil_w / 1e6 - 716.4) < 1e-6, f"diluted weighted average read as {dil_w:,.1f} shares; it is 716.4 million"
    assert scale == 1e6, scale
    assert not any("does not fit" in t for t in todo), todo
    # the same facts, as a company that tags in single shares would give them: nothing changes
    plain = json.loads(json.dumps(facts))
    for c in ("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding", "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"):
        for r in plain[c].values():
            r["val"] *= 1e6
    assert D.year_end_shares(plain, last, cover, [])[:2] == (shares, dil_w)
    # each figure by itself: option exercises stay 1,700,000; a count with no reference under 100,000 is millions
    assert D.single_shares(1700000, like=scale) == 1700000
    assert D.single_shares(7.7, like=scale) == 7.7e6 and D.single_shares(713.4) == 713.4e6
    assert D.single_shares(849000000, ref=714000000) == 849000000          # two share classes: not a scale
    print(f"McDonald's real share facts: year-end count {drafted:,.3f}M from the cover, diluted weighted average "
          f"{dil_w / 1e6:,.1f}M (tagged in millions, scaled by {scale:,.0f}): OK")


if __name__ == "__main__":
    checks()
