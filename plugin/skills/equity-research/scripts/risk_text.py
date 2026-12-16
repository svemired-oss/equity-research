"""The risk sections of a 10-K, as text a run can read (v2.1).

    python scripts/risk_text.py FILING.htm OUT.md [--name "Company"] [--fy 2025] [--url URL]

pull_data.py and ingest_10k.py call sections() on the latest 10-K's main document and write `risk_10-K_FY<year>.md`
beside the notes files: Item 1A (risk factors) as a numbered list of its captions followed by the full text, Item 7A
(market risk) and Item 3 (legal proceedings). When Item 7A or Item 3 only points elsewhere in the filing ("see
Market Risk in Item 7", "see Note M"), the part it points to is found by its heading and added.

The run writes the model's `risk:` section from this file (SKILL.md step 5). Nothing here reaches a number of the
model. Standard library only.
"""
import html.parser
import re
import sys

BLOCK = {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "br", "hr", "title",
         "section", "article", "blockquote", "dd", "dt", "pre"}
VOID = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "track", "wbr"}
SKIP = {"script", "style", "head", "ix:header"}
EMPH_TAGS = {"b", "strong", "i", "em", "u"}
EMPH_STYLE = re.compile(r"font-weight\s*:\s*(bold|[6-9]00)|font-style\s*:\s*italic|text-decoration[^;]*:\s*underline",
                        re.I)
PLAIN_STYLE = re.compile(r"font-weight\s*:\s*(normal|[1-5]00)", re.I)
HIDDEN = re.compile(r"display\s*:\s*none", re.I)
ITEM = re.compile(r"^\s*item\s*(1a|1b|1c|1|2|3|4|5|6|7a|7|8|9a|9b|9c|9|10|11|12|13|14|15|16)\b\s*[.:\-\u2013\u2014]?"
                  r"\s*(.*)$", re.I)
PART = re.compile(r"^\s*part\s+(i{1,3}|iv)\b\s*[.:\-\u2013\u2014]?\s*$", re.I)
ORDER = ["1", "1a", "1b", "1c", "2", "3", "4", "5", "6", "7", "7a", "8", "9", "9a", "9b", "9c", "10", "11", "12",
         "13", "14", "15", "16"]
WANT = (("1a", "Item 1A. Risk factors"), ("7a", "Item 7A. Quantitative and qualitative disclosures about market "
                                                 "risk"), ("3", "Item 3. Legal proceedings"))
CAPTION_MIN, CAPTION_MAX = 25, 900
LEAD_MIN = 4              # "Competition." set in italic at the start of a paragraph is a caption too
SHORT_CAPTION = 60        # a caption shorter than this is listed with the first sentence of its text
RUNNING_HEAD = 6          # a short line repeated this often is a page header or footer
REJOIN_MIN = 100          # a line at least this long that stops mid-sentence was cut by a page break
STOP_1A = re.compile(r"^(item\s+\d|part\s+[iv]+\b|unresolved\s+staff|cybersecurity|properties\b|legal\s+proceedings|"
                     r"mine\s+safety|market\s+for\s+(the\s+)?registrant|management.s\s+discussion|quantitative\s+and\s+"
                     r"qualitative|financial\s+statements\s+and|(information\s+about\s+(our\s+)?)?executive\s+officers|"
                     r"selected\s+financial|controls\s+and\s+procedures)", re.I)
POINTER_MAX = 1500        # an Item 7A or Item 3 shorter than this is likely a pointer to another part of the filing
ELSEWHERE_MAX = 14000     # characters taken from the part it points to
FULL_MAX = 400000         # characters of Item 1A kept in full (the longest filings run to about 250,000)


class _Reader(html.parser.HTMLParser):
    """Paragraphs of a filing, each with the share of its characters set in bold, italic or underline."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []                 # (tag, hidden, emphasis: True, False or None for inherit)
        self.paras = []                 # (text, emphasised share)
        self.buf = []                   # (text, emphasised)

    def _state(self):
        hidden = any(h for _, h, _ in self.stack)
        emph = False
        for _, _, e in self.stack:
            if e is not None:
                emph = e
        return hidden, emph

    def flush(self):
        text = _clean("".join(t for t, _ in self.buf))
        if text:
            total = sum(len(t.strip()) for t, _ in self.buf)
            emph = sum(len(t.strip()) for t, e in self.buf if e)
            lead = []                   # the words set in bold or italic at the start of the paragraph
            for t, e in self.buf:
                if not t.strip():
                    lead.append(t)
                elif e:
                    lead.append(t)
                else:
                    break
            self.paras.append((text, emph / total if total else 0.0, _clean("".join(lead))))
        self.buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        style = a.get("style") or ""
        if tag in BLOCK:
            self.flush()
        if tag in ("td", "th"):
            self.buf.append(("  ", False))
        if tag in VOID:
            return
        emph = None
        if tag in EMPH_TAGS or EMPH_STYLE.search(style):
            emph = True
        elif PLAIN_STYLE.search(style) and not re.search(r"font-style\s*:\s*italic", style, re.I):
            emph = False
        self.stack.append((tag, tag in SKIP or bool(HIDDEN.search(style)), emph))

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in BLOCK:
            self.flush()

    def handle_data(self, data):
        hidden, emph = self._state()
        if not hidden and data:
            self.buf.append((data.replace("\n", " "), emph))


def _clean(text):
    return re.sub("[ \\t\\r\\f\\v\u00a0\u200b]+", " ", text).strip()


def _page_key(text):
    """A short line with its page number taken off ("Apple Inc. | 2026 Form 10-K | 30"), to spot the lines every
    page repeats. None for a line that cannot be one."""
    if len(text) > 130 or _heading(text):
        return None
    mo = re.fullmatch(r"(\D.*?\D)[\s|]+\d{1,3}", text) or re.fullmatch(r"\d{1,3}[\s|]+(\D.*)", text)
    if mo and len(mo.group(1)) >= 12 and len(mo.group(1).split()) >= 3:
        return "#" + mo.group(1).strip(" |").lower()
    words = text.split()
    if re.search(r"table of contents|form 10-k|annual report", text, re.I) and len(text) <= 80:
        return text.lower()
    if len(words) >= 3 and text.upper() == text and re.search("[A-Z]{3}", text):
        return text.lower()
    return None


def _running_heads(texts):
    seen = {}
    for t in texts:
        k = _page_key(t)
        if k:
            seen[k] = seen.get(k, 0) + 1
    return {k for k, n in seen.items() if n >= RUNNING_HEAD}


def paragraphs(html_text):
    """[(text, emphasised share, leading emphasised words)], page numbers dropped and a paragraph that a page
    break cut in two put back together."""
    r = _Reader()
    r.feed(html_text)
    r.close()
    r.flush()
    heads = _running_heads([t for t, _, _ in r.paras])
    out = []
    for t, share, lead in r.paras:
        if re.fullmatch(r"\d{1,3}", t) or re.fullmatch(r"(table of contents|index)", t, re.I) \
                or _page_key(t) in heads:
            continue                                         # page numbers and running heads
        if out and t[0].islower() and not out[-1][0].rstrip().endswith((".", "?", "!", ":", ";")) \
                and len(out[-1][0]) > REJOIN_MIN and out[-1][2] != out[-1][0]:
            pt, ps, pl = out[-1]
            out[-1] = (pt + " " + t, ps, pl)
            continue
        out.append((t, share, lead))
    return out


def _heading(text):
    """The item a short paragraph heads ('1a', '7', ...), 'part' for a PART line, else None."""
    if len(text) > 220:
        return None
    if PART.match(text):
        return "part"
    mo = ITEM.match(text)
    if not mo:
        return None
    rest = mo.group(2).strip()
    # "Item 1A of this report describes..." is prose, not a heading: a heading's words start with a capital
    if rest and not (rest[0].isupper() or rest[0] in "(\u2014\u2013-"):
        return None
    return mo.group(1).lower()


def _section(paras, item):
    """The longest run of paragraphs under a heading of this item (the table of contents gives empty runs)."""
    heads = [(i, _heading(p[0])) for i, p in enumerate(paras)]
    heads = [(i, h) for i, h in heads if h]
    best = (0, None, None)
    for n, (i, h) in enumerate(heads):
        if h != item:
            continue
        end = len(paras)
        for j, h2 in heads[n + 1:]:
            if h2 == "part" or (h2 != item and h2 in ORDER):
                end = j
                break
        size = sum(len(p[0]) for p in paras[i + 1:end])
        if size > best[0]:
            best = (size, i + 1, end)
    return (best[1], best[2]) if best[1] is not None else None


def _is_heading(text, share):
    return share >= 0.85 and len(text) <= 160 and not text.rstrip().endswith((".", ";", ","))


NUMBERED = (r"note\s+\d+\s*[.:)]?", r"\d+\s*[.)]", r"[A-Za-z]\s*[.)]", r"\([a-z0-9]+\)")


def _level(text):
    """How a heading is numbered or set ("Note 7.", "7.", "M.", "(a)", all capitals), to tell where its part ends."""
    for n, pat in enumerate(NUMBERED):
        if re.match(pat + r"\s", text, re.I):
            return n
    if text.upper() == text and re.search("[A-Z]{3}", text):
        return "caps"
    return None


def _ends(level, text):
    """Does a heading reading `text` end the part that a heading of `level` opened?"""
    other = _level(text)
    if level is None:
        return other is not None                 # a plain sub-heading's part ends at any numbered or capital one
    if level == "caps":
        return other == "caps" or (other is not None and text.upper() == text)
    return other == level


def _elsewhere(paras, pattern, skip, limit=ELSEWHERE_MAX):
    """Paragraphs under an emphasised heading that matches `pattern`, outside the range `skip`: the part of the
    filing an item points to. The longest such part, cut at the next heading of the same weight."""
    best = []
    for i, (t, share, _) in enumerate(paras):
        if skip and skip[0] - 1 <= i < skip[1]:
            continue
        if not (_is_heading(t, share) and re.search(pattern, t, re.I)) or _heading(t):
            continue
        got, size = [], 0
        level = _level(t)
        for t2, s2, _ in paras[i + 1:]:
            if _heading(t2) or (_is_heading(t2, s2) and len(got) >= 1 and not re.search(pattern, t2, re.I)
                                and len(t2) < 120 and _ends(level, t2)):
                break
            got.append(t2)
            size += len(t2)
            if size > limit:
                break
        if size > sum(len(x) for x in best[1:]) and size > 300:
            best = [t] + got
    return best


def _risk_factors(paras, skip):
    """(start, end) of the part headed "Risk Factors" when Item 1A itself only gives a page (an annual report
    filed as the 10-K, with a cross-reference index): the longest such part, up to the next 10-K section."""
    best = None
    for i, (t, share, _) in enumerate(paras):
        if skip and skip[0] - 1 <= i < skip[1]:
            continue
        if not (_is_heading(t, share) and re.fullmatch(r"risk\s+factors\.?", t, re.I)):
            continue
        end, size = len(paras), 0
        for j in range(i + 1, len(paras)):
            t2, s2, _ = paras[j]
            if _heading(t2) or (_is_heading(t2, s2) and STOP_1A.match(t2)):
                end = j
                break
            size += len(t2)
            if size > FULL_MAX:
                end = j
                break
        if size > 5000 and (best is None or size >= best[0]):
            best = (size, i + 1, end)                        # ">=": of two headings over one part, the later
    return (best[1], best[2]) if best else None


def sections(html_text):
    """{"1a": {"paras": [(text, kind)], "captions": n}, "7a": {...}, "3": {...}, "notes": [...]}; kind is
    "caption", "group" or "text". A missing item has no entry."""
    paras = paragraphs(html_text)
    out, notes = {}, []
    spans = {}
    for item, _ in WANT:
        span = _section(paras, item)
        if item == "1a" and (not span or sum(len(p[0]) for p in paras[span[0]:span[1]]) < POINTER_MAX):
            found = _risk_factors(paras, span)
            if found:
                notes.append("Item 1A itself only gives a page, so the part of the filing headed \"Risk Factors\" "
                             "is read as Item 1A")
                span = found
        if not span:
            notes.append(f"Item {item.upper()} was not found by its heading")
            continue
        spans[item] = span
        rows = []
        for t, share, lead in paras[span[0]:span[1]]:
            kind = "text"
            if item == "1a" and share >= 0.85:
                if CAPTION_MIN <= len(t) <= CAPTION_MAX and (t.rstrip().endswith((".", ":", "?", "!")) or len(t) > 80):
                    kind = "caption"
                elif len(t) <= 160:
                    kind = "group"
            elif item == "1a" and LEAD_MIN <= len(lead) <= CAPTION_MAX and len(lead) < len(t) \
                    and lead.rstrip().endswith((".", ":", "?", "!")):
                # a caption run into its paragraph: the bold or italic sentence the paragraph opens with
                rows.append((lead, "caption"))
                t = t[len(lead):].strip()
            rows.append((t, kind))
        out[item] = {"paras": rows, "captions": sum(1 for _, k in rows if k == "caption"),
                     "chars": sum(len(t) for t, _ in rows)}
    one_a = out.get("1a")
    if one_a and one_a["captions"] < 5:
        # no captions could be told from the formatting: list the first sentence of each paragraph instead
        rows = []
        for t, _ in one_a["paras"]:
            rows.append((t, "caption" if len(t) > 200 else "text"))
        one_a.update(paras=rows, captions=sum(1 for _, k in rows if k == "caption"), first_sentences=True)
        notes.append("Item 1A: captions could not be told from the formatting; each paragraph is numbered and "
                     "listed by its first sentence")
    for item, pattern, what in (("7a", r"market\s+risk", "market risk"),
                                ("3", r"legal\s+(proceedings|matters)|litigation|contingenc", "legal matters")):
        if item in out and out[item]["chars"] < POINTER_MAX:
            more = _elsewhere(paras, pattern, spans.get(item))
            if more:
                out[item]["elsewhere"] = more
                notes.append(f"Item {item.upper()} is short, so the part of the filing headed \"{more[0][:80]}\" "
                             f"is added below it")
    out["notes"] = notes
    return out


def first_sentence(text, limit=260):
    mo = re.match("(.{40,}?[a-z0-9)\u201d\"][.?!])(\\s+[A-Z\u201c\"(]|\\s*$)", text)
    s = mo.group(1) if mo else text
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + " ..."


def markdown(sec, name="", fy="", url=""):
    """The risk file. Returns (text, facts) where facts = {"captions": n, "top_lines": lines down to the full text}."""
    L = [f"# {name} 10-K FY{fy}: risk sections (Item 1A, Item 7A, Item 3)".replace("  ", " "), "",
         f"Source: {url}" if url else "Source: the 10-K's main document.",
         "Cite a risk by its number here, for example `where: \"Item 1A, risk 12\"`, with the 10-K's source id.",
         "These sections feed the `risk:` block of decisions.yaml. They change no number of the model.", ""]
    for n in sec.get("notes") or []:
        L.append(f"Note: {n}.")
    if sec.get("notes"):
        L.append("")
    one_a = sec.get("1a")
    numbered = []
    if one_a:
        L += [f"## Item 1A. Risk factors: the {one_a['captions']} risks by caption", ""]
        k = 0
        rows = one_a["paras"]
        for n, (t, kind) in enumerate(rows):
            if kind == "group":
                after = next((k2 for _, k2 in rows[n + 1:] if k2 != "text"), None)
                if after == "caption":           # a heading with no risk under it is not listed
                    L += ["", f"### {t}", ""]
            elif kind == "caption":
                k += 1
                line = first_sentence(t) if one_a.get("first_sentences") else t
                if len(t) < SHORT_CAPTION and n + 1 < len(rows) and rows[n + 1][1] == "text":
                    line += " " + first_sentence(rows[n + 1][0], 220)
                L.append(f"{k}. {line}")
        L.append("")
    else:
        L += ["## Item 1A. Risk factors", "", "Not found in this document. Read the 10-K's risk factors at the "
              "source above, or cite another filing.", ""]
    for item, title in WANT[1:]:
        L += [f"## {title}", ""]
        s = sec.get(item)
        if not s:
            L += ["Not found in this document.", ""]
            continue
        L += [t for t, _ in s["paras"]] or ["(the item has no text of its own)"]
        if s.get("elsewhere"):
            L += ["", f"### Elsewhere in the filing: {s['elsewhere'][0]}", ""] + s["elsewhere"][1:]
        L.append("")
    top = len(L)
    if one_a:
        L += ["## Item 1A in full (open a risk here only when its caption is not enough)", ""]
        k, size = 0, 0
        for t, kind in one_a["paras"]:
            if size > FULL_MAX:
                L.append("(cut here: the rest of Item 1A is at the source above)")
                break
            size += len(t)
            if kind == "group":
                L += ["", f"### {t}", ""]
            elif kind == "caption":
                k += 1
                L += ["", f"**Risk {k}.** {t}", ""]
            else:
                L.append(t)
                L.append("")
        numbered = k
    text = "\n".join(L).rstrip() + "\n"
    return text, {"captions": one_a["captions"] if one_a else 0, "top_lines": top,
                  "items": [i.upper() for i, _ in WANT if sec.get(i)], "numbered": numbered,
                  "chars": {i.upper(): sec[i]["chars"] for i, _ in WANT if sec.get(i)}}


def write(html_text, out_path, name="", fy="", url=""):
    sec = sections(html_text)
    text, facts = markdown(sec, name, fy, url)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    facts["notes"] = sec.get("notes") or []
    return facts


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2

    def opt(flag, default=""):
        return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else default
    with open(argv[1], encoding="utf-8", errors="ignore") as fh:
        facts = write(fh.read(), argv[2], opt("--name"), opt("--fy"), opt("--url"))
    print(f"wrote {argv[2]}: items {', '.join(facts['items']) or 'none'}; {facts['captions']} risk captions; the "
          f"captions and Items 7A and 3 are the first {facts['top_lines']} lines")
    for n in facts["notes"]:
        print(f"  note: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
