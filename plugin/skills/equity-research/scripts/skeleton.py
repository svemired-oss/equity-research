"""Mechanical parts of the draft that have one right answer from the filings (speed, Dec 2026: the AMZN runs spent
~15 of ~21 minutes with Claude typing the model file, most of it rebuilding year 1 from the 10-Q by hand).

- revenue skeleton: segment revenue lines from the 10-K segment note when they sum to total revenue (else one total
  line), growth params, and operating income on the Revenue sheet (segment margins when the note has segment profit
  for every segment, else one total margin); one income-statement cost line balances to it (rule 0.17a);
- year 1 from the latest 10-Q: income lines = year to date + last year's Q4 (the 10-K year less last year's year to
  date); balance-sheet lines move to the quarter-end balance and are held there through year end.

Everything written here is a draft default, marked "(draft default" in its reason, except year-1 figures taken from
the 10-Q, which are facts and say so. Revenue and margin defaults must be replaced by Claude (the checker blocks
them); the rest may stay.
"""
import datetime as _dt
import re

from draft_model import parse_date, year_of, scales  # noqa: E402  (same folder)

NUM = re.compile(r"^\(?-?\$?\s*-?[\d,]+(\.\d+)?\)?$")
REV_ROW = re.compile(r"revenue|net sales|^sales|sales and revenue", re.I)
NOT_REV = re.compile(r"cost|intersegment|inter-segment|eliminat|percent|%|growth|deferred|unearned|per |backlog|"
                     r"remaining performance|number|days", re.I)
PROFIT_ROW = re.compile(r"operating income|operating profit|segment profit|operating earnings|segment operating|"
                        r"earnings \(loss\) before interest and taxes|earnings before interest and taxes|"
                        r"income from operations|operating \(loss\) income|operating income \(loss\)|"
                        # v1.20 (XOM real page): Exxon's segment measure
                        r"^segment (income|earnings|profit)( \(loss\))? before income taxes", re.I)
EBIT_ROW = re.compile(r"before interest and (income )?taxes|^ebit\b|"      # v1.16: Nike's segment profit
                      r"^segment (income|earnings|profit)( \(loss\))? before income taxes", re.I)
NOT_PROFIT = re.compile(r"percent|%|margin|before|adjusted|non-gaap", re.I)
BAD_MEMBER = re.compile(r"eliminat|intersegment|inter-segment|reconcil|consolidat|corporate|\||\[|total|"
                        r"segment reporting|operating segments$|reportable segments$|"
                        # v1.15 (CRM live): when revenue is recognised is an accounting disclosure, not a business
                        r"over time|point in time|point-in-time|transferred (at|over)", re.I)
GEO = re.compile(r"americas?|europe|china|japan|asia|pacific|united states|u\.s\.|^us$|international|north america|"
                 r"latin america|emea|apac|africa|middle east|rest of|domestic|foreign|canada|india|mexico|brazil|"
                 r"germany|united kingdom|u\.k\.|france|korea|other countries|all other countries|non-u\.s\.", re.I)
GENERIC_LEVEL = re.compile(r"^(operating|reportable|business|reporting)\s+segments?$|^segments?$|^total$", re.I)
HEADER_ROW = re.compile(r"^\|\s*\*\*(.+)\*\*\s*\|[\s|]*$")
# header rows that are not a member: XBRL abstracts and line-item captions, and captions inside a member's block
GENERIC = re.compile(r"\[abstract\]|\[line items\]|\[table\]|^segment reporting information$|^segment reporting$|"
                     r"^revenue from external customers?$|^disaggregation of revenue$|^revenues?$|"
                     r"^sales and revenue by geographic region$|^revenues from external customers and long-lived "
                     r"assets$|^segment reporting, .*$|extensible enumeration|^reportable subsegments$", re.I)
SUBHEAD = re.compile(r":$|^less\b|^add\b|^other items", re.I)
AXIS_NOISE = re.compile(r"^(operating segments?|reportable segments?|reportable geographical components?|"
                        r"segments?|business segments?|product and services?|products? or services?|"
                        r"geographic(al)? (areas?|distribution))$", re.I)


SEG_AXIS = re.compile(r"(^|\| )(operating|reportable) segments?( \||$)", re.I)


class Member(str):
    """A member name that remembers whether its header row sat on the operating-segments axis."""
    seg = False


def member_name(header):
    """The member a header row names, or '' when it names none. 'Operating Segments | United States' -> 'United
    States'; 'Food and Sundries [Member]' -> 'Food and Sundries'; 'Segment Reporting [Line Items]' -> ''. Two real
    members ('North America | Construction Industries') stay joined with ' | ' and are not a segment line."""
    if GENERIC.search(header.strip()) or SUBHEAD.search(header.strip()):
        return ""
    parts = [re.sub(r"\s*\[member\]\s*$", "", x.strip(), flags=re.I) for x in header.split(" | ")]
    parts = [x for x in parts if x and not AXIS_NOISE.match(x) and not GENERIC.search(x)]
    return " | ".join(parts)


DRAFT = "(draft default"


def _num(cell):
    c = cell.strip().replace("$", "").replace(" ", "")
    if not c or not NUM.match(c):
        return None
    neg = c.startswith("(") or c.startswith("-")
    v = float(c.strip("()").replace(",", "").lstrip("-"))
    return -v if neg else v


def tables(md_text):
    """(title, scale, columns, rows) for each '### ' section; rows are (member, label, [values])."""
    out = []
    for sec in md_text.split("\n### ")[1:]:
        lines = sec.split("\n")
        title = lines[0].strip()
        scale_line = next((ln for ln in lines[1:4] if ln.startswith("_")), "")
        usd, _ = scales(scale_line)
        head = next((ln for ln in lines if ln.startswith("| Line")), None)
        if not head:
            continue
        cols = [c.strip() for c in head.strip("|").split("|")[1:]]
        rows, run, member, started = [], [], None, False
        # v1.20 (DE live): Deere's segment page repeats one caption ('Net Sales and Revenues') under every member
        # heading; at the top of the page, where no member comes before it, the caption was read as a segment of
        # its own holding the company total. A heading that closes three or more runs of headings, each time after
        # another heading, is a caption.
        ends, prev_hd = {}, None
        for ln in lines:
            hd = HEADER_ROW.match(ln.strip()) if ln.startswith("| ") else None
            if hd:
                prev_hd = (hd.group(1).strip(), prev_hd is not None)
            else:
                if prev_hd and prev_hd[1] and ln.startswith("| ") and not ln.startswith(("| Line", "|---")):
                    ends[prev_hd[0]] = ends.get(prev_hd[0], 0) + 1
                if ln.startswith("| ") and not ln.startswith(("| Line", "|---")):
                    prev_hd = None
        captions = {h for h, n in ends.items() if n >= 3 and " | " not in h}
        for ln in lines:
            if not ln.startswith("| ") or ln.startswith("| Line") or ln.startswith("|---"):
                continue
            # v1.13: a header row may hold " | " itself ("**Operating Segments | United States**"); splitting it on
            # the pipe lost every such member, so COST, CAT, UPS and CRM drafts never saw their reportable segments.
            hd = HEADER_ROW.match(ln.strip())
            if hd:
                run.append(hd.group(1).strip())
                continue
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            label = cells[0]
            if run:
                named = [member_name(h) for h in run if h not in captions]
                named = [h for h in named if h]
                if named:
                    member = Member(named[0])
                    member.seg = any(SEG_AXIS.search(h) for h in run)
                elif len(run) >= 2 and not started:
                    member = None
                elif not all(SUBHEAD.search(h) for h in run):
                    member = None            # a new block with no member of its own: the company total
                run = []
            started = True
            vals = [_num(c) for c in cells[1:1 + len(cols)]]
            if any(v is not None for v in vals):
                rows.append((member, label, [v * usd if v is not None else None for v in vals]))
        out.append((title, usd, cols, rows))
    return out


def col_period(col):
    """(months, date) for a column header like '9 Months Ended Sep. 30, 2026'."""
    m = re.search(r"(\d+)\s+Months Ended\s+([A-Z][a-z]{2}\.? \d{1,2}, \d{4})", col)
    if m:
        return int(m.group(1)), parse_date(m.group(2))
    m = re.search(r"([A-Z][a-z]{2}\.? \d{1,2}, \d{4})", col)
    return (None, parse_date(m.group(1))) if m else (None, None)


PLUG = "Corporate and eliminations"
FACE_TITLE = "Income statement: revenue lines on the face of the statement"


def face_revenue_md(page):
    """v1.15 (CRM live, Dec 8 2026): a company with one reportable segment often splits revenue on the income
    statement itself (Salesforce: Subscription and support, Professional services and other). SEC renders those
    lines as member blocks after the statement, and the notes never repeat them, so the draft could not see the
    split both test runs then rebuilt by hand. The statement page is given to segment_table as one more table;
    it is used only when its lines add up to total revenue, and a segment note still ranks first."""
    if not page or not any(r.get("member") for r in page.get("rows", [])):
        return ""
    cols = page["columns"]
    head = " | ".join((c["group"] + " " if c["group"] else "") + c["date"] for c in cols)
    out = [f"### {FACE_TITLE}", page.get("url", "") + "  ", f"_{page['title']}_", "", f"| Line | {head} |",
           "|---" * (len(cols) + 1) + "|"]
    seen_member = False
    for r in page["rows"]:
        if r.get("axis"):
            seen_member = True
        if not seen_member:
            continue                      # the face lines themselves: totals, costs, per-share figures
        vals = " | ".join("" if v is None else f"{v:,.2f}".rstrip("0").rstrip(".") for v in r["values"])
        out.append(f"| **{r['label']}** | {vals} |" if r["header"] else f"| {r['label']} | {vals} |")
    return "\n".join(out) + "\n"


def _mkey(name):
    return re.sub(r"\b(operations?|segments?|group|division|business(es)?)\b|[^a-z0-9]", "", name.lower())


def match_members(like, rev):
    """Map an older filing's members onto the latest filing's: by the same figure in a year both report (a renamed
    segment, COST's 'United States Operations' -> 'United States'), else by name. None unless every member maps."""
    out, used = {}, set()
    for mbr, vals in like.items():
        hit = None
        for cand, cv in rev.items():
            if cand in used:
                continue
            common = [y for y in vals if y in cv]
            if common and all(abs(vals[y] - cv[y]) <= 0.005 * max(abs(vals[y]), 1) for y in common):
                hit = cand
                break
        if hit is None:
            hit = next((c for c in rev if c not in used and _mkey(c) == _mkey(mbr)), None)
        if hit is None:
            return None
        out[hit] = mbr
        used.add(hit)
    return out if len(used) == len(rev) else None


def segment_table(md_text, total_by_year, fy_by_end, months=12, prefer=None, like=None):
    """Best segment revenue split in one filing's notes: {member: {year: revenue}} and {member: {year: profit}}.
    A split counts only when the members sum to total revenue (within 0.5%) in every year it covers; v1.13: a
    segment note whose reportable segments differ from the total by corporate items and eliminations (CAT, KO)
    counts too, with that difference as its own line. `like` (the latest filing's split) makes an older filing
    return the same members under the latest names, or nothing."""
    best = None
    for title, _, cols, rows in tables(md_text):
        if not re.search(r"segment|disaggregat|revenue", title, re.I):
            continue
        years = []
        for c in cols:
            mo, d = col_period(c)
            years.append(year_of(d, fy_by_end) if mo == months else None)
        # blocks: the rows under one member header. A member that appears twice (CAT's 'Power & Energy': external
        # sales, and the operating segment with intersegment sales) is read from its operating-segment block.
        blocks, nested, by_geo, aside, geo_elim = [], [], {}, {}, {}
        for member, label, vals in rows:
            if member and " | " in str(member):
                # v1.17 (XOM live): 'Upstream | United States', 'Upstream | Non-U.S.', ... kept for the business
                # view below; a leading 'Operating segments' level says nothing and is dropped
                parts_ = [x for x in str(member).split(" | ") if not GENERIC_LEVEL.search(x.strip())]
                if len(parts_) == 2 and sum(bool(GEO.search(x)) for x in parts_) == 1 \
                        and not any(BAD_MEMBER.search(x) for x in parts_):
                    grp = next(x for x in parts_ if not GEO.search(x))
                    by_geo.setdefault(grp, {}).setdefault(next(x for x in parts_ if GEO.search(x)), []).append(
                        (label, vals))
                # v1.20 (XOM real page): 'Upstream | U.S. | Intersegment Eliminations' is the part of that
                # block's revenue sold to Exxon's other businesses
                if len(parts_) == 3 and re.search(r"eliminat|inter-?segment", parts_[2], re.I) \
                        and sum(bool(GEO.search(x)) for x in parts_[:2]) == 1 \
                        and REV_ROW.search(label) and not NOT_REV.search(label):
                    g_ = next(x for x in parts_[:2] if GEO.search(x))
                    geo_elim.setdefault((next(x for x in parts_[:2] if x != g_), g_), vals)
            if member and member.count(" | ") == 1 and not any(BAD_MEMBER.search(x) for x in member.split(" | ")):
                # v1.16 (NKE live): 'NIKE Brand | NORTH AMERICA' is a segment inside a group the note also totals
                if not nested or nested[-1][0] is not member:
                    nested.append((member, []))
                nested[-1][1].append((label, vals))
                continue
            if member and BAD_MEMBER.search(member) and " | " not in str(member) \
                    and not re.search(r"eliminat|inter-?segment|reconcil|consolidat|total|\[|over time|point in time|"
                                      r"transferred", str(member), re.I):
                aside.setdefault(str(member), []).append((label, vals))     # v1.19: see the plug below
            if not member or BAD_MEMBER.search(member):
                continue
            if not blocks or blocks[-1][0] is not member:
                blocks.append((member, []))
            blocks[-1][1].append((label, vals))
        chosen = {}
        for member, blk in blocks:
            if not any(REV_ROW.search(lb) and not NOT_REV.search(lb) for lb, _ in blk):
                continue
            cur = chosen.get(str(member))
            if cur is None or (getattr(member, "seg", False) and not getattr(cur[0], "seg", False)):
                chosen[str(member)] = (member, blk)
        rev, prof = {}, {}
        for name, (member, blk) in chosen.items():
            i0 = next(i for i, (lb, _) in enumerate(blk) if REV_ROW.search(lb) and not NOT_REV.search(lb))
            rev[name] = {y: abs(v) for y, v in zip(years, blk[i0][1]) if y and v is not None}
            pr = next((vs for lb, vs in blk if PROFIT_ROW.search(lb) and (EBIT_ROW.search(lb) or not NOT_PROFIT.search(lb))), None)
            if pr is not None:
                prof[name] = {y: v for y, v in zip(years, pr) if y and v is not None}
                continue
            # v1.13: a block laid out as revenue, less its costs, then an oddly named result (the segment expense
            # tables filed since 2024; CAT labels the result 'Reclassification before tax'): the last row is the
            # segment's profit when revenue less the rows between equals it in every year.
            tail = blk[i0 + 1:]
            if len(tail) < 2:
                continue
            ok, got = True, {}
            for j, y in enumerate(years):
                if not y or blk[i0][1][j] is None:
                    continue
                mid = [vs[j] for _, vs in tail[:-1]]
                last = tail[-1][1][j]
                if last is None or any(v is None for v in mid) \
                        or abs(abs(blk[i0][1][j]) - sum(mid) - last) > 0.005 * abs(blk[i0][1][j]) + 1:
                    ok = False
                    break
                got[y] = last
            if ok and got:
                prof[name] = got
        # other blocks of a chosen member may hold its profit (COST: revenue and operating income in one block,
        # depreciation and assets in the next)
        for member, blk in blocks:
            if str(member) in rev and str(member) not in prof:
                pr = next((vs for lb, vs in blk if PROFIT_ROW.search(lb) and (EBIT_ROW.search(lb) or not NOT_PROFIT.search(lb))), None)
                if pr is not None:
                    prof[str(member)] = {y: v for y, v in zip(years, pr) if y and v is not None}
        rev = {k: v for k, v in rev.items() if v}
        # v1.17 (XOM live, Dec 8 2026): Exxon's segment note gives each business by region (Upstream U.S., Upstream
        # Non-U.S., ...). With no line for a business as a whole the draft fell back to the U.S. / Non-U.S. split,
        # one run kept it and the other rebuilt the four businesses by hand: 56% apart. When the note has no
        # business view of its own, the regions of each business are added up.
        # v1.20 (XOM real page, fetched Dec 11 2026): the real note also crosses each business and region with
        # the kind of revenue ('U.S. | Sales and other operating revenue'), so `rev` held U.S., Non-U.S. and three
        # kinds of income, the test above (regions only) failed and the draft stayed on U.S. / Non-U.S. A business
        # is a group whose regional blocks carry their own cost or profit lines; when the note has two or more and
        # none is a line of its own, they are the split. Each block's revenue includes sales to Exxon's other
        # businesses, shown beside it as 'Intersegment Eliminations': the view (with or without them) that comes
        # closer to total revenue is used.
        full_geo = {g: v for g, v in by_geo.items() if len(v) >= 2 and all(
            len(blk) >= 3 or any(PROFIT_ROW.search(lb) for lb, _ in blk) for blk in v.values())}
        if len(full_geo) >= 2 and not any(g in rev for g in full_geo) \
                and not (len(by_geo) >= 2 and (not rev or all(GEO.search(k) for k in rev))):
            by_geo, rev, prof = full_geo, {}, {}
        if len(by_geo) >= 2 and (not rev or all(GEO.search(k) for k in rev)):
            agg_r, agg_p, agg_x = {}, {}, {}
            for grp, geos in by_geo.items():
                r_sum, p_sum, p_ok = {}, {}, True
                for geo_, blk in geos.items():
                    for y, v in zip(years, geo_elim.get((grp, geo_)) or []):
                        if y and v is not None:
                            agg_x.setdefault(grp, {})[y] = agg_x.get(grp, {}).get(y, 0.0) + abs(v)
                    i0 = next((i for i, (lb, _) in enumerate(blk) if REV_ROW.search(lb) and not NOT_REV.search(lb)),
                              None)
                    if i0 is None:
                        r_sum = None
                        break
                    for y, v in zip(years, blk[i0][1]):
                        if y and v is not None:
                            r_sum[y] = r_sum.get(y, 0.0) + abs(v)
                    pr = next((vs for lb, vs in blk if PROFIT_ROW.search(lb)
                               and (EBIT_ROW.search(lb) or not NOT_PROFIT.search(lb))), None)
                    if pr is None:
                        p_ok = False
                    else:
                        for y, v in zip(years, pr):
                            if y and v is not None:
                                p_sum[y] = p_sum.get(y, 0.0) + v
                if r_sum:
                    agg_r[grp] = r_sum
                    if p_ok and p_sum:
                        agg_p[grp] = p_sum
            if len(agg_r) >= 2 and agg_x:
                ext = {g: {y: v - agg_x.get(g, {}).get(y, 0.0) for y, v in r.items()} for g, r in agg_r.items()}
                ys_ = [y for y in total_by_year if all(y in r for r in agg_r.values())]
                miss = lambda d: sum(abs(abs(total_by_year[y]) - sum(r[y] for r in d.values())) for y in ys_)  # noqa: E731
                if ys_ and all(v > 0 for r in ext.values() for v in r.values()) and miss(ext) < miss(agg_r):
                    agg_r = ext
            if len(agg_r) >= 2:
                rev, prof = agg_r, agg_p
                nested = []          # the regions were just added up; they are not split out again below
        # v1.16 (NKE live, Dec 8 2026): a group the note totals ('NIKE Brand') whose own segments are listed under
        # it ('NIKE Brand | NORTH AMERICA', ...) was kept as one line, and both test runs split it by hand. When
        # the listed segments add up to the group in every year, they take its place.
        # v1.20 (DE live): Deere's note crosses its segments with the kind of revenue ('Production & Precision
        # Agriculture | Net Sales', '... | Other Income'). Both sets of names were read as segments, and the rule
        # below then put each segment's 'Other Income' in place of its revenue (211 for a 17.7 billion segment);
        # both runs rebuilt the Revenue sheet by hand. When every nested heading pairs a member of one set with a
        # member of another, the note is a cross of two views: the view with a profit line per member (the
        # reportable segments) is kept and the other dropped, and nothing is split further.
        pairs = [str(m_).split(" | ") for m_, _ in nested]
        if pairs and all(len(p_) == 2 for p_ in pairs):
            ax_a, ax_b = {p_[0] for p_ in pairs}, {p_[1] for p_ in pairs}
            if not ax_a & ax_b and len(ax_a) >= 2 and len(ax_b) >= 2 and ax_b <= set(rev) \
                    and len(ax_a & set(rev)) >= 2:
                pa, pb = sum(k in prof for k in ax_a), sum(k in prof for k in ax_b)
                drop = ax_b if pa > pb else ax_a if pb > pa else None
                if drop:
                    rev = {k: v for k, v in rev.items() if k not in drop}
                    prof = {k: v for k, v in prof.items() if k not in drop}
                    nested = []
        for parent in list(rev):
            kids = {}
            for member, blk in nested:
                parts = str(member).split(" | ")
                if parent.lower() not in [x.lower() for x in parts]:
                    continue
                child = next(x for x in parts if x.lower() != parent.lower()) if len(set(x.lower() for x in parts)) > 1 \
                    else None
                i0 = next((i for i, (lb, _) in enumerate(blk) if REV_ROW.search(lb) and not NOT_REV.search(lb)), None)
                if child is None or i0 is None or child in kids:
                    continue
                r_ = {y: abs(v) for y, v in zip(years, blk[i0][1]) if y and v is not None}
                pr = next((vs for lb, vs in blk if PROFIT_ROW.search(lb) and (EBIT_ROW.search(lb)
                                                                           or not NOT_PROFIT.search(lb))), None)
                kids[child] = (r_, {y: v for y, v in zip(years, pr) if y and v is not None} if pr else None)
            ys_p = list(rev[parent])
            if len(kids) >= 2 and ys_p and all(all(y in r_ for y in ys_p) for r_, _ in kids.values()) and all(
                    abs(sum(r_[y] for r_, _ in kids.values()) - rev[parent][y]) <= 0.005 * abs(rev[parent][y]) + 1
                    for y in ys_p):
                prof.pop(parent, None)
                order = {}
                for k_, v_ in rev.items():           # the segments take the group's place in the order
                    if k_ != parent:
                        order[k_] = v_
                        continue
                    for child, (r_, p_) in kids.items():
                        order[child] = {y: r_[y] for y in ys_p}
                        if p_:
                            prof[child] = p_
                rev = order
        if rev and all(k == k.upper() for k in rev):       # 'NORTH AMERICA' -> 'North America'
            tidy = lambda k: " ".join(w if w in ("&", "AND") and False else w.capitalize() for w in k.split())  # noqa: E731
            rev = {tidy(k): v for k, v in rev.items()}
            prof = {tidy(k): v for k, v in prof.items()}
        if len(rev) < 2 or len(rev) > 12:
            continue
        ys = [y for y in set().union(*[set(v) for v in rev.values()]) if y in total_by_year]
        if not ys or not all(all(y in v for y in ys) for v in rev.values()):
            continue
        gap = {y: abs(total_by_year[y]) - sum(v[y] for v in rev.values()) for y in ys}
        tied = all(abs(gap[y]) <= 0.005 * abs(total_by_year[y]) for y in ys)
        if tied and re.search(r"segment", title, re.I) \
                and any(abs(gap[y]) > 0.0005 * abs(total_by_year[y]) + 1 for y in ys):
            tied = False        # a small, real difference (KO's corporate revenue) is shown, not rounded away
        full_prof = all(m in prof and all(y in prof[m] for y in ys) for m in rev)
        plug = False
        if not tied:
            # reportable segments before corporate items and eliminations: the note must be the segment note, and
            # the difference small (15% of revenue) in every year
            if not (re.search(r"segment", title, re.I) and len(rev) >= 2
                    and all(abs(gap[y]) <= 0.15 * abs(total_by_year[y]) for y in ys)):
                continue
            plug = True
        if plug:
            # v1.19 (MCD live): 'International Developmental Licensed Markets & Corporate' is a reportable segment
            # whose name contains 'Corporate', so it was set aside and its revenue came back as an unnamed
            # `Corporate and eliminations` line that both runs renamed by hand. A member set aside for its name
            # whose revenue IS the difference, in every year, is that segment and keeps its name and its profit.
            named = None
            for nm, blk in aside.items():
                i0 = next((i for i, (lb, _) in enumerate(blk) if REV_ROW.search(lb) and not NOT_REV.search(lb)), None)
                if i0 is None:
                    continue
                r_ = {y: abs(v) for y, v in zip(years, blk[i0][1]) if y and v is not None}
                if all(y in r_ and abs(r_[y] - gap[y]) <= 0.0005 * abs(total_by_year[y]) + 1.5 for y in ys):
                    pr = next((vs for lb, vs in blk if PROFIT_ROW.search(lb)
                               and (EBIT_ROW.search(lb) or not NOT_PROFIT.search(lb))), None)
                    named = (nm, {y: r_[y] for y in ys},
                             {y: v for y, v in zip(years, pr) if y and v is not None} if pr else None)
                    break
            if named:
                rev[named[0]] = named[1]
                if named[2]:
                    prof[named[0]] = {y: v for y, v in named[2].items() if y in ys}
                plug = False
                full_prof = all(m in prof and all(y in prof[m] for y in ys) for m in rev)
        # v1.8: the reportable segments (the split with a profit line for every member) come before a product or
        # geography split that also sums to revenue; AMZN's draft took its 7 product lines and one run kept them,
        # the other rebuilt on the 3 segments: $83 vs $113. `prefer` keeps older filings on the same members.
        # v1.11 (Sravan, Dec 8 2026, from the professor's AAPL model): revenue is built from what the company sells.
        # A split whose members are all regions (Apple: Americas, Europe, Greater China, ...) ranks below a product
        # or business split that also sums to revenue, even when only the regions carry a profit line.
        by_product = not all(GEO.search(m) for m in rev)
        rev = {k: {y: v[y] for y in ys} for k, v in rev.items()}
        prof = {k: {y: v[y] for y in ys if y in v} for k, v in prof.items() if k in rev}
        same = False
        if like is not None:
            base = {k: v for k, v in like.items() if k != PLUG}
            mp = match_members(base, rev)
            if mp is None or plug != (PLUG in like):
                continue
            rev = {mp[k]: v for k, v in rev.items()}
            prof = {mp[k]: v for k, v in prof.items()}
            same = True
        if plug:
            rev[PLUG] = {y: gap[y] for y in ys}
        score = (same or (full_prof and prefer is not None and set(rev) == set(prefer)), by_product, full_prof,
                 not plug, bool(re.search(r"segment", title, re.I)), len(ys), len(rev))
        if best is None or score > best[0]:
            best = (score, rev, prof)
    return (best[1], best[2]) if best else (None, None)


def ytd_segments(md_text, members, period_end):
    """Year-to-date revenue and profit per member from a 10-Q's notes: {member: (cur, prior)} for each."""
    best = None
    for title, _, cols, rows in tables(md_text):
        if not re.search(r"segment|disaggregat|revenue", title, re.I):
            continue
        per = [col_period(c) for c in cols]
        mo = max((p[0] or 0) for p in per)
        if not mo:
            continue
        cur = next((i for i, p in enumerate(per) if p[0] == mo and p[1] and str(p[1]) == period_end), None)
        pri = next((i for i, p in enumerate(per) if p[0] == mo and p[1] and str(p[1]) != period_end), None)
        if cur is None or pri is None:
            continue
        rev, prof = {}, {}
        for member, label, vals in rows:
            if member not in members:
                continue
            if REV_ROW.search(label) and not NOT_REV.search(label) and member not in rev:
                if vals[cur] is not None and vals[pri] is not None:
                    rev[member] = (abs(vals[cur]), abs(vals[pri]))
            elif PROFIT_ROW.search(label) and not NOT_PROFIT.search(label) and member not in prof:
                if vals[cur] is not None and vals[pri] is not None:
                    prof[member] = (vals[cur], vals[pri])
        if set(rev) == set(members) and (best is None or len(prof) > len(best[1])):
            best = (rev, prof)
    return best or (None, None)


# ---------------------------------------------------------------- the latest 10-Q
def latest_10q(st, last_fy_end):
    qs = [(k, v) for k, v in st.items() if k.startswith("10-Q") and v["period_end"] > last_fy_end]
    return max(qs, key=lambda kv: kv[1]["period_end"]) if qs else (None, None)


def q_values(page, period_end):
    """{concept: (ytd_cur, ytd_prior)} for an IS/CF page, {concept: latest} for a BS page; members skipped."""
    if not page:
        return {}, 0
    usd = page.get("scale_to_millions", 1.0)
    per = [col_period(f"{c.get('group', '')} {c.get('date', '')}") for c in page["columns"]]
    mo = max((p[0] or 0) for p in per)
    if mo:
        cur = next((i for i, p in enumerate(per) if p[0] == mo and p[1] and str(p[1]) == period_end), None)
        pri = next((i for i, p in enumerate(per) if p[0] == mo and p[1] and str(p[1]) != period_end), None)
        if cur is None or pri is None:
            return {}, 0
        out = {}
        for r in page["rows"]:
            if r.get("header") or r.get("member") or not r.get("concept"):
                continue
            a, b = r["values"][cur], r["values"][pri]
            if a is not None and b is not None and r["concept"] not in out:
                out[r["concept"]] = (a * usd, b * usd)
        return out, mo
    out = {}
    for r in page["rows"]:
        if r.get("header") or r.get("member") or not r.get("concept"):
            continue
        if r["values"] and r["values"][0] is not None and r["concept"] not in out:
            out[r["concept"]] = r["values"][0] * usd
    return out, 0


def _signed(ytd, hist_last, history=None):
    """The 10-Q page may show a line with the other sign from the model's history (costs). Flip only when both
    year-to-date values disagree in sign with the full year and with the line's recent history; a single sign change
    is a real turnaround (loss to profit), not a presentation difference."""
    a, b = ytd
    if not hist_last:
        return a, b
    hist = [v for v in (history or [hist_last]) if isinstance(v, (int, float)) and v][-3:]
    pos = hist_last > 0
    if all((v > 0) == pos for v in hist) and a and b and (a > 0) != pos and (b > 0) != pos:
        return -a, -b
    return a, b


SHARES_BOUGHT = ("us-gaap:TreasuryStockSharesAcquired", "us-gaap:StockRepurchasedDuringPeriodShares",
                 "us-gaap:StockRepurchasedAndRetiredDuringPeriodShares")


def shares_repurchased_ytd(page, fy_start, period_end):
    """v2.5.2 (Salesforce live, Dec 15 2026): shares the company has already bought back this fiscal year, from the
    10-Q's statement of equity. The model priced the year's whole buyback at today's price, so the 25 billion
    accelerated repurchase (133 million shares at 187.91, already delivered) retired 194 million shares instead of
    the 144 million the 10-Q shows. Two layouts: period columns (3 and 9 months ended), or a roll-forward of
    quarter blocks ("Beginning balance at", "Ending balance at"). None when the page shows neither."""
    if not page:
        return None
    usd = page.get("scale_to_millions", 1.0)
    rows = [r for r in page["rows"] if not r.get("member")]
    per = [col_period(f"{c.get('group', '')} {c.get('date', '')}") for c in page["columns"]]
    if any(p_[0] for p_ in per):
        vals, _ = q_values(page, period_end)
        got = [abs(vals[c][0]) for c in SHARES_BOUGHT if c in vals]
        return round(got[0] * usd, 3) if got else None
    blocks, start, cur = [], None, 0.0
    for r in rows:
        lab = r.get("label", "")
        m_ = re.search(r"\bbalances?\b.*?\bat\s+([A-Z][a-z]{2}\.? \d{1,2}, \d{4})", lab, re.I)
        if m_:
            d_ = str(parse_date(m_.group(1)))
            # "Beginning" opens a block, "Ending" closes one; a plain "Balance at" (Exxon) opens one when its date is
            # earlier than the open block's and closes it when later
            # v2.5.3: "Balance at beginning and end of period at" (Home Depot) closes a block
            closing = re.search(r"\bend(ing)?\b", lab, re.I)
            opening = not closing and (re.search(r"\bbeginning\b", lab, re.I) or start is None or d_ < start)
            if d_ == start:
                continue
            if opening:
                start, cur = d_, 0.0
            else:
                if start:
                    blocks.append((start, d_, cur))
                start, cur = d_, 0.0
            continue
        if r.get("concept") in SHARES_BOUGHT:
            v = next((x for x in r["values"] if isinstance(x, (int, float))), None)
            if v:
                cur += abs(v) * usd
    ytd = [b for b in blocks if b[0] == fy_start and b[1] == period_end and b[2]]
    if ytd:
        return round(ytd[0][2], 3)
    chain, at, total = {}, fy_start, 0.0
    for b in blocks:                    # quarter blocks: from each start, the shortest block
        if b[0] >= fy_start and b[1] <= period_end and (b[0] not in chain or b[1] < chain[b[0]][1]):
            chain[b[0]] = b
    while at in chain and at != period_end:
        total += chain[at][2]
        at = chain[at][1]
    return round(total, 3) if at == period_end and total else None


DIV_PER_SHARE = ("us-gaap:CommonStockDividendsPerShareDeclared", "us-gaap:CommonStockDividendsPerShareCashPaid")
DIV_AMOUNT = ("us-gaap:Dividends", "us-gaap:DividendsCommonStock", "us-gaap:DividendsCommonStockCash")
DIV_LABEL = re.compile(r"\b(cash )?dividends?\b.*\bdeclared\b|\bdeclared\b.*\bdividends?\b|^cash dividends\b", re.I)
PER_SHARE_IN_LABEL = re.compile(r"\$\s?(\d+\.\d+)\s*(?:per|a|/)\s*(?:common\s+)?share", re.I)


def _quarter_shares(page, period_end):
    """v2.5.3: the 10-Q's diluted (else basic) weighted share count for the three months to period_end, millions."""
    if not page:
        return None
    usd_sh = 1.0
    per = [col_period(f"{c.get('group', '')} {c.get('date', '')}") for c in page["columns"]]
    q3 = next((i for i, p_ in enumerate(per) if p_[0] == 3 and str(p_[1]) == period_end), None)
    if q3 is None:
        return None
    for c in ("us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
              "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"):
        r = next((r for r in page["rows"] if r.get("concept") == c and not r.get("member")
                  and q3 < len(r["values"]) and r["values"][q3]), None)
        if r:
            v = abs(r["values"][q3]) * usd_sh
            return round(v / 1e6, 3) if v > 1e5 else round(v, 3)      # shares or millions of shares
    return None


def dividends_last_quarter(pages, period_end):
    """v2.5.3 (outside review of the v2.5.2 runs: Delta's run, with no web, typed an estimated 0.20 a quarter as the
    latest declaration and the check passed it; the company had declared 0.215): what the 10-Q says the company
    declared in its latest quarter, from the statement of equity or the income statement. {per_share} when the
    filing gives it a share (a tagged figure, or "$0.215 per share" in the line's name), else {value} in millions
    for the checker to divide by the share count; with {start, end}. None when the 10-Q shows neither."""
    for page in pages:
        if not page:
            continue
        usd = page.get("scale_to_millions", 1.0)
        per = [col_period(f"{c.get('group', '')} {c.get('date', '')}") for c in page["columns"]]
        q3 = next((i for i, p_ in enumerate(per) if p_[0] == 3 and str(p_[1]) == period_end), None)
        if q3 is not None:
            for r in page["rows"]:
                if r.get("header") or r.get("member") or q3 >= len(r["values"]) or r["values"][q3] is None:
                    continue
                if r.get("concept") in DIV_PER_SHARE and r["values"][q3]:
                    return {"per_share": abs(r["values"][q3]), "end": period_end, "months": 3}
            for r in page["rows"]:
                if r.get("header") or r.get("member") or q3 >= len(r["values"]) or r["values"][q3] is None:
                    continue
                if r.get("concept") in DIV_AMOUNT and r["values"][q3]:
                    return {"value": round(abs(r["values"][q3]) * usd, 3), "end": period_end, "months": 3}
            continue
        # a roll-forward of quarter blocks ("Beginning balance at", "Ending balance at")
        blocks, start, cur, each = [], None, 0.0, None
        for r in page["rows"]:
            if r.get("member"):
                continue
            lab = r.get("label", "")
            m_ = re.search(r"\bbalances?\b.*?\bat\s+([A-Z][a-z]{2}\.? \d{1,2}, \d{4})", lab, re.I)
            if m_:
                d_ = str(parse_date(m_.group(1)))
                closing = re.search(r"\bend(ing)?\b", lab, re.I)
                opening = not closing and (re.search(r"\bbeginning\b", lab, re.I) or start is None or d_ < start)
                if d_ == start:
                    continue
                if opening:
                    start, cur, each = d_, 0.0, None
                else:
                    if start:
                        blocks.append((start, d_, cur, each))
                    start, cur, each = d_, 0.0, None
                continue
            if r.get("concept") in DIV_AMOUNT or (DIV_LABEL.search(lab) and not re.search(r"preferred", lab, re.I)):
                v = next((x for x in r["values"] if isinstance(x, (int, float))), None)
                if v:
                    cur += abs(v) * usd
                    ps = PER_SHARE_IN_LABEL.search(lab)
                    if ps:
                        each = float(ps.group(1))
        qs = [b for b in blocks if b[1] == period_end and b[2] and b[0] < b[1]]
        if qs:
            b = max(qs, key=lambda x: x[0])                 # the shortest block that ends at the 10-Q's date
            d0, d1 = (_dt.date.fromisoformat(str(x)[:10]) for x in b[:2])
            months = round((d1 - d0).days / 30.4)
            if months <= 4:
                out = {"value": round(b[2], 3), "start": b[0], "end": b[1], "months": 3}
                if b[3]:
                    out["per_share"] = b[3]
                return out
    return None


# ---------------------------------------------------------------- build
def apply(model, st, notes, fy_by_end, src_of_filing):
    """Revenue skeleton, operating income on the Revenue sheet, and year 1 from the latest 10-Q. Returns notes for
    the draft report."""
    rep = []
    co = model["company"]
    years, nf = co["history_years"], len(co["forecast_years"])
    is_lines, bs_lines = model["income_statement"]["lines"], model["balance_sheet"]["lines"]
    rev_is = next((d for d in is_lines if d.get("role") == "revenue"), None)
    oi_is = next((d for d in is_lines if d.get("role") == "operating_income"), None)
    if not rev_is or not rev_is.get("history"):
        return ["skeleton: no revenue line; revenue and operating income left for Claude"]
    total = dict(zip(years, rev_is["history"]))
    last_end = max(fy_by_end)
    qname, q = latest_10q(st, last_end)
    q_src = src_of_filing.get(qname, "")
    q_end = q["period_end"] if q else None
    q_is, q_mo = q_values(q["statements"].get("IS"), q_end) if q else ({}, 0)
    q_bs, _ = q_values(q["statements"].get("BS"), q_end) if q else ({}, 0)
    if q and not q_is:
        rep.append(f"year 1: the {qname} income statement has no year-to-date columns; year 1 left on defaults")

    def y1(line):
        """Year-1 value from the 10-Q for an income line: YTD + (last year - last year's YTD); None if unknown."""
        c = line.get("concept")
        # v2.5.2 (Delta): the 10-Q values are keyed by concept with members skipped, so a member line (passenger
        # revenue) read the whole company's year-to-date change. A member line never takes a face value.
        if not c or c not in q_is or not line.get("history") or line.get("member"):
            return None
        last = line["history"][-1]
        if not isinstance(last, (int, float)):
            return None
        a, b = _signed(q_is[c], last, line.get("history"))
        return a + (last - b)

    def growth_reason(name, g1, ytd_txt, cagr):
        head = f"{g1:+.1%} in year 1: {ytd_txt}" if ytd_txt else f"{cagr:+.1%} in year 1"
        return (f"{head}; later years {cagr:+.1%}, the 3-year growth rate (draft default: set every year from the "
                f"trend, the market outlook, the room the business has to grow and guidance)")

    def cagr(h):
        h = [v for v in h if isinstance(v, (int, float)) and v]
        if len(h) == 3 and h[0] > 0 and h[-1] > 0:      # v1.13: three restated years give a 2-year rate
            return round((h[-1] / h[0]) ** (1 / 2) - 1, 4)
        if len(h) < 4 or h[-4] <= 0 or h[-1] <= 0:
            return 0.0
        return round((h[-1] / h[-4]) ** (1 / 3) - 1, 4)

    # ---- revenue lines: segments from the latest 10-K note when they tie, else one total
    k_notes = sorted([n for n in notes if n.startswith("10-K")], key=lambda n: n, reverse=True)
    # v1.13: the latest 10-K decides the split (its own, restated figures). An older 10-K only adds earlier years
    # when it reports the same members (matched by an overlapping year's figures, so a renamed segment still
    # matches). When it does not (KO after 2023, UPS in 2025), the segments carry the years the latest 10-K
    # restates and earlier years stay blank; total revenue keeps all its reported years.
    seg_rev, seg_prof = {}, {}
    if k_notes:
        seg_rev, seg_prof = segment_table(notes[k_notes[0]], total, fy_by_end)
        seg_rev, seg_prof = seg_rev or {}, seg_prof or {}
    if not seg_rev:
        # v1.15: no note gives a split that adds up (one reportable segment, CRM): use the revenue lines the income
        # statement itself shows, when there are any. Last resort only, so COST and AAPL keep their note splits.
        faces = {fname: face_revenue_md(f.get("statements", {}).get("IS")) for fname, f in st.items()}
        if any(faces.values()):
            notes = {k: (notes.get(k, "") + "\n" + faces.get(k, "")) if faces.get(k) else notes.get(k, "")
                     for k in set(notes) | set(faces)}
            k_notes = sorted([n for n in notes if n.startswith("10-K")], key=lambda n: n, reverse=True)
            if k_notes:
                seg_rev, seg_prof = segment_table(notes[k_notes[0]], total, fy_by_end)
                seg_rev, seg_prof = seg_rev or {}, seg_prof or {}
    for n in k_notes[1:]:
        if not seg_rev:
            break
        r, p = segment_table(notes[n], total, fy_by_end, like=seg_rev)
        if not r:
            break
        for mbr, vals in r.items():
            seg_rev[mbr].update({y: v for y, v in vals.items() if y not in seg_rev[mbr]})
        for mbr, vals in (p or {}).items():
            if mbr in seg_prof:
                seg_prof[mbr].update({y: v for y, v in vals.items() if y not in seg_prof[mbr]})
    seg_years = [y for y in years if seg_rev and all(y in v for v in seg_rev.values())]
    while seg_years and seg_years != years[-len(seg_years):]:       # keep the unbroken run up to the last year
        seg_years = seg_years[1:]
    if len(seg_years) < 2:
        seg_rev, seg_years = {}, []
    partial = bool(seg_rev) and len(seg_years) < len(years)
    real = [k for k in seg_rev if k != PLUG]
    seg_prof = {k: v for k, v in seg_prof.items() if k in real and all(y in v for y in seg_years)}
    if seg_prof and set(seg_prof) != set(real):
        seg_prof = {}

    def col(d):
        """A member's values on the model's history years; None where the latest 10-K does not restate the year."""
        return [d.get(y) if y in seg_years else None for y in years]
    q_seg_rev, q_seg_prof = (None, None)
    q_note = notes.get(qname) if qname else None
    if seg_rev and q_note:
        q_seg_rev, q_seg_prof = ytd_segments(q_note, set(seg_rev), q_end)
    k_src = ", ".join(src_of_filing[k] for k in sorted(src_of_filing) if k.startswith("10-K"))
    rev_src = rev_is.get("history_source", k_src)
    lines = []
    tr = model["revenue"]["lines"][0]
    switches = []

    def growth_line(name, hist, src, ytd=None):
        c = cagr(hist)
        g1, txt = c, ""
        if ytd:
            a, b = ytd
            full = a + (hist[-1] - b)
            g1 = round(full / hist[-1] - 1, 4)
            txt = (f"{q_mo}-month {q_end[:4]} {a:,.0f} vs {b:,.0f} ({a / b - 1:+.1%}, {q_src}) plus last year's "
                   f"remaining {hist[-1] - b:,.0f}")
        base = [g1] + [c] * (nf - 1)
        p = {"label": "Growth", "history": f"{{{name}}} / {{{name}@prev}} - 1", "base": base,
             "reason": growth_reason(name, g1, txt, c), "source": ", ".join(x for x in (src, q_src if ytd else "")
                                                                            if x)}
        return {"name": name, "history": [round(v, 3) if v is not None else None for v in hist],
                "history_source": src, "forecast": "{prev} * (1 + {param})", "param": p}

    def margin_line(name, of, hist_prof, hist_rev, src, ytd=None, ytd_rev=None):
        ratios = [a / b for a, b in zip(hist_prof[-3:], hist_rev[-3:]) if b and a is not None]
        avg = round(sum(ratios) / len(ratios), 4) if ratios else 0.0
        m1, txt = avg, ""
        if ytd and ytd_rev:
            full_p = ytd[0] + (hist_prof[-1] - ytd[1])
            full_r = ytd_rev[0] + (hist_rev[-1] - ytd_rev[1])
            if full_r:
                m1 = round(full_p / full_r, 4)
                txt = (f"{q_mo}-month {q_end[:4]} margin {ytd[0] / ytd_rev[0]:.1%} ({q_src}) with last year's "
                       f"remaining months")
        p = {"label": "Operating margin", "history": f"{{{name}}} / {{{of}}}", "base": [m1] + [avg] * (nf - 1),
             "reason": (f"{m1:.1%} in year 1" + (f": {txt}" if txt else "") + f"; later years {avg:.1%}, the "
                        f"3-year average (draft default: set from the trend, mix, scale and guidance)"),
             "source": ", ".join(x for x in (src, q_src if txt else "") if x)}
        return {"name": name, "history": [round(v, 3) if v is not None else None for v in hist_prof],
                "history_source": src, "forecast": f"{{{of}}} * {{param}}", "param": p}

    oi_hist = (oi_is.get("history") or oi_is.get("reported")) if oi_is else None
    q_oi = None
    if oi_is and oi_is.get("concept") in q_is and oi_hist:
        q_oi = _signed(q_is[oi_is["concept"]], oi_hist[-1], oi_hist)
    q_rev = _signed(q_is[rev_is["concept"]], rev_is["history"][-1], rev_is["history"]) if rev_is.get("concept") in q_is else None

    if seg_rev:
        order = sorted(real, key=lambda k: -seg_rev[k][years[-1]]) + ([PLUG] if PLUG in seg_rev else [])
        lines.append({"name": "Revenue by segment", "header": True})
        for mbr in order:
            ln = growth_line(mbr, col(seg_rev[mbr]), k_src, (q_seg_rev or {}).get(mbr))
            if mbr == PLUG:
                ln["param"]["reason"] = ("the difference between the reportable segments and consolidated revenue "
                                         "(intersegment sales, corporate items). " + ln["param"]["reason"])
            lines.append(ln)
        for mbr in order[:3]:
            switches.append((mbr, "growth"))
        if partial:
            # the total keeps every reported year; the segments start where the latest 10-K restates them
            tr = {k: v for k, v in tr.items() if k not in ("forecast", "param")}
            tr.update(forecast=" + ".join("{%s}" % n for n in order), bold=True, blank_before=True)
            model["revenue"]["segments_since"] = seg_years[0]
            model["revenue"]["segments_note"] = (
                f"Segment lines start in {seg_years[0]}: the latest 10-K restates {seg_years[0]}-{seg_years[-1]} on "
                f"the current segments, and the earlier 10-K reports a different set, so earlier years are not "
                f"filled (never reallocate them by hand; total revenue shows all {len(years)} years)")
        else:
            tr = {k: v for k, v in tr.items() if k not in ("history", "history_source", "forecast", "param")}
            tr.update(sum=list(order), bold=True, blank_before=True)
        lines.append(tr)
        rep.append(f"revenue: {len(order)} segment lines from the 10-K segment note ({', '.join(order)}); they sum "
                   f"to total revenue " + (f"in {seg_years[0]}-{seg_years[-1]}, the years the latest 10-K restates "
                                           f"(earlier years blank: the older 10-K uses different segments)"
                                           if partial else "every year"))
    else:
        ln = growth_line("Total revenue", rev_is["history"], rev_src, q_rev)
        tr.update({k: ln[k] for k in ("forecast", "param")})
        lines.append(tr)
        switches.append(("Total revenue", "growth"))
        rep.append("revenue: no segment split that sums to total revenue was found in the notes; one total line. "
                   "Split it by segment if the company reports one")

    # ---- operating income on the Revenue sheet
    if oi_hist and all(isinstance(v, (int, float)) for v in oi_hist):
        if seg_rev and seg_prof:
            lines.append({"name": "Operating income by segment", "header": True, "blank_before": True})
            names = []
            segs = [m_ for m_ in order if m_ != PLUG]
            for mbr in segs:
                nm = f"{mbr} operating income"
                qp = (q_seg_prof or {}).get(mbr)
                qr = (q_seg_rev or {}).get(mbr)
                lines.append(margin_line(nm, mbr, col(seg_prof[mbr]), col(seg_rev[mbr]), k_src, qp, qr))
                names.append(nm)
            corp = [round(o - sum(seg_prof[mbr][y] for mbr in segs), 3) if y in seg_years else None
                    for o, y in zip(oi_hist, years)]
            lines.append(margin_line("Corporate and other", "Total revenue", corp, rev_is["history"], k_src))
            lines[-1]["param"]["label"] = "% of revenue"
            names.append("Corporate and other")
            for mbr in segs[:3]:
                switches.append((f"{mbr} operating income", "margin"))
            if partial:
                # v2.4 (Stryker live, Dec 14: "Typed history has a source" on this line): an income statement
                # whose operating income is a formula line carries its filing under reported_source only
                oi_src = oi_is.get("history_source") or oi_is.get("reported_source") or ""
                lines.append({"name": "Operating income", "history": list(oi_hist),
                              "history_source": oi_src,
                              "forecast": " + ".join("{%s}" % n for n in names), "bold": True,
                              "reported": list(oi_hist), "reported_source": oi_src})
            else:
                lines.append({"name": "Operating income", "sum": names, "bold": True, "reported": list(oi_hist),
                              "reported_source": oi_is.get("history_source") or oi_is.get("reported_source") or ""})
            rep.append("operating income: segment margins from the 10-K segment note, plus corporate and other")
        else:
            lines.append(margin_line("Operating income", "Total revenue", oi_hist, rev_is["history"],
                                     oi_is.get("history_source") or oi_is.get("reported_source") or rev_src, q_oi,
                                     q_rev))
            lines[-1]["bold"] = True
            lines[-1]["blank_before"] = True
            switches.append(("Operating income", "margin"))
            rep.append("operating income: one total margin on the Revenue sheet" +
                       ("; the segment note has no segment profit for every segment" if seg_rev else ""))
        if not _balance_is(model, rev_is, oi_is, years):
            rep.append("operating income: no income-statement cost line could be balanced to {Rev:Operating "
                       "income}; do it by hand (SKILL.md step 3)")
    elif seg_rev and seg_prof:
        # v2.4 (Deere and Exxon live: no operating income line on the income statement, so the draft left segment
        # profit out and each run typed it from the segment note by hand): the segment profit lines come from the
        # note, with their sources and margins, and add up to the Revenue sheet's operating income. Corporate items
        # and the cost line that ties it to the income statement stay the run's call.
        lines.append({"name": "Operating income by segment", "header": True, "blank_before": True})
        names = []
        segs = [m_ for m_ in order if m_ != PLUG]
        for mbr in segs:
            nm = f"{mbr} operating income"
            lines.append(margin_line(nm, mbr, col(seg_prof[mbr]), col(seg_rev[mbr]), k_src,
                                     (q_seg_prof or {}).get(mbr), (q_seg_rev or {}).get(mbr)))
            names.append(nm)
        for mbr in segs[:3]:
            switches.append((f"{mbr} operating income", "margin"))
        tot = [round(sum(seg_prof[mbr][y] for mbr in segs), 3) if y in seg_years else None for y in years]
        lines.append({"name": "Operating income", "history": tot, "history_source": k_src,
                      "forecast": " + ".join("{%s}" % n for n in names), "bold": True})
        rep.append("operating income: segment profit from the 10-K segment note; the income statement has no "
                   "operating income line, so corporate items and the balancing cost line are still to add")
    try:        # v1.16 (UPS live): Supply Chain Solutions, a fifth of revenue, sat in the plug under a corporate name
        if PLUG in seg_rev and total.get(years[-1]):
            share = abs(seg_rev[PLUG][years[-1]]) / abs(total[years[-1]])
            if share > 0.05:
                rep.append(f"revenue: `{PLUG}` is {share:.0%} of {years[-1]} revenue, too large to be corporate "
                           f"items. The 10-K reports a business outside its reportable segments (an `all other` or "
                           f"named category): give the line that business's name with `lines: [{{rename: \"{PLUG}\", to: \"...\"}}]` "
                           f"(a rename keeps history and references and needs no reason) and forecast it as one")
    except Exception:                  # noqa: BLE001
        pass
    model["revenue"]["lines"] = lines
    model["revenue"]["depth"] = ("draft: " + ("segments as reported in the 10-K segment note" if seg_rev else
                                              "one total line") + "; confirm or deepen (rule 0.11)")

    # switches with draft bull/bear: +/- 2 points of growth, +/- 1 point of margin
    for nm, kind in switches:
        ln = next((x for x in lines if x.get("name") == nm and "param" in x), None)
        if not ln:
            continue
        step = 0.02 if kind == "growth" else 0.01
        p = ln["param"]
        p["switch"] = f"{nm.replace(' operating income', '')} {kind}"
        p["switch_basis"] = "core_segment"
        p["bull"] = [round(v + step, 4) for v in p["base"]]
        p["bear"] = [round(v - step, 4) for v in p["base"]]
        p["reason"] += f". Bull/bear +/-{step:.0%} (draft default)"

    # v1.13: the 10-Q's year-to-date net income, kept for the checker's year-1 test
    try:
        ni_ln = next(d for d in is_lines if d["name"] == model["income_statement"]["net_income_line"])
        if ni_ln.get("concept") in q_is and ni_ln.get("history"):
            a_, b_ = _signed(q_is[ni_ln["concept"]], ni_ln["history"][-1], ni_ln["history"])
            co.setdefault("year1_evidence", {})["net_income"] = {
                "ytd": a_, "ytd_prior": b_, "months": q_mo, "period_end": q_end, "source": q_src}
    except Exception:                  # noqa: BLE001
        pass

    # v1.16: the same evidence for operating income, the tax rate and buybacks, so year 1 of each starts from what
    # the company has already reported and the checker can say when a forecast leaves it
    try:
        ev = co.setdefault("year1_evidence", {})
        base = {"months": q_mo, "period_end": q_end, "source": q_src}
        if q_oi and oi_hist:
            ev["operating_income"] = dict(base, ytd=q_oi[0], ytd_prior=q_oi[1], last=oi_hist[-1])
        pre_l = next((d for d in is_lines if d.get("role") == "pretax_income"), None)
        tax_l = next((d for d in is_lines if d.get("role") == "tax"), None)
        if pre_l and tax_l and pre_l.get("concept") in q_is and tax_l.get("concept") in q_is:
            p_, t_ = q_is[pre_l["concept"]][0], q_is[tax_l["concept"]][0]
            if p_ and 0 <= abs(t_ / p_) <= 0.6:
                ev["tax_rate"] = dict(base, ytd_rate=round(abs(t_ / p_), 4))
        try:
            dq = dividends_last_quarter([q["statements"].get("EQ"), q["statements"].get("IS")], q_end) if q else None
        except Exception:              # noqa: BLE001
            dq = None
        if dq:
            # v2.5.3: the latest quarter's declared dividend, the filing's own figure the Cover's declaration is
            # checked against, with the quarter's diluted share count to put a total on a per-share basis
            if "per_share" not in dq:
                sh = _quarter_shares(q["statements"].get("IS"), q_end)
                if sh:
                    dq["shares"] = sh
            ev["dividends_quarter"] = dict(dq, source=q_src)
        q_cf, _ = q_values(q["statements"].get("CF"), q_end) if q else ({}, 0)
        bb = next((q_cf[c] for c in q_cf if re.search(r":PaymentsForRepurchaseOf(Common|Equity)", c)), None)
        if bb and q_mo:
            a_, b_ = abs(bb[0]), abs(bb[1])
            ev["repurchases"] = dict(base, ytd=a_, ytd_prior=b_)
            # v2.5.2: a buyback already made is a completed transaction: its shares are the ones the 10-Q reports,
            # not the cash divided by today's price (Changes in Equity, year 1)
            try:
                n_ = shares_repurchased_ytd(q["statements"].get("EQ"), str(last_end), q_end)
            except Exception:          # noqa: BLE001
                n_ = None
            eqb = model.get("equity")
            if n_ and a_ and isinstance(eqb, dict):
                eqb["repurchased_to_date"] = {
                    "value": round(a_, 1), "shares": n_, "period_end": q_end, "source": q_src,
                    "reason": (f"{q_mo} months to {q_end}: {a_:,.0f} paid for {n_:,.1f}M shares ({a_ / n_:,.2f} a "
                               f"share), as the 10-Q reports ({q_src}); year 1 retires these shares plus what is left "
                               f"of the year's buyback at the year-1 price (draft default: check an accelerated "
                               f"repurchase is fully delivered)")}
                rep.append(f"buybacks: {n_:,.1f}M shares already repurchased this year for {a_:,.0f} ({q_src}); "
                           f"year 1 keeps them as reported")
            rv = (model.get("equity") or {}).get("repurchase_value")
            if isinstance(rv, dict) and isinstance(rv.get("base"), list) and rv["base"] \
                    and "draft default" in str(rv.get("reason", "")):
                avg = rv["base"][0]
                # year to date plus last year's remaining months, never less than the cash already paid
                cf_l = next((d for sec in model.values() if isinstance(sec, dict)
                             for d in (sec.get("lines") or []) if isinstance(d, dict)
                             and re.search(r":PaymentsForRepurchaseOf(Common|Equity)", str(d.get("concept", "")))),
                            None)
                h_ = [v for v in ((cf_l or {}).get("history") or (cf_l or {}).get("reported") or [])
                      if isinstance(v, (int, float))]
                rest = max(abs(h_[-1]) - b_, 0.0) if h_ else a_ * (12.0 - q_mo) / q_mo
                y1v = round(a_ + rest, 1)
                rv["base"] = [y1v] + list(rv["base"][1:])
                rv["reason"] = (f"year 1 {y1v:,.0f}: {q_mo}-month {q_end[:4]} repurchases {a_:,.0f} ({q_src}; "
                                f"{b_:,.0f} a year earlier) plus last year's remaining months, never below the cash "
                                f"already paid; later years {avg:,.0f}, the 3-year average (draft default: an "
                                f"accelerated repurchase already paid stays in year 1, and what is left of an "
                                f"authorisation is spread over the term the company gives)")
                rep.append(f"buybacks: year 1 set from the 10-Q ({a_:,.0f} in {q_mo} months); later years on the "
                           f"3-year average")
    except Exception:                  # noqa: BLE001
        pass

    # ---- PP&E schedule: net PP&E rolls forward with capex and depreciation (capex is Claude's call)
    sch = _ppe_schedule(model, q, q_end, q_src, q_mo, rev_is, nf)
    if sch:
        rep.append(sch)
        xd = _excess_depreciation(model, nf)
        if xd:
            rep.append(xd)

    # ---- interest expense on average debt, and a credit line for scenarios that would run out of cash
    for note in (_interest(model, q_is, q_mo, q_end, q_src, nf), _credit_line(model, nf)):
        if note:
            rep.append(note)

    # ---- year 1 from the 10-Q for income lines on % of revenue / tax rate / amount, and balance sheet lines
    n_is = n_bs = 0
    if q_is and q_rev:
        rev1 = q_rev[0] + (rev_is["history"][-1] - q_rev[1])
        pre = next((d for d in is_lines if d.get("role") == "pretax_income"), None)
        pre1 = y1(pre) if pre else None
        for d in is_lines:
            p = d.get("param")
            if not p or DRAFT not in str(p.get("reason", "")):
                continue
            v = y1(d)
            if v is None:
                continue
            lab = p.get("label", "")
            if lab == "% of revenue" and rev1:
                p["base"][0] = round(v / rev1, 4)
            elif lab == "Effective tax rate" and pre1:
                p["base"][0] = round(v / pre1, 4)
            elif lab == "Amount":
                p["base"][0] = round(v, 3)
            else:
                continue
            v0 = p["base"][0]
            shown = f"{v0:.1%}" if lab in ("% of revenue", "Effective tax rate") else f"{v0:,.0f}"
            p["reason"] = (f"year 1 {shown}: {q_mo}-month {q_end[:4]} from the 10-Q ({q_src}) plus "
                           f"last year's remaining months; " + p["reason"])
            p["source"] = ", ".join(x for x in (p.get("source"), q_src) if x)
            n_is += 1
        q_moves = []
        ta_last = next(((d.get("reported") or d.get("history") or [0])[-1] or 0 for d in bs_lines
                        if d.get("concept") == "us-gaap:Assets"), 0)
        for d in bs_lines:
            c = d.get("concept")
            if not c or c not in q_bs or d.get("role") == "cash" or d.get("kind") == "equity":
                continue
            bal = q_bs[c]
            p = d.get("param")
            # v1.16 (DAL, CRM, XOM live): a quarter-end balance is not a year-end balance. September receivables
            # and prepaid balances were frozen as Delta's year-end, October receivables as Salesforce's, and June
            # working capital gave Exxon a first-year cash flow 2.2x its history; every run repaired them by hand.
            # Only debt takes the quarter's balance (an issue or repayment is news that stays); working-capital
            # lines keep their year-end ratios, and other large moves are listed for Claude to judge.
            if not d.get("debt"):
                last_ = (d.get("history") or [None])[-1]
                if isinstance(last_, (int, float)) and abs(bal - last_) > 0.02 * max(abs(ta_last), 1):
                    q_moves.append(f"{d['name']} {last_:,.0f} -> {bal:,.0f}")
                continue
            if p and DRAFT in str(p.get("reason", "")) and rev1:
                if p.get("label") == "Days of revenue":
                    p["base"][0] = round(bal / rev1 * 365, 1)
                elif p.get("label") == "% of revenue":
                    p["base"][0] = round(bal / rev1, 4)
                else:
                    continue
                v0 = p["base"][0]
                shown = f"{v0:.1%}" if p.get("label") == "% of revenue" else f"{v0:.1f} days"
                p["reason"] = (f"year 1 {shown}: the {q_end} balance {bal:,.0f} ({q_src}) held through "
                               f"year end; " + p["reason"])
                p["source"] = ", ".join(x for x in (p.get("source"), q_src) if x)
                n_bs += 1
            elif d.get("forecast") == "{prev}" and DRAFT in str(d.get("reason", "")) and d.get("history"):
                last = d["history"][-1]
                d["forecast"] = "{prev} + {param}"
                d["param"] = {"label": "Change", "base": [round(bal - last, 3)] + [0] * (nf - 1),
                              "reason": (f"year 1 {bal - last:+,.0f} to the {q_end} balance {bal:,.0f} ({q_src}), "
                                         f"held through year end; then held flat ({d['reason']})"),
                              "source": ", ".join(x for x in (d.get("history_source"), q_src) if x)}
                d.pop("reason", None)
                n_bs += 1
        # v1.20 (PG live, both runs): Procter & Gamble's debt was 4.8 billion higher at September 30 than at June 30
        # and its cash 5.4 billion higher (commercial paper sitting in cash). Holding that debt to year end made
        # modelled cash jump 65% in year 1 and nothing said why. The figures stay as drafted (the quarter is a
        # fact); the report names the move so the run decides whether the borrowing lasts.
        try:
            d_debt = sum(q_bs[d["concept"]] - d["history"][-1] for d in bs_lines
                         if d.get("debt") and d.get("concept") in q_bs and d.get("history")
                         and isinstance(d["history"][-1], (int, float)))
            cash_d = next((d for d in bs_lines if d.get("role") == "cash" and d.get("concept") in q_bs
                           and d.get("history") and isinstance(d["history"][-1], (int, float))), None)
            if cash_d and n_bs:
                c0, c1 = cash_d["history"][-1], q_bs[cash_d["concept"]]
                if d_debt > 0.02 * max(abs(ta_last), 1) and c1 - c0 > 0.5 * d_debt and c0 > 0:
                    rep.append(f"debt is {d_debt:,.0f} higher at {q_end} than at year end and cash {c1 - c0:,.0f} "
                               f"higher ({c0:,.0f} -> {c1:,.0f}): the borrowing is sitting in cash, so year-1 cash "
                               f"ends about {c1 / c0 - 1:+.0%} unless it is repaid. If the 10-Q says it is short-term "
                               f"(commercial paper, a maturity pre-funded), bring the debt lines' year-1 change "
                               f"back to the year-end level the company describes and cite it; if it is permanent, "
                               f"keep it and say so in the cash line's reason")
        except (KeyError, TypeError, IndexError):
            pass
        rep.append(f"year 1 from the {qname}: {n_is} income lines (year to date + last year's remaining months), "
                   f"{n_bs} debt lines (quarter-end balance held through year end). Other balance-sheet lines keep "
                   f"their year-end basis: a quarter-end balance is seasonal")
        if q_moves:
            rep.append(f"balances that moved more than 2% of total assets by {q_end} (not applied; apply one only "
                       f"if it is permanent, such as an acquisition): " + "; ".join(q_moves[:8]))
    elif not q:
        rep.append("year 1: no 10-Q after the last 10-K; year 1 uses the defaults")
    return rep


def _identity(top, leaves, bottom, n, sgn):
    return all(abs(top[i] - sgn * sum((d["history"][i] or 0) for d in leaves) - bottom[i])
               <= max(1.5, 0.002 * abs(top[i] or 1)) for i in range(n))


def _balance_is(model, rev_is, oi_is, years):
    """Point the income statement at {Rev:Operating income}: the largest cost between revenue and operating income
    becomes revenue less operating income less the other costs (signs as the statement shows them). Subtotals the
    statement prints (gross profit, total costs) become formulas. Pretax income, when typed, becomes operating income
    plus the lines between them, when history shows that identity."""
    import itertools
    lines = model["income_statement"]["lines"]
    i0, i1 = lines.index(rev_is), lines.index(oi_is)
    rv = rev_is["history"]
    oi = oi_is.get("history") or oi_is.get("reported")
    n = len(years)
    tol = lambda v: max(1.5, 0.002 * abs(v or 1))  # noqa: E731
    h = lambda d, i: (d.get("history") or [0] * n)[i] or 0  # noqa: E731
    span = [d for d in lines[i0 + 1:i1] if not d.get("header")]
    sub = re.compile(r"^total|gross (profit|margin)|^operating costs?$", re.I)
    leaves = [d for d in span if "sum" not in d and "formula" not in d and d.get("history") and not sub.search(d["name"])]
    subs = [d for d in span if d not in leaves]
    if not leaves:
        return False
    sgn = next((g for g in (1, -1) if all(abs(rv[i] - g * sum(h(d, i) for d in leaves) - oi[i]) <= tol(rv[i])
                                         for i in range(n))), None)
    if sgn is None:
        # v1.13 (CAT, Dec 8 2026): the costs on the face do not add up to the statement's own total because one
        # is missing from the pull (CAT's interest expense of Financial Products). When the typed total does give
        # operating income, the difference becomes a line of its own so the statement still balances by formula.
        t = next((d for d in subs if d.get("history") and "sum" not in d and "formula" not in d
                  and all(abs(rv[i] - h(d, i) - oi[i]) <= tol(rv[i]) for i in range(n))), None)
        if t is None:
            return False
        gap = [round(h(t, i) - sum(h(d, i) for d in leaves), 3) for i in range(n)]
        r3 = [g / rv[i] for i, g in enumerate(gap) if rv[i]][-3:]
        r = round(sum(r3) / len(r3), 4) if r3 else 0.0
        plug = {"name": "Operating costs not shown separately", "history": gap,
                "history_source": t.get("history_source", ""),
                "forecast": f"{{{rev_is['name']}}} * {{param}}",
                "param": {"label": "% of revenue", "history": f"{{Operating costs not shown separately}} / "
                                                              f"{{{rev_is['name']}}}", "base": [r] * len(
                              model["company"]["forecast_years"]),
                          "reason": (f"{r:.1%}: 3-year average. The statement's total operating costs less the cost "
                                     f"lines the pull found; name the line from the 10-K (draft default; replace "
                                     f"if it matters)"), "source": t.get("history_source", "")}}
        lines.insert(lines.index(t), plug)
        leaves.append(plug)
        span = [d for d in lines[lines.index(rev_is) + 1:lines.index(oi_is)] if not d.get("header")]
        sgn = 1
    i1 = lines.index(oi_is)
    big = max(leaves, key=lambda d: abs(h(d, n - 1)))
    others = " - ".join(f"{{{d['name']}}}" for d in leaves if d is not big)
    if sgn == 1:
        f = f"{{{rev_is['name']}}} - {{Rev:Operating income}}" + (f" - {others}" if others else "")
    else:
        f = f"{{Rev:Operating income}} - {{{rev_is['name']}}}" + (f" - {others}" if others else "")
    big["forecast"] = f
    big.pop("param", None)
    big["reason"] = ("balances to operating income on the Revenue sheet: revenue less operating income less the "
                     "other operating costs (rule 0.17a)")
    # typed subtotals: sum of the costs above them, or revenue less those costs
    for t in subs:
        if "sum" in t or "formula" in t or not t.get("history"):
            continue
        above = [d for d in leaves if span.index(d) < span.index(t)]
        if all(abs(h(t, i) - sum(h(d, i) for d in leaves)) <= tol(h(t, i)) for i in range(n)):
            f = " + ".join(f"{{{d['name']}}}" for d in leaves)
        elif above and all(abs(h(t, i) - (rv[i] - sgn * sum(h(d, i) for d in above))) <= tol(h(t, i))
                           for i in range(n)):
            op = " - " if sgn == 1 else " + "
            f = f"{{{rev_is['name']}}}" + "".join(f"{op}{{{d['name']}}}" for d in above)
        else:
            continue
        t["forecast"] = f
        t.pop("param", None)
        t["reason"] = "subtotal, as the statement shows it"
    if "forecast" not in oi_is and "sum" not in oi_is and "formula" not in oi_is:
        oi_is["forecast"] = "{Rev:Operating income}"
    # pretax income from operating income and the lines between them (each line's sign found from history)
    pre = next((d for d in lines if d.get("role") == "pretax_income"), None)
    if pre and pre.get("history") and "forecast" not in pre and "sum" not in pre and "formula" not in pre:
        j = lines.index(pre)
        mid = [d for d in lines[i1 + 1:j] if not d.get("header") and d.get("history") and "sum" not in d
               and "formula" not in d and not sub.search(d["name"])]
        if len(mid) <= 10:
            for signs in itertools.product((1, -1), repeat=len(mid)):
                if all(abs(oi[i] + sum(g * h(d, i) for g, d in zip(signs, mid)) - h(pre, i)) <= tol(h(pre, i))
                       for i in range(n)):
                    pre["forecast"] = f"{{{oi_is['name']}}}" + "".join(
                        f"{' + ' if g == 1 else ' - '}{{{d['name']}}}" for g, d in zip(signs, mid))
                    pre["reason"] = "operating income and the items between it and pretax income, as the statement shows"
                    break
            else:
                # v1.13: no combination ties (a line between them is missing from the pull). The closest one is
                # used and the remainder is its own line, held at the last reported amount.
                best = min(itertools.product((1, -1), repeat=len(mid)),
                           key=lambda sg: sum(abs(oi[i] + sum(g * h(d, i) for g, d in zip(sg, mid)) - h(pre, i))
                                              for i in range(n)))
                gap = [round(h(pre, i) - oi[i] - sum(g * h(d, i) for g, d in zip(best, mid)), 3) for i in range(n)]
                nm = "Items between operating and pretax income not shown separately"
                plug = {"name": nm, "history": gap, "history_source": pre.get("history_source", ""),
                        "forecast": "{param}",
                        "param": {"label": "Amount", "base": [gap[-1]] * len(model["company"]["forecast_years"]),
                                  "reason": (f"{gap[-1]:,.0f}: held at the last reported amount. Pretax income less "
                                             f"operating income and the lines the pull found (often interest "
                                             f"expense); name it from the 10-K (draft default; replace if it "
                                             f"matters)"), "source": pre.get("history_source", "")}}
                lines.insert(lines.index(pre), plug)
                pre["forecast"] = f"{{{oi_is['name']}}}" + "".join(
                    f"{' + ' if g == 1 else ' - '}{{{d['name']}}}" for g, d in zip(best, mid)) + f" + {{{nm}}}"
                pre["reason"] = "operating income and the items between it and pretax income, as the statement shows"
    return True


CAPEX = ("us-gaap:PaymentsToAcquirePropertyPlantAndEquipment", "us-gaap:PaymentsToAcquireProductiveAssets",
         "us-gaap:PaymentsForCapitalImprovements", "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment")
DEPR = ("us-gaap:Depreciation", "us-gaap:DepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
        "us-gaap:DepreciationDepletionAndAmortization", "us-gaap:DepreciationAndAmortization",
        "us-gaap:DepreciationAmortizationAndAccretionNet")


# v2.5.1 (Stryker and Delta, Dec 15 2026: two of three Stryker runs passed with an empty Schedules sheet, so
# forecast investing cash flow was zero and forecast EBITDA blank). Capital spending split over several lines (Delta:
# flight equipment and ground equipment) is added up when no single capex line is tagged.
CAPEX_PARTS = ("us-gaap:PaymentsForFlightEquipment", "us-gaap:PaymentsToAcquireOtherProductiveAssets",
               "us-gaap:PaymentsToAcquireOilAndGasPropertyAndEquipment", "us-gaap:PaymentsToAcquireOilAndGasProperty",
               "us-gaap:PaymentsToAcquireMachineryAndEquipment")
ACCUM_DEP = re.compile(r"accumulated depreciation|allowance for depreciation|less.{0,40}depreciation|"
                       r"AccumulatedDepreciation", re.I)
PPE_NAME = re.compile(r"property|pp&e|plant and equipment", re.I)


def capex_lines(cf):
    """The cash flow statement's capital spending: one tagged line, else the lines that add up to it."""
    cap = next((d for c in CAPEX for d in cf if d.get("concept") == c and d.get("history")), None)
    if cap:
        return [cap]
    return [d for d in cf if d.get("concept") in CAPEX_PARTS and d.get("history")
            and any(isinstance(v, (int, float)) and v for v in d["history"])]


def _ppe_face(bs):
    """(net line, gross component lines, accumulated depreciation line, sign). One net line with no forecast: the
    components list is empty. A face that shows gross property less accumulated depreciation (Stryker): the net line
    is a formula or a total, the components are the gross lines and sign is how the accumulated line enters the net
    (-1 when it is subtracted, +1 when it is carried as a negative amount)."""
    one = next((d for d in bs if PPE_NAME.search(d["name"]) and "forecast" not in d and "sum" not in d
                and "formula" not in d and d.get("history")), None)
    if one:
        return one, [], None, 0
    by = {d["name"]: d for d in bs}

    def leaves(d):
        if d is None:
            return [None]
        if d.get("sum"):
            return [x for n in d["sum"] for x in leaves(by.get(n))]
        return [d] if d.get("history") else [None]

    for d in bs:
        if not PPE_NAME.search(d["name"]):
            continue
        f = d.get("formula")
        if isinstance(f, str):
            mo = re.fullmatch(r"\{([^{}@]+)\} - \{([^{}@]+)\}", f.strip())
            if not mo:
                continue
            gross, acc, sign = leaves(by.get(mo.group(1))), by.get(mo.group(2)), -1
            last = next((v for v in reversed((acc or {}).get("history") or []) if isinstance(v, (int, float))), None)
            if last is None or last < 0 or (acc or {}).get("kind") != "liability":
                continue
        elif d.get("sum"):
            kids = [by.get(n) for n in d["sum"]]
            acc = next((k for k in kids if k and k.get("history")
                        and ACCUM_DEP.search(f"{k['name']} {k.get('concept') or ''}")), None)
            if not acc:
                continue
            last = next((v for v in reversed(acc["history"]) if isinstance(v, (int, float))), None)
            if last is None or last > 0 or acc.get("kind") != "asset":
                continue
            gross = [x for k in kids if k is not acc for x in leaves(k)]
            sign = 1
        else:
            continue
        if not gross or None in gross or not acc or not acc.get("history"):
            continue
        return d, gross, acc, sign
    return None, [], None, 0


def _ppe_schedule(model, q, q_end, q_src, q_mo, rev_is, nf):
    bs = model["balance_sheet"]["lines"]
    ppe, gross, acc, sign = _ppe_face(bs)
    cf = model["cash_flow_history"]["lines"]
    caps = capex_lines(cf)
    cap = caps[0] if caps else None
    dep = next((d for c in DEPR for d in cf if d.get("concept") == c and d.get("history")), None)
    if not ppe or not cap or not dep:
        return "PP&E: no schedule drafted (PP&E, capex or depreciation line not found); build it by hand"

    def _sum_abs(vals):
        nums = [abs(v) for v in vals if isinstance(v, (int, float))]
        return round(sum(nums), 3) if nums else None
    hist_cap = [_sum_abs(vs) for vs in zip(*[c["history"] for c in caps])]
    hist_dep = [abs(v) if isinstance(v, (int, float)) else None for v in dep["history"]]
    if any(v is None for v in hist_cap[-3:] + hist_dep[-3:]):
        return "PP&E: capex or depreciation history incomplete; build the schedule by hand"
    if gross:
        pp = []
        for i in range(len(acc["history"])):
            g = [x["history"][i] if i < len(x["history"]) else None for x in gross]
            a = acc["history"][i]
            ok = all(isinstance(v, (int, float)) for v in g) and isinstance(a, (int, float))
            pp.append(round(sum(g) + sign * a, 3) if ok else None)
        if any(v is None for v in pp[-4:]):
            return "PP&E: gross property or accumulated depreciation history incomplete; build the schedule by hand"
    else:
        pp = ppe["history"]
    rv = rev_is["history"]
    c_ratio = round(sum(a / b for a, b in zip(hist_cap[-3:], rv[-3:])) / 3, 4)
    d_rate = round(sum(hist_dep[i] / pp[i - 1] for i in range(len(pp) - 3, len(pp)) if pp[i - 1]) / 3, 4)
    c1, txt = c_ratio, ""
    if q:
        page = q["statements"].get("CF")
        from skeleton import q_values  # noqa: F401  (same module)
        vals, _ = q_values(page, q_end) if page else ({}, 0)
        if caps and all(c.get("concept") in vals for c in caps):
            a = sum(abs(vals[c["concept"]][0]) for c in caps)
            b = sum(abs(vals[c["concept"]][1]) for c in caps)
            full = a + (hist_cap[-1] - b)
            # revenue year 1 = growth line year 1 applied to last revenue
            rev1 = _year1_revenue(model) or rv[-1]
            c1 = round(full / rev1, 4)
            txt = (f"{q_mo}-month {q_end[:4]} capex {a:,.0f} vs {b:,.0f} a year earlier ({q_src}) plus last year's "
                   f"remaining {hist_cap[-1] - b:,.0f}")
    src = ", ".join(dict.fromkeys(x for c in caps for x in str(c.get("history_source", "")).split(", ") if x))
    h5 = sorted(a / b for a, b in list(zip(hist_cap, rv))[-5:] if a is not None and b)
    c_med = round(h5[len(h5) // 2] if len(h5) % 2 else (h5[len(h5) // 2 - 1] + h5[len(h5) // 2]) / 2, 4)
    glide = [round(c1 + (c_med - c1) * i / max(1, nf - 1), 4) for i in range(nf)]     # rule 0.21 (v1.7)
    lines = model["schedules"]["lines"]
    lines += [
        {"name": "PP&E schedule", "header": True},
        {"name": "Net PP&E", "bold": True, "history": list(pp), "history_source": ppe.get("history_source", ""),
         "forecast": "{prev} + {Capital expenditures} - {Depreciation}",
         "reason": "opening net PP&E plus capex less depreciation"},
        {"name": "Capital expenditures", "role": "capex", "history": hist_cap, "history_source": src,
         "forecast": "{Rev:Total revenue} * {param}",
         "param": {"label": "% of revenue", "history": "{Capital expenditures} / {Rev:Total revenue}",
                   "base": glide,
                   "reason": (f"{c1:.1%} in year 1" + (f": {txt}" if txt else "") + f"; then a straight glide to "
                              f"{c_med:.1%} in the final year, the 5-year median (draft default: set from guidance and the build-out plan; split by "
                              f"segment when one segment carries most of it)"),
                   "source": ", ".join(x for x in (src, q_src if txt else "") if x)}},
        {"name": "Depreciation", "role": "depreciation", "history": hist_dep,
         "history_source": dep.get("history_source", ""),
         "forecast": "{Net PP&E@prev} * {param}",
         "param": {"label": "Depreciation / opening net PP&E", "history": "{Depreciation} / {Net PP&E@prev}",
                   "base": [d_rate] * nf,
                   "reason": (f"{d_rate:.1%}: 3-year average of depreciation and amortization over opening net PP&E "
                              f"(draft default; replace if it matters)"),
                   "source": dep.get("history_source", "") or src}},
    ]
    if len(caps) > 1:
        lines[-2]["param"]["reason"] += "; capital spending is the cash flow statement's " + " plus ".join(
            c["name"] for c in caps)
    if not gross:
        ppe["forecast"] = "{Sch:Net PP&E}"
    else:
        # the reported face is kept: capital spending adds to the largest gross line, depreciation to the
        # accumulated depreciation line, and the net line stays the statement's own formula
        big = max(gross, key=lambda d: abs(next((v for v in reversed(d["history"]) if isinstance(v, (int, float))),
                                               0)))
        for d in gross:
            d.pop("param", None)
            d["cf_section"] = "investing"
            if d is big:
                d["forecast"] = "{prev} + {Sch:Capital expenditures}"
                d["cf_split"] = [["Capital expenditures", "investing", "-{Sch:Capital expenditures}"]]
                d["reason"] = "opening amount plus the schedule's capital expenditures"
            else:
                d["forecast"] = "{prev}"
                d["reason"] = f"held at the last reported amount; capital expenditures are added to {big['name']}"
        acc.pop("param", None)
        acc["forecast"] = "{prev} + {Sch:Depreciation}" if sign == -1 else "{prev} - {Sch:Depreciation}"
        acc["cf_split"] = [["Depreciation", "operating", "{Sch:Depreciation}"]]
        acc["reason"] = "opening accumulated depreciation plus the schedule's depreciation"
    return (f"PP&E: schedule drafted (capex {c1:.1%} of revenue in year 1, gliding to {c_med:.1%}; depreciation "
            f"{d_rate:.1%} of opening net PP&E" + ("; capital spending is " + " plus ".join(c["name"] for c in caps)
                                                  if len(caps) > 1 else "")
            + ("; the balance sheet's gross lines and accumulated depreciation roll forward with it" if gross else "")
            + "); capex is your call")


# v2.5.1 (Stryker, Dec 15 2026): when the cash flow statement adds back amortization of intangibles on its own
# line, the intangibles run off on the Schedules sheet as in the GD example: the 10-K's expected amortization for the
# next five years, then the same yearly run-off, never more than what is left. The balance sheet line falls by it and
# the Derived Cash Flow adds it back in operating activities; an income statement amortization line reads it.
AMORT = ("us-gaap:AmortizationOfIntangibleAssets", "us-gaap:AmortizationOfAcquiredIntangibleAssets",
         "us-gaap:AdjustmentForAmortization")
AMORT_NAME = re.compile(r"amortization of (acquired |purchased |other |identifiable |finite[- ]lived )?intangible", re.I)
EXPECTED = ("NextTwelveMonths", "YearTwo", "YearThree", "YearFour", "YearFive")
SCH_AMORT = "Amortization of intangible assets"


# v2.5.2 (Home Depot live, Dec 15): "Depreciation and amortization, excluding amortization of intangible assets"
# names amortization of intangibles only to leave it out. It was taken for the amortization line, so the schedule's
# amortization history copied depreciation (3,514 twice; the real figure was 607). A line that names depreciation
# or says "excluding" is never the amortization add-back, and the tagged concept wins over a name.
NOT_AMORT = re.compile(r"^\s*depreciation|\bdepreciation\b.*\bamortization\b|\bexclud|\bexcept\b|\bother than\b", re.I)


def is_amortization(d):
    """True for a line that is the amortization of intangibles itself (not a D&A total that names it)."""
    if d.get("concept") in AMORT[:2]:
        return True
    return bool(AMORT_NAME.search(d.get("name", ""))) and not NOT_AMORT.search(d.get("name", "")) \
        and d.get("concept") not in DA_TOTALS


DA_TOTALS = ("us-gaap:DepreciationDepletionAndAmortization", "us-gaap:DepreciationAndAmortization",
             "us-gaap:DepreciationAmortizationAndAccretionNet", "us-gaap:Depreciation")


def amortization_line(cf):
    """The cash flow statement's own add-back of amortization of intangibles, or None (tagged concept first)."""
    live = [d for d in cf if d.get("history") and not d.get("header") and not d.get("member")
            and any(isinstance(v, (int, float)) and v for v in d["history"][-3:])]
    return next((d for d in live if d.get("concept") in AMORT[:2]), None) \
        or next((d for d in live if is_amortization(d)), None)


def intangibles_line(bs):
    """The balance sheet's intangible assets other than goodwill that carry history, finite-lived first."""
    c = [d for d in bs if d.get("kind") == "asset" and d.get("history") and re.search(r"intangible", d["name"], re.I)
         and not re.search(r"goodwill", d["name"], re.I) and "sum" not in d and "formula" not in d]
    c.sort(key=lambda d: 0 if "FiniteLived" in str(d.get("concept")) else 1)
    return c[0] if c else None


def intangibles_schedule(model, facts, years, source):
    cf = (model.get("cash_flow_history") or {}).get("lines") or []
    bs = model["balance_sheet"]["lines"]
    am, it = amortization_line(cf), intangibles_line(bs)
    sch = model["schedules"]["lines"]
    if not am or not it or any(d.get("name") == SCH_AMORT for d in sch):
        return None
    if it.get("forecast") not in (None, "{prev}"):
        return None
    last_it = next((v for v in reversed(it["history"]) if isinstance(v, (int, float))), None)
    if not last_it or last_it <= 0:
        return None
    hist = [abs(v) if isinstance(v, (int, float)) else None for v in am["history"]]
    nf = len(model["company"]["forecast_years"])
    y = str(years[-1])
    tagged = [((facts.get(f"us-gaap:FiniteLivedIntangibleAssetsAmortizationExpense{k}") or {}).get(y) or {}).get("val")
              for k in EXPECTED]
    if all(isinstance(v, (int, float)) and v > 0 for v in tagged):
        base = [round(v / 1e6) for v in tagged]
        rate = (base[-1] / base[0]) ** (1 / (len(base) - 1)) if base[0] else 1.0
        rate = min(rate, 1.0)
        while len(base) < nf:
            base.append(round(base[-1] * rate))
        base = base[:nf]
        why = (f"{', '.join(f'{v:,.0f}' for v in base[:5])} for the next five years from the 10-K's expected "
               f"amortization of intangibles ({source})" + (f"; later years continue that run-off, "
                                                             f"{rate - 1:+.1%} a year" if nf > 5 else "")
               + ". Intangibles from future acquisitions are not added; add them if the model forecasts "
                 "acquisitions")
    else:
        lastv = next((v for v in reversed(hist) if isinstance(v, (int, float))), 0)
        base = [round(lastv)] * nf
        why = (f"{lastv:,.0f}: last year's amortization held; the 10-K's expected amortization schedule was not "
               f"tagged (draft default: take the five-year schedule from the intangibles note)")
    sch += [
        {"name": "Intangibles header", "label": "Intangible assets", "header": True, "blank_before": True},
        {"name": SCH_AMORT, "history": hist, "history_source": am.get("history_source", ""),
         "forecast": f"MIN({{param}}, {{BS:{it['name']}@prev}})",
         "param": {"label": "Expected amortization", "format": "num", "base": base, "reason": why,
                   "source": source or am.get("history_source", "")}},
    ]
    it["forecast"] = f"{{prev}} - {{Sch:{SCH_AMORT}}}"
    it["cf_section"] = "investing"
    it["cf_split"] = [[SCH_AMORT, "operating", f"{{Sch:{SCH_AMORT}}}"]]
    it["reason"] = "opening intangibles less the schedule's amortization"
    it.pop("param", None)
    for d in model["income_statement"]["lines"]:
        if d.get("history") and is_amortization(d) and not d.get("member") \
                and "sum" not in d and "formula" not in d:
            d["forecast"] = f"{{Sch:{SCH_AMORT}}}"
            d.pop("param", None)
            d["reason"] = "the schedule's amortization of intangibles"
    return (f"intangibles: amortization schedule drafted ({base[0]:,.0f} in year 1"
            f"{', from the 10-K expected amortization' if 'expected amortization of' in why else ', last year held'})"
            f"; {it['name']} falls by it and the Derived Cash Flow adds it back")


# v2.3 (Adobe and Deere live, Dec 14): the cash flow statement's depreciation line often also carries amortization
# of acquired intangibles, of capitalized contract costs and the depreciation of equipment leased to customers, none
# of which capital spending replaces. The earnings quality scan compares capital spending with property depreciation,
# so the draft records it beside the line. Report only: the model's own depreciation line is not changed.
PROPERTY_DEP = ("us-gaap:DepreciationDepletionAndAmortizationPropertyPlantAndEquipment",)
AGGREGATE_DA = ("us-gaap:DepreciationDepletionAndAmortization", "us-gaap:DepreciationAndAmortization",
                "us-gaap:DepreciationAmortizationAndAccretionNet", "us-gaap:Depreciation")
NOT_PROPERTY = (("us-gaap:AmortizationOfIntangibleAssets", "amortization of acquired intangibles"),
                ("us-gaap:CapitalizedContractCostAmortization", "amortization of capitalized contract costs"),
                ("us-gaap:OperatingLeasesIncomeStatementDepreciationExpenseOnPropertySubjectToOrHeldForLease",
                 "depreciation of equipment leased to customers"))


def property_depreciation(model, facts, years, source):
    """Property depreciation for each history year: the depreciation line less the amounts inside it that are not
    the wear of the company's own property (tagged separately in the 10-K's XBRL facts). Written to the schedule's
    depreciation line as `property_depreciation`; None when the line is already property depreciation or the facts
    split nothing out."""
    sch = (model.get("schedules") or {}).get("lines") or []
    dep = next((d for d in sch if d.get("role") == "depreciation" and d.get("history")), None)
    if not dep:
        return None
    absv = lambda h: [abs(v) if isinstance(v, (int, float)) else None for v in (h or [])]      # noqa: E731
    hist = absv(dep["history"])
    cf = (model.get("cash_flow_history") or {}).get("lines") or []
    src = next((d for d in cf if d.get("concept") and absv(d.get("history")) == hist), None)
    if not src or src["concept"] in PROPERTY_DEP or src["concept"] not in AGGREGATE_DA:
        return None
    own = {d.get("concept") for d in cf}
    parts = NOT_PROPERTY[2:] if src["concept"] == "us-gaap:Depreciation" else NOT_PROPERTY
    parts = [(c, w) for c, w in parts if c not in own]       # its own cash-flow line: not inside this figure
    have = [(c, w) for c, w in parts if any((facts.get(c) or {}).get(str(y)) for y in years[-3:])]
    if not have:
        return None
    out = []
    for y, v in zip(years, hist):
        vals = [(facts.get(c) or {}).get(str(y), {}).get("val") for c, _ in have]
        if v is None or not all(isinstance(x, (int, float)) for x in vals):
            out.append(None)
            continue
        out.append(round(v - sum(abs(x) for x in vals) / 1e6, 3))
    if any(x is None or x <= 0 for x in out[-3:]):
        return None
    words = [w for _, w in have]
    dep["property_depreciation"] = {
        "history": out, "of": hist,
        "basis": f"{src['name']} less " + (", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1
                                          else words[0]) + " (XBRL facts of the 10-Ks)",
        "source": source}
    return (f"depreciation: property depreciation recorded beside the line for the earnings quality scan "
            f"({out[-1]:,.0f} of {hist[-1]:,.0f} in the last year; the rest is {', '.join(words)}); report only")


def _excess_depreciation(model, nf, threshold=0.05):
    """Capital-heavy companies (depreciation above ~5% of revenue): segment margins as reported already carry the
    depreciation of the last year; this line charges operating income with depreciation above that rate, so a
    build-out (capex above its history) costs operating income as the assets depreciate. Replaces the hand-built
    EBITDA structure (speed, Dec 2026: the AMZN v1.4 run spent 13 of 22 minutes building it)."""
    rev = model["revenue"]["lines"]
    sch = model["schedules"]["lines"]
    dep = next((d for d in sch if d.get("role") == "depreciation"), None)
    tot = next((d for d in rev if d.get("role") == "total_revenue"), None)
    oi = next((d for d in rev if d.get("name") == "Operating income"), None)
    if not dep or not tot or not oi or not dep.get("history"):
        return None
    rv = model["revenue"]["lines"]
    rev_hist = next((d.get("reported") or d.get("history") for d in rv if d.get("role") == "total_revenue"), None)
    if not rev_hist:
        rev_hist = next((d["history"] for d in model["income_statement"]["lines"] if d.get("role") == "revenue"), None)
    pairs = [(a, b) for a, b in zip(dep["history"], rev_hist or []) if isinstance(a, (int, float)) and b]
    if len(pairs) < 3:
        return None
    ratios = [a / b for a, b in pairs]
    if max(ratios[-3:]) <= threshold:
        return None
    # v1.13 (CRM, Dec 8 2026): a 'depreciation and amortization' line that is mostly amortization of acquired
    # intangibles is not plant depreciation, and the build-out rule must not fire on it. Plant depreciation runs
    # at 5-25% of opening net PP&E; above 40% the line carries amortization.
    ppe = next((d for d in sch if d.get("name") == "Net PP&E"), None)
    if ppe and ppe.get("history"):
        ph, dh = ppe["history"], dep["history"]
        rr = [dh[i] / ph[i - 1] for i in range(max(1, len(dh) - 3), len(dh))
              if isinstance(dh[i], (int, float)) and isinstance(ph[i - 1], (int, float)) and ph[i - 1] > 0]
        if rr and sum(rr) / len(rr) > 0.40:
            return (f"depreciation: the cash flow line is {sum(rr) / len(rr):.0%} of opening net PP&E a year, so it "
                    f"holds amortization of intangibles as well as plant depreciation. The build-out charge was not "
                    f"added. Split the two from the 10-K note (plant depreciation on the PP&E schedule, amortization "
                    f"as its own line) before relying on the schedule")
    last = round(ratios[-1], 4)
    years = model["company"]["history_years"]
    name = "Depreciation above the margin rate"
    ln = {"name": name, "role": "excess_depreciation", "history": [0.0] * len(years),
          "history_source": dep.get("history_source", ""),
          "forecast": f"-({{Sch:{dep['name']}}} - {{{tot['name']}}} * {{param}})",
          "param": {"label": "Depreciation in the margins (% of revenue)", "base": [last] * nf,
                    "history": f"{{Sch:{dep['name']}}} / {{{tot['name']}}}",
                    "reason": (f"{last:.1%}: last year's depreciation over revenue, which the reported operating "
                               f"margins already carry; depreciation above it (a capex build-out) lowers operating income. "
                               f"History is 0 because the margins include it (rule 0.17b)"),
                    "source": dep.get("history_source", "")}}
    if "sum" in oi:
        oi["sum"] = list(oi["sum"]) + [name]
        rev.insert(rev.index(oi), ln)
        oi.setdefault("blank_before", True)
    elif "param" not in oi and "forecast" in oi:
        # segments on restated years only: operating income has typed history and a forecast that adds its parts
        oi["forecast"] = oi["forecast"] + " + {%s}" % name
        rev.insert(rev.index(oi), ln)
    else:
        # one total margin line: split it into the margin line and the charge, summed into Operating income
        base = dict(oi)
        base["name"] = "Operating income before excess depreciation"
        base.pop("bold", None)
        base.pop("reported", None)
        base.pop("reported_source", None)
        base["param"] = dict(base["param"])
        base["param"]["history"] = base["param"]["history"].replace("{Operating income}",
                                                                    "{Operating income before excess depreciation}")
        new_oi = {"name": "Operating income", "sum": [base["name"], name], "bold": True,
                  "reported": list(oi.get("history") or []), "reported_source": oi.get("history_source", "")}
        i = rev.index(oi)
        rev[i:i + 1] = [base, ln, new_oi]
    return (f"operating income: depreciation is {max(ratios[-3:]):.1%} of revenue, so the draft charges depreciation "
            f"above {last:.1%} of revenue (last year's rate, inside the margins) to operating income "
            f"(`{name}`); keep it, the margins stay on operating income")


def _year1_revenue(model):
    """Year-1 total revenue implied by the drafted revenue lines (segments or one total)."""
    tot = 0.0
    found = False
    for ln in model["revenue"]["lines"]:
        p = ln.get("param")
        if p and ln.get("forecast") == "{prev} * (1 + {param})" and ln.get("history"):
            tot += ln["history"][-1] * (1 + p["base"][0])
            found = True
    return tot if found else None


INTEREST = ("us-gaap:InterestExpense", "us-gaap:InterestExpenseNonoperating", "us-gaap:InterestExpenseDebt",
            "us-gaap:InterestAndDebtExpense")


def _interest(model, q_is, q_mo, q_end, q_src, nf):
    """Interest expense = rate x average debt (the debt lines flagged on the balance sheet), year 1 from the 10-Q."""
    is_lines, bs = model["income_statement"]["lines"], model["balance_sheet"]["lines"]
    ie = next((d for c in INTEREST for d in is_lines if d.get("concept") == c and d.get("history")), None)
    if ie is None:
        ie = next((d for d in is_lines if re.search(r"^interest expense", d["name"], re.I) and d.get("history")
                   and "sum" not in d and "formula" not in d), None)
    debt = [d for d in bs if d.get("debt") and d.get("history") and d.get("role") != "credit_line"]
    if ie is None and debt and not any(re.search(r"interest", d["name"], re.I) and not d.get("header")
                                       for d in is_lines):
        return _added_interest(model, debt, nf)
    if not ie or not debt or DRAFT not in str((ie.get("param") or {}).get("reason", "")):
        return None
    n = len(ie["history"])
    tot = [sum((d["history"][i] or 0) for d in debt) for i in range(n)]
    last = ie["history"][-1] or 0
    sign = -1 if last < 0 else 1
    rates = [abs(ie["history"][i] or 0) / ((tot[i] + tot[i - 1]) / 2) for i in range(max(1, n - 3), n)
             if tot[i] + tot[i - 1] > 0]
    if not rates:
        return None
    r = round(sum(rates) / len(rates), 4)
    r1, txt = r, ""
    c = ie.get("concept")
    if c in q_is:
        a, b = _signed(q_is[c], last, ie["history"])
        y1 = abs(a + (last - b))
        # year-1 average debt: last year-end and the quarter-end balance (held to year end)
        d1 = sum(((d.get("param") or {}).get("base", [0])[0] if d.get("forecast") == "{prev} + {param}" else 0)
                 for d in debt) + tot[-1]
        if tot[-1] + d1 > 0:
            r1 = round(y1 / ((tot[-1] + d1) / 2), 4)
            txt = f"year 1 {r1:.2%}: {q_mo}-month {q_end[:4]} interest from the 10-Q ({q_src}) plus last year's remaining months; "
    avg = " + ".join(f"({{BS:{d['name']}@prev}} + {{BS:{d['name']}}}) / 2" for d in debt)
    ie["forecast"] = f"{'-' if sign < 0 else ''}({avg}) * {{param}}"
    ie["param"] = {"label": "Rate on average debt", "format": "pct2", "base": [r1] + [r] * (nf - 1),
                   "history": f"{'-' if sign < 0 else ''}{{{ie['name']}}} / (({' + '.join('{BS:' + d['name'] + '@prev}' for d in debt)}"
                              f" + {' + '.join('{BS:' + d['name'] + '}' for d in debt)}) / 2)",
                   "reason": (txt + f"{r:.2%} after, the 3-year average rate on average debt (draft default: set from "
                              f"the debt note's coupons and new issues)"),
                   "source": ", ".join(x for x in (ie.get("history_source"), q_src if txt else "") if x)}
    return f"interest expense: rate on average debt ({r1:.2%} in year 1, {r:.2%} after)"


def _added_interest(model, debt, nf):
    """v1.13 (CRM, Dec 8 2026): an income statement with no interest line (it sits inside 'other') had nowhere to
    put the interest when the forecast added debt: debt tripled to $39B at no cost. This line charges a rate on
    debt above the last reported balance; it is zero while debt is flat, so reported history is untouched."""
    is_lines = model["income_statement"]["lines"]
    pre = next((d for d in is_lines if d.get("role") == "pretax_income"), None)
    if not pre or not ("sum" in pre or "formula" in pre):
        return None
    d0 = sum((d["history"][-1] or 0) for d in debt)
    rf = (model.get("cost_of_equity") or {}).get("risk_free_rate") or 0.045
    rate = round(rf + 0.01, 4)
    last = str(model["company"]["history_years"][-1])
    name = "Interest on debt added after " + last
    # v1.15 (CRM live): the last reported debt was typed into the formula (the checker's "No numbers hidden in
    # formulas" failed on the draft's own line) and the zero history had no source. The balance now sits on a
    # Schedules line that reads the balance sheet and stays at the last reported year-end.
    base = "Debt at the " + last + " year-end"
    sch = model["schedules"]["lines"]
    if not any(d.get("name") == base for d in sch):
        sch.append({"name": base, "history_formula": " + ".join(f"{{BS:{d['name']}}}" for d in debt),
                    "forecast": "{prev}"})
    avg = " + ".join(f"({{BS:{d['name']}@prev}} + {{BS:{d['name']}}}) / 2" for d in debt)
    ln = {"name": name, "history_formula": "0",
          "forecast": f"-MAX(0, ({avg}) - {{Sch:{base}}}) * {{param}}",
          "param": {"label": "Rate on added debt", "format": "pct2", "base": [rate] * nf,
                    "reason": (f"{rate:.2%}: the risk-free rate plus 1 point, charged on average debt above the last "
                               f"reported {d0:,.0f}; zero while debt is flat. Interest on the debt the company "
                               f"already has is NOT missing: this income statement reports it inside another line "
                               f"(other income or expense), whose forecast carries it. Keep this line; do not "
                               f"rebuild interest on total debt, which would charge the existing debt twice "
                               f"(draft default: set the rate from the coupons of the new notes)"),
                    "source": (model.get("cost_of_equity") or {}).get("risk_free_source", "")}}
    is_lines.insert(is_lines.index(pre), ln)
    if "sum" in pre:
        pre["sum"] = list(pre["sum"]) + [name]
    else:
        pre["formula"] = f"{pre['formula']} + {{{name}}}"
    return (f"interest: the income statement has no interest expense line, so `{name}` was added (zero unless the "
            f"forecast adds debt; {rate:.2%} on the added average balance)")


STAKE = re.compile(r"investment in |investments? in |convertible notes?|non-?marketable|equity investments?|"
                   r"equity securities|equity method|strategic investments?|equity warrants?|privately held", re.I)
STAKE_VALUE = re.compile(r"fair value|carrying (value|amount)|investments?$|convertible notes?|balance|"
                         r"equity securities|estimated fair", re.I)
STAKE_TITLE = re.compile(r"equity investments?|equity method|strategic investments?|non-?marketable", re.I)
STAKE_SKIP = re.compile(r"debt securities|bonds?\b|treasur|available-for-sale|unrealized loss position|"
                        r"\blevel [123]\b|balance sheet location|recurring basis|pension|plan assets|"
                        r"derivative|hedg", re.I)
STAKE_NOT = re.compile(r"gain|loss|income|purchase|proceed|payment|impairment|percent|%|rate|number|shares|"
                       r"dividend|sales of|maturit|unrealized|upward|downward|cost\b", re.I)


def stake_candidates(notes, total_assets, top=8):
    """v1.13 (AMZN's Anthropic stake, Dec 7-8 2026): two runs valued the same stake differently because each found
    it by reading. This lists, from the newest filing's notes, every balance that looks like a stake outside the
    operations (an investment in a named company, convertible notes, non-marketable or equity-method investments),
    with the figure and the page it sits on. Whether a stake is added to value stays Claude's call each run (the
    three tests of rule 0.22); the list only fixes the figure and the quote both runs start from."""
    keys = sorted(notes, key=lambda k: (k.split()[-1] if k.startswith("10-Q") else "0000", k), reverse=True)
    newest = next((k for k in keys if k.startswith("10-Q")), None) or next(
        (k for k in sorted(notes, reverse=True) if k.startswith("10-K")), None)
    if not newest:
        return []
    md = notes[newest]
    urls = dict(re.findall(r"\n### (.+?)\n(https?://\S+)", "\n" + md))
    out, seen = [], set()
    floor = 0.01 * abs(total_assets) if total_assets else 0
    for title, _, cols, rows in tables(md):
        for member, label, vals in rows:
            text = f"{member or ''} | {label}"
            if not (STAKE.search(text) or STAKE_TITLE.search(title)) or not STAKE_VALUE.search(label) \
                    or STAKE_NOT.search(label) or STAKE_SKIP.search(text + " " + title):
                continue
            v = next((x for x in vals if x is not None), None)
            if v is None or abs(v) < max(floor, 1) or (round(v), label) in seen:
                continue
            seen.add((round(v), label))
            name = (f"{member}: {label}" if member else label)
            out.append({"name": name[:120], "value_musd": round(v, 1), "filing": newest,
                        "quote": f"{title}: {name} = {v:,.1f} ({cols[0] if cols else ''})",
                        "url": urls.get(title, "")})
    out.sort(key=lambda d: -abs(d["value_musd"]))
    return out[:top]


def _credit_line(model, nf):
    """A credit line that draws only when cash would fall below the minimum, so a bear case funds itself instead of
    showing negative cash. It carries no interest (it would make the workbook circular); the reason says so."""
    bs = model["balance_sheet"]["lines"]
    tl = next((d for d in bs if isinstance(d.get("sum"), list) and re.match(r"total liabilities$", d["name"].strip(),
                                                                             re.I)), None)
    if tl is None:
        tl = next((d for d in bs if isinstance(d.get("sum"), list) and re.match(r"total current liabilities",
                                                                                d["name"].strip(), re.I)), None)
    if tl is None:
        return "credit line: no total liabilities line to add it to; scenarios may show negative cash"
    n = len(model["company"]["history_years"])
    name = "Credit line (draws only if cash would fall below the minimum)"
    line = {"name": name, "kind": "liability", "debt": True, "role": "credit_line", "history": [0.0] * n,
            "history_source": "model line: no balance in history",
            "forecast": "MAX(0, {prev} + {param} - {CF:Opening cash} - {CF:Net cash flow before the credit line})",
            "param": {"label": "Minimum cash", "format": "num", "base": [0.0] * nf,
                      "reason": ("0: the line draws only when cash would turn negative (a bear-case funding need), "
                                 "and repays when cash allows; no interest on it, to keep the workbook free of "
                                 "circular references (draft default; set a minimum cash level if the company "
                                 "states one)"),
                      "source": "model mechanics"}}
    bs.insert(bs.index(tl), line)
    tl["sum"].append(name)
    return "credit line: added; it borrows only when a scenario would run out of cash"
