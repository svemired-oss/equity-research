"""Compile Claude's decisions file onto the draft and write the full model file.

    python scripts/compile_model.py runs/TICKER            # draft + decisions -> model.yaml
    python scripts/compile_model.py runs/TICKER --check    # ... then run the checker (no scenarios)
    python scripts/compile_model.py runs/TICKER --full     # ... then the full checker with scenarios

Why (speed, v1.2, Dec 2026): Claude spent most of a run reading and editing the ~3,000-line model file. Now the draft
(`model.draft.yaml`) holds everything that has one right answer from the filings, and Claude writes only its calls in a
short `decisions.yaml`. Nothing is lost: every call still carries its reason and source, structure changes are still
possible (`lines`), and the compiled `model.yaml` is the full audit trail, exactly as before. The checker reads that.

decisions.yaml:

  sources:                       # new sources, appended to the draft's (ids must be new)
    - {id: S20, title: ..., date: ..., url: ...}
  params:                        # one entry per assumption row, keyed "<sheet>:<line name>"
    "Rev:AWS":                   # sheets: Rev, IS, BS, Sch
      base: [0.36, 0.41, 0.40, 0.28, 0.22, 0.17]   # a list (a short list holds its last value) or one number
      bull: [...]                # optional; with bear and switch for a scenario switch
      bear: [...]
      switch: AWS growth
      switch_basis: core_segment
      reason: "..."
      source: S1, S20
      forecast: "{prev} * (1 + {param})"   # optional: any other line field (forecast, label, format, ...)
  lines:                         # structure: add or replace whole lines (same format as model.yaml)
    - {section: revenue, after: "AWS", line: {name: ..., ...}}
    - {section: schedules, replace: "Capital expenditures", line: {...}}
  remove: ["Sch:Some line"]
  set:                           # any other input, by dotted path (a dict is merged, anything else replaces)
    dcf.terminal_growth: 0.03
    revenue.segment_change_reason: "..."   # required only if a reported segment line is removed or replaced
    dcf.terminal_growth_reason: "..."
    equity.repurchase_value: {base: [...], reason: ..., source: ...}

v1.12 (Dec 8 2026, from the retries in the two AAPL v1.11 runs): the compiler prevents the format slips that cost
reruns, without changing any check. It quotes text values that break YAML, takes a missing `section` from the anchor
line, keeps history and reported figures when a line is replaced under its own name, drops a line's assumption row
when its new forecast no longer uses {param}, treats `switch: null` as "no switch here", reports every decision error
in one pass, and prints STILL TO FILL (inputs the checker will ask for) and LIKELY (a switch that looks upside down)
after each compile.
"""
import argparse
import copy
import hashlib
import os
import re
import subprocess
import sys

import yaml

SECTIONS = {"Rev": "revenue", "IS": "income_statement", "BS": "balance_sheet", "Sch": "schedules",
            "CF": "cash_flow_history"}
PARAM_KEYS = ("base", "bull", "bear", "reason", "source", "switch", "switch_basis", "history", "start")
FORECAST_KEYS = ("base", "bull", "bear")
KEEP_ON_REPLACE = ("history", "history_source", "reported", "reported_source", "bold", "blank_before", "role", "concept", "format", "tolerance", "ties_to")


class DecisionError(Exception):
    pass


def _note(dec_p, text):
    """v1.8: a failed compile names its cause in the run log, so retry loops can be read afterwards."""
    try:
        import runlog
        runlog.mark(os.path.dirname(os.path.abspath(dec_p)), text)
    except Exception:                  # noqa: BLE001
        pass


TEXT_KEY = re.compile(r"(reason|source|title|quote|rationale|who|note|label|name|switch|depth|asof|date|policy|"
                      r"sector|url)$", re.I)
KV = re.compile(r"^(\s*(?:-\s+)?)((?:\"[^\"]*\"|'[^']*'|[A-Za-z_][\w.]*))(:\s+)(\S.*?)\s*$")
COST_WORDS = re.compile(r"\b(cost|costs|expense|expenses|r&d|research|sg&a|selling|administrative|opex|capex|"
                        r"capital expenditure|capital expenditures|tax|churn|depreciation|days of inventory|"
                        r"days of revenue|days sales|inventory days|receivable days|discount|loss ratio)\b", re.I)


def quote_text_values(text):
    """v1.12: a reason such as `36% in 2026: strong demand` is not valid YAML without quotes (the ': ' reads as a
    new key). On a YAML error, quote the plain text values under text keys (reason, source, title, quote, ...),
    joining their indented continuation lines, and return (new text, [line numbers quoted]). Numbers, lists,
    mappings and already quoted values are left alone, so no figure changes."""
    lines, out, fixed, i = text.split("\n"), [], [], 0
    while i < len(lines):
        ln = lines[i]
        mt = KV.match(ln)
        if not mt or not TEXT_KEY.search(mt.group(2).strip("\"'")) or mt.group(4)[0] in "\"'[{|>&*!#":
            out.append(ln)
            i += 1
            continue
        indent = len(mt.group(1))        # for `- key: text` the continuation sits deeper than the key itself
        val, j = mt.group(4), i + 1
        while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("#") \
                and len(lines[j]) - len(lines[j].lstrip()) > indent:
            val += " " + lines[j].strip()
            j += 1
        risky = ": " in val or val.endswith(":") or val[0] in "%@`,?"
        if risky:
            val = re.sub(r"\s+#\s", " # ", val)
            out.append(mt.group(1) + mt.group(2) + mt.group(3) + '"' + val.replace("\\", "\\\\").replace('"', '\\"')
                       + '"')
            fixed.append(i + 1)
        else:
            out.extend(lines[i:j])
        i = j
    return "\n".join(out), fixed


def load_decisions(dec_p):
    """Read decisions.yaml; on a YAML error try the quoting repair once and write the repaired file back."""
    with open(dec_p, "rb") as fh:
        raw = fh.read()
    try:
        return yaml.safe_load(raw) or {}, raw, []
    except yaml.YAMLError as err:
        text, fixed = quote_text_values(raw.decode("utf-8"))
        if not fixed:
            raise
        try:
            dec = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            raise err
        with open(dec_p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return dec, text.encode("utf-8"), fixed


def empty(v):
    """A placeholder the template left unfilled: None, '', or a mapping of only those."""
    if isinstance(v, dict):
        return all(empty(x) for x in v.values())
    return v is None or (isinstance(v, str) and not v.strip())


def years_list(v, nf, where):
    """A number -> every year; a short list -> its last value held; a full list as is."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return [v] * nf
    if isinstance(v, list):
        if not v or len(v) > nf:
            raise DecisionError(f"{where}: {len(v)} values for {nf} forecast years")
        return list(v) + [v[-1]] * (nf - len(v))
    if v == "ke":
        return v
    raise DecisionError(f"{where}: expected a number or a list of numbers, got {v!r}")


def _same(a, b):
    return " ".join(str(a).split()).lower() == " ".join(str(b).split()).lower()


def find_line(model, key):
    if ":" not in key or key.split(":", 1)[0] not in SECTIONS:
        # v1.15 (UPS live): a line named without its sheet is still one line when only one sheet has that name
        hits = [sh for sh, sec in SECTIONS.items()
                if any(_same(ln.get("name"), key) for ln in model.get(sec, {}).get("lines", []))]
        if len(hits) == 1:
            key = f"{hits[0]}:{key}"
        else:
            where = f"; it is on {', '.join(hits)}, say which" if hits else ""
            near = [f"{sh}:{ln['name']}" for sh, sec in SECTIONS.items() for ln in model.get(sec, {}).get("lines", [])
                    if str(key).lower()[:8] in str(ln.get("name", "")).lower()][:4]
            raise DecisionError(f"{key!r}: use '<sheet>:<line name>' with sheet one of {', '.join(SECTIONS)}{where}"
                                + (f" (did you mean {near}?)" if near and not hits else ""))
    sh, name = key.split(":", 1)
    lines = model.get(SECTIONS[sh], {}).get("lines", [])
    for ln in lines:
        if ln.get("name") == name:
            return ln, lines
    for ln in lines:                 # v1.13: a stray space or different capitals is the same line
        if _same(ln.get("name"), name):
            return ln, lines
    near = [ln["name"] for ln in lines if name.lower()[:8] in ln.get("name", "").lower()][:4]
    raise DecisionError(f"{key!r}: no such line" + (f" (did you mean {near}?)" if near else ""))


def merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


def apply(draft, dec, notes=None):
    notes = [] if notes is None else notes
    m = copy.deepcopy(draft)
    dec = dict(dec)
    nf = len(m["company"]["forecast_years"])
    have = {s["id"] for s in m.get("sources", [])}
    for s in dec.get("sources") or []:
        if s.get("id") in have:
            nums = [int(str(x)[1:]) for x in have if re.fullmatch(r"S\d+", str(x))]
            raise DecisionError(f"sources: id {s.get('id')} is already used; the next free id is "
                                f"S{max(nums) + 1 if nums else 1}")
        have.add(s["id"])
        m.setdefault("sources", []).append(copy.deepcopy(s))
    for key in dec.get("remove") or []:
        ln, lines = find_line(m, key)
        lines.remove(ln)
    errs = []
    short = {k.lower(): v for k, v in SECTIONS.items()}
    # v1.16 (CRM live, Dec 8 2026): a block such as `equity:` written at the top level was ignored without a word,
    # so the run's buyback call never reached the model. A block named after a section of the model is read as
    # `set:` entries; anything else is an error instead of silence.
    for blk in [k for k in dec if k not in ("sources", "params", "lines", "remove", "set")]:
        v = dec[blk]
        if isinstance(m.get(blk), dict) and isinstance(v, dict):
            dec.setdefault("set", {})
            dec["set"] = dict(dec["set"] or {})
            for k2, v2 in v.items():
                dec["set"].setdefault(f"{blk}.{k2}", v2)
            notes.append(f"`{blk}:` at the top level was read as set: {', '.join(f'{blk}.{k2}' for k2 in v)}")
        elif v is not None:
            errs.append(f"`{blk}:` is not a block of decisions.yaml (sources, params, lines, remove, set); put "
                        f"model fields under set: with a dotted path")
    renamed = {}
    for i, op in enumerate(dec.get("lines") or []):
        if not isinstance(op, dict):
            errs.append(f"lines[{i}]: expected a mapping with `line:`")
            continue
        if op.get("rename") and op.get("to"):
            # v1.17 (UPS both runs, XOM): giving a draft line its proper name (the draft's `Corporate and
            # eliminations` that holds Supply Chain Solutions) took a remove and an add, tripped the segment guard
            # and broke every reference to the old name. A rename keeps the line, its history and its references.
            try:
                ln, _ = find_line(m, op["rename"])
            except DecisionError as err:
                errs.append(f"lines[{i}]: rename: {err}")
                continue
            old, new = ln["name"], str(op["to"]).strip()
            ln["name"] = new
            renamed[old] = new

            def swap(o):
                if isinstance(o, dict):
                    return {k: ([new if x == old else swap(x) for x in v] if k == "sum" and isinstance(v, list)
                                else swap(v)) for k, v in o.items()}
                if isinstance(o, list):
                    return [swap(x) for x in o]
                if isinstance(o, str) and old in o:
                    return re.sub(r"\{((?:[A-Za-z]+:)?)" + re.escape(old) + r"((?:@[a-z0-9+-]+)?)\}",
                                  lambda mo: "{" + mo.group(1) + new + mo.group(2) + "}", o)
                return o
            for sec_ in list(m):
                if isinstance(m[sec_], dict) and sec_ != "sources":
                    m[sec_] = swap(m[sec_])
            for blk_ in ("params",):                          # later entries may use either name
                d_ = dec.get(blk_) or {}
                for k_ in list(d_):
                    if k_ == old or k_.endswith(":" + old):
                        d_[k_[:len(k_) - len(old)] + new] = d_.pop(k_)
            notes.append(f"lines[{i}]: {old!r} renamed {new!r}; history and references kept")
            continue
        sec, line = op.get("section"), op.get("line")
        if line is None and op.get("name"):                     # v1.16: the line's fields written on the entry itself
            line = {k: v for k, v in op.items() if k not in ("section", "replace", "after", "before")}
            notes.append(f"lines[{i}]: fields read as the line {op['name']!r} (no `line:` level given)")
        anchor = op.get("replace") or op.get("after") or op.get("before")
        sec = short.get(str(sec).lower(), sec)                  # v1.12: `Rev` is read as `revenue`
        if sec not in SECTIONS.values() and anchor:             # v1.12: take the section from the anchor line
            found = [s_ for s_ in SECTIONS.values()
                     if anchor in [x.get("name") for x in m.get(s_, {}).get("lines", [])]]
            if len(found) == 1:
                sec = found[0]
                notes.append(f"lines[{i}]: no section given; taken as {sec} (where {anchor!r} is)")
            elif len(found) > 1:
                errs.append(f"lines[{i}]: {anchor!r} is a line in {', '.join(found)}; add `section:` to say which")
                continue
        if not isinstance(line, dict) or not line.get("name"):
            errs.append(f"lines[{i}]: needs `line:` with a name")
            continue
        if sec not in SECTIONS.values():
            errs.append(f"lines[{i}] ({line['name']}): needs section (one of {', '.join(SECTIONS.values())})"
                        + ("" if anchor else " and usually before:/after:/replace: a line of the Line map"))
            continue
        lines = m.setdefault(sec, {}).setdefault("lines", [])
        names = [x.get("name") for x in lines]
        if anchor and anchor not in names:
            anchor = next((n for n in names if _same(n, anchor)), anchor)
        if anchor and anchor not in names:
            near = [n for n in names if n and str(anchor).lower()[:8] in n.lower()][:4]
            errs.append(f"lines[{i}]: no line {anchor!r} in {sec}" + (f" (did you mean {near}?)" if near else ""))
            continue
        line = copy.deepcopy(line)
        if isinstance(line.get("param"), dict):                 # v1.12: short lists fill here too, as under params
            for k in FORECAST_KEYS:
                if k in line["param"] and line["param"][k] != "ke":
                    try:
                        line["param"][k] = years_list(line["param"][k], nf, f"lines[{i}] {line['name']}.{k}")
                    except DecisionError as err:
                        errs.append(str(err))
        if op.get("replace"):
            old = lines[names.index(anchor)]
            if old.get("name") == line.get("name"):
                # v1.12: the same line with a new forecast keeps what the filing fixed, so history is never retyped
                kept = [k for k in KEEP_ON_REPLACE if k in old and k not in line
                        and not (k == "history" and "history_formula" in line)]
                for k in kept:
                    line[k] = copy.deepcopy(old[k])
                if kept:
                    notes.append(f"lines[{i}]: {line['name']} keeps the draft's {', '.join(kept)}")
            lines[names.index(anchor)] = line
        elif op.get("after"):
            lines.insert(names.index(anchor) + 1, line)
        elif op.get("before"):
            lines.insert(names.index(anchor), line)
        else:
            lines.append(line)
    for key, d in (dec.get("params") or {}).items():
        if not isinstance(d, dict):
            errs.append(f"params {key!r}: expected a mapping")
            continue
        try:
            ln, _ = find_line(m, key)
        except DecisionError as err:
            errs.append(str(err))
            continue
        d = dict(d)
        # v1.12: `switch: null` (or a null bull/bear) means "no scenario switch on this line"
        if any(k in d and d[k] is None for k in ("switch", "bull", "bear")):
            for k in ("switch", "bull", "bear", "switch_basis"):
                d.pop(k, None)
                if isinstance(ln.get("param"), dict):
                    ln["param"].pop(k, None)
            notes.append(f"{key}: no scenario switch on this line (null given)")
        if "base" in d and d["base"] is None:
            d.pop("base")
        line_fields = {k: v for k, v in d.items() if k not in PARAM_KEYS and k not in ("label", "format")}
        p_fields = {k: v for k, v in d.items() if k in PARAM_KEYS or k in ("label", "format")}
        ln.update(copy.deepcopy(line_fields))
        uses = "{param}" in str(ln.get("forecast", ""))
        if "forecast" in line_fields and not uses and "param" in ln and not any(k in p_fields for k in FORECAST_KEYS):
            # v1.12: the new forecast is built from other lines, so the draft's assumption row has nothing to drive
            ln.pop("param")
            notes.append(f"{key}: forecast no longer uses {{param}}; the draft's assumption row was dropped")
        if not uses and "param" not in ln and any(k in p_fields for k in FORECAST_KEYS):
            # v1.12: the line was rebuilt from other lines and this entry still holds the template's own values
            # for it: drop those. Values Claude changed are never dropped silently (the error below names them).
            try:
                dp = (find_line(draft, key)[0].get("param") or {})
                same = all(years_list(p_fields[k], nf, key) == dp.get(k) for k in FORECAST_KEYS if k in p_fields)
            except DecisionError:
                same = False
            if same:
                for k in list(p_fields):
                    if k in FORECAST_KEYS or k in ("switch", "switch_basis") or p_fields[k] == dp.get(k):
                        p_fields.pop(k)
                notes.append(f"{key}: now built from other lines; the template's unchanged values for it were "
                             f"left out")
        if any(k in p_fields for k in FORECAST_KEYS) or "param" in ln:
            p = ln.setdefault("param", {})
            for k, v in p_fields.items():
                try:
                    p[k] = years_list(v, nf, f"{key}.{k}") if k in FORECAST_KEYS else copy.deepcopy(v)
                except DecisionError as err:
                    errs.append(str(err))
            if not uses:
                errs.append(f"{key}: has values but its forecast {ln.get('forecast')!r} uses no {{param}}. Either "
                            f"put {{param}} in the forecast, or delete base/bull/bear from this entry (reason and "
                            f"source then sit on the line)")
            sw = [k for k in ("switch", "bull", "bear") if k in p]
            if sw and len(sw) < 3:
                errs.append(f"{key}: a scenario switch needs switch, bull and bear together; "
                            f"missing {', '.join(k for k in ('switch', 'bull', 'bear') if k not in p)} "
                            f"(or `switch: null` for no switch)")
        else:                                   # a line without an assumption row: reason and source on the line
            ln.update(copy.deepcopy(p_fields))
    for path, v in (dec.get("set") or {}).items():
        parts = str(path).split(".")
        node, ok = m, True
        for k in parts[:-1]:
            if not isinstance(node.get(k), dict):
                errs.append(f"set {path}: {k!r} is not a section of the model")
                ok = False
                break
            node = node[k]
        if not ok:
            continue
        last = parts[-1]
        if last not in node and empty(v):       # v1.12: an unfilled template placeholder is not an input
            continue
        if isinstance(v, dict) and isinstance(node.get(last), dict):
            v = {k: x for k, x in copy.deepcopy(v).items() if not (k not in node[last] and empty(x))}
            for k in FORECAST_KEYS:
                if k in v and v[k] != "ke":
                    try:
                        v[k] = years_list(v[k], nf, f"{path}.{k}")
                    except DecisionError as err:
                        errs.append(str(err))
            merge(node[last], v)
        elif isinstance(v, dict):
            node[last] = {k: x for k, x in copy.deepcopy(v).items() if not empty(x)}
        else:
            node[last] = copy.deepcopy(v)
    if errs:
        raise DecisionError(("\n  " + "\n  ".join(errs)) if len(errs) > 1 else errs[0])
    # v1.13: figures the draft computed from the filings are not Claude's to retype. Two CAT runs printed the
    # 5-year average return on equity as 46% and 20% because one overwrote `default_value`.
    try:
        d0 = ((draft.get("dcf") or {}).get("terminal_return_on_equity") or {}).get("default_value")
        r1 = (m.get("dcf") or {}).get("terminal_return_on_equity")
        if d0 is not None and isinstance(r1, dict) and r1.get("default_value") != d0:
            r1["default_value"] = d0
            notes.append(f"dcf.terminal_return_on_equity.default_value stays the draft's {d0:.1%} (the 5-year "
                         f"average from the filings); set `value` and `reason` for your own figure")
        # v1.15: the figures the terminal anchors are computed from stay the draft's
        m0 = ((draft.get("dcf") or {}).get("terminal_return_on_equity") or {}).get("roe_median")
        if m0 is not None and isinstance(r1, dict):
            r1["roe_median"] = m0
        for k in ("terminal_growth_default", "terminal_growth_basis"):
            v0 = (draft.get("dcf") or {}).get(k)
            if v0 is not None and isinstance(m.get("dcf"), dict):
                m["dcf"][k] = v0
        k0, k1 = draft.get("cost_of_equity") or {}, m.get("cost_of_equity") or {}
        if k0.get("lead_tests_basis") and k1.get("lead_tests_basis") != k0["lead_tests_basis"]:
            k1["lead_tests_basis"] = k0["lead_tests_basis"]
        ar = k1.get("analyst_range")
        if isinstance(ar, dict) and isinstance(ar.get("estimates"), list):
            import rules
            ar["estimates"] = [e for e in ar["estimates"] if isinstance(e, dict) and not empty(e.get("value"))]
            lo, hi, prob = rules.analyst_estimates(ar)
            if lo is not None and not prob:
                ar["low"], ar["high"] = lo, hi
                ar.setdefault("who", ", ".join(str(e.get("who")) for e in ar["estimates"]))
                ar.setdefault("asof", max(str(e.get("asof")) for e in ar["estimates"]))
                ar.setdefault("source", ", ".join(dict.fromkeys(str(e.get("source")) for e in ar["estimates"])))
    except Exception:                  # noqa: BLE001
        pass
    # v1.2.1: the reported segments stay unless Claude says why; dropping them loses the tie to the filing and the
    # per-segment switches.
    kept = {ln.get("name") for ln in m.get("revenue", {}).get("lines", [])}
    dlines = draft.get("revenue", {}).get("lines", [])
    tot = next((i for i, ln in enumerate(dlines) if ln.get("role") == "total_revenue"), 0)
    dropped = [ln["name"] for ln in dlines[:tot]           # revenue lines above the total, not operating income
               if not ln.get("header") and (ln.get("history") or ln.get("reported")) and ln["name"] not in kept
               and renamed.get(ln["name"]) not in kept]
    if dropped and not str(m.get("revenue", {}).get("segment_change_reason", "")).strip():
        raise DecisionError(f"revenue: the reported segment line(s) {dropped} were removed or replaced. Keep the "
                            f"segments the company reports, or give the reason under set: "
                            f"revenue.segment_change_reason: \"...\" (rule 0.11). To give a line its proper name "
                            f"only, use lines: [{{rename: \"old name\", to: \"new name\"}}], which needs no reason")
    return m


def missing(m):
    """Inputs a decision must still give: an assumption with values but no reason or source."""
    out = []
    for sh, sec in (("IS", "income_statement"), ("BS", "balance_sheet")):
        for ln in m.get(sec, {}).get("lines", []):
            if not (ln.get("header") or "sum" in ln or "formula" in ln or "forecast" in ln
                    or ln.get("role") == "cash"):
                out.append(f"{sh}:{ln['name']}: needs a forecast (add `forecast:` and its param under params)")
    for sh, sec in SECTIONS.items():
        for ln in m.get(sec, {}).get("lines", []):
            p = ln.get("param")
            if isinstance(p, dict) and isinstance(p.get("base"), list):
                if any(v is None for v in p["base"]):
                    out.append(f"{sh}:{ln['name']}: base has empty years")
                for k in ("reason", "source"):
                    if not str(p.get(k, "")).strip():
                        out.append(f"{sh}:{ln['name']}: no {k}")
    return out


def still_to_fill(m):
    """v1.12: the inputs the checker will ask for, read from the compiled model the same way the checker reads them
    (it stays the judge; this list only shows them before the build instead of one per rerun). Never blocks."""
    out = []
    try:
        k = m.get("cost_of_equity") or {}
        sp, fw = k.get("sp500") or {}, k.get("forward_beta") or {}

        def has(d, f):
            return str((d or {}).get(f, "") if (d or {}).get(f) is not None else "").strip() != ""
        if str(sp.get("horizon", "")).lower() != "5y":
            out.append("cost_of_equity.sp500.horizon: 5y (with the 5-year consensus growth rate)")
        if str(sp.get("growth_basis", "")).lower() != "lteg" and not has(sp, "growth_basis_reason"):
            out.append("cost_of_equity.sp500.growth_basis: lteg (or growth_basis_reason: where you looked)")
        if str(sp.get("growth_basis", "")).lower() == "lteg":
            out += [f"cost_of_equity.sp500.{f}: {what}" for f, what in
                    (("growth_quote", "the line that states the figure, copied"), ("growth_asof", "its date"))
                    if not has(sp, f)]
        if fw.get("available") and str(fw.get("horizon", "")).lower() != "5y" and not has(fw, "horizon_reason"):
            out.append("cost_of_equity.forward_beta.horizon: 5y (or horizon_reason: where you looked)")
        if k.get("weights") == "auto":
            et = k.get("erp_today") or {}
            if not (isinstance(et.get("value"), (int, float)) and has(et, "asof") and has(et, "source")):
                out.append("cost_of_equity.erp_today: {value, asof, source, quote} (Damodaran's implied premium, "
                           "dated)")
            else:
                import rules as r16
                ok_, prob_ = r16.premium_headline(et)
                if not ok_ and not has(et, "basis_reason"):
                    out.append("cost_of_equity.erp_today.quote: " + prob_)
            t = k.get("lead_tests") or {}
            if str(k.get("lead", "")).lower() not in ("historical", "comparable"):
                out.append("cost_of_equity.lead: historical | comparable")
            if not isinstance(t.get("stable_mature"), bool) or not isinstance(t.get("business_or_debt_changed"), bool):
                out.append("cost_of_equity.lead_tests: {stable_mature: true/false, business_or_debt_changed: "
                           "true/false}")
            if not has(k, "lead_reason"):
                out.append("cost_of_equity.lead_reason")
            ar = k.get("analyst_range") or {}
            import rules
            _, _, prob = rules.analyst_estimates(ar)
            if prob:
                out.append("cost_of_equity.analyst_range.estimates: [{who, value, kind: ke|wacc, asof, source}, ...] "
                           "at least two published figures (" + "; ".join(prob[:3]) + ")")
            et_as = str(et.get("asof", "") or "")
            try:
                import datetime as dt_
                vd = str((m.get("company") or {}).get("valuation_date", "today"))
                ref = dt_.date.today() if vd.lower() in ("today", "none", "") else dt_.date.fromisoformat(vd[:10])
                d_ = dt_.date.fromisoformat(et_as[:10] if len(et_as) >= 10 else et_as[:7] + "-01")
                if (ref - d_).days > rules.PREMIUM_MAX_AGE:
                    out.append(f"cost_of_equity.erp_today: dated {et_as}, older than {rules.PREMIUM_MAX_AGE} days; "
                               f"use this month's figure")
            except Exception:              # noqa: BLE001
                if et_as:
                    out.append("cost_of_equity.erp_today.asof: write the date as YYYY-MM-DD")
        for p_ in k.get("comparable_peers") or []:
            if not has(p_, "source"):
                out.append(f"cost_of_equity.comparable_peers {p_.get('ticker')}: source")
            if isinstance(p_.get("weight"), (int, float)) and not has(p_, "weight_reason"):
                out.append(f"cost_of_equity.comparable_peers {p_.get('ticker')}: weight_reason")
        for f, v in (m.get("equity") or {}).items():
            if isinstance(v, dict):
                out += [f"equity.{f}: {x}" for x in (("reason",) if v.get("base") == "ke" else ("reason", "source"))
                        if not has(v, x)]
        rv = m.get("revenue") or {}
        pat = re.compile(r"\{(?!prev\}|param\})[^}]+\}\s*\*\s*\{(?!prev\}|param\})[^}]+\}")
        built = [ln for ln in rv.get("lines") or [] if pat.search(str(ln.get("forecast", "")))
                 and not re.search("operating|margin|income|profit", ln.get("name", ""), re.I)]
        if not built and not has(rv, "driver_reason"):
            out.append("revenue: no line is volume x price yet (largest line = {units line} * {price line}); or "
                       "set revenue.driver_reason: where you looked for a volume figure")
        for sh, sec in (("Rev", "revenue"), ("Sch", "schedules")):
            for ln in m.get(sec, {}).get("lines", []):
                if "draft default" in str((ln.get("param") or {}).get("reason", "")) \
                        and (sec == "revenue" or ln.get("role") == "capex"):
                    out.append(f"{sh}:{ln['name']}: still the draft's values and reason; set your own (rule 0.7)")
        if "draft default" in str(((m.get("dcf") or {}).get("terminal_return_on_equity") or {}).get("reason", "")):
            out.append("dcf.terminal_return_on_equity: still the draft's value and reason; set your own")
        d = m.get("dcf") or {}
        if isinstance(d.get("terminal_growth"), (int, float)) and not has(d, "terminal_growth_reason"):
            out.append("dcf.terminal_growth_reason")
        # v1.16: the calls two runs of one company made differently, asked for before the first full run
        for x in d.get("non_operating_assets") or []:
            if not isinstance(x, dict):
                continue
            need = [f for f, okv in (("include: true/false", isinstance(x.get("include"), bool)),
                                     ("earnings_in_forecast: true/false", isinstance(x.get("earnings_in_forecast"), bool)),
                                     ("reason", has(x, "reason")), ("source", has(x, "source"))) if not okv]
            if need:
                out.append(f"dcf.non_operating_assets {str(x.get('name'))[:50]!r}: " + ", ".join(need)
                           + " (include follows the three tests: not in the forecast, filing value, at least 2% of "
                             "value; a different call takes override_reason)")
        gd = (m.get("company") or {}).get("guidance")
        if isinstance(gd, dict):
            open_ = [k_ for k_, v_ in gd.items() if isinstance(v_, dict) and not isinstance(v_.get("found"), bool)]
            half = [k_ for k_, v_ in gd.items() if isinstance(v_, dict) and v_.get("found") is True
                    and not (has(v_, "text") and has(v_, "source"))]
            if open_:
                out.append("company.guidance: " + ", ".join(open_) + ": set found: true (with text, quote, source) "
                           "or found: false, from the latest earnings release and 10-Q outlook")
            if half:
                out.append("company.guidance: " + ", ".join(half) + ": found is true, so give text and source")
            tr_ = gd.get("tax_rate") or {}
            if tr_.get("found") is True and str(tr_.get("basis", "")).lower() not in ("gaap", "non_gaap"):
                out.append("company.guidance.tax_rate.basis: gaap or non_gaap (the model's tax line is GAAP; an "
                           "adjusted rate is not the rate to forecast with)")
        ins = m.get("income_statement") or {}
        ni_ln = next((ln for ln in ins.get("lines") or [] if ln.get("name") == ins.get("net_income_line")), {})
        if (m.get("company") or {}).get("year1_evidence") is not None and not has(ins, "year1_net_income_reason") \
                and not has(ni_ln, "reason"):
            out.append("income_statement.year1_net_income_reason: one line with the figure (year-1 net income "
                       "against last year, and what moves it). The checker asks for it when the move is above 25%")
        ids = {str(s_.get("id")) for s_ in m.get("sources") or []}
        cited = set()

        def walk(o, key=""):
            if isinstance(o, dict):
                for kk, v in o.items():
                    if kk != "sources":
                        walk(v, kk)
            elif isinstance(o, list):
                for v in o:
                    walk(v, key)
            elif isinstance(o, str) and (key == "source" or key.endswith("_source")):
                cited.update(re.findall(r"\bS\d+\b", o))
        walk(m)
        unknown = sorted(cited - ids, key=lambda x: int(x[1:]))
        if unknown:
            out.append(f"sources: {', '.join(unknown)} cited but not in the source list (add under sources:)")
    except Exception:                  # noqa: BLE001 - a hint list never stops a compile
        pass
    return out


def likely(m):
    """v1.12: switches that look upside down. Bull is the case that RAISES value, so on a cost, capex, tax or
    working-capital-days line the bull value is the LOWER one. A hint only: the full checker tests every switch."""
    out = []
    try:
        for sh, sec in SECTIONS.items():
            for ln in m.get(sec, {}).get("lines", []):
                p = ln.get("param")
                if not isinstance(p, dict) or not p.get("switch"):
                    continue
                b, u, d = (p.get(k) for k in ("base", "bull", "bear"))
                if not all(isinstance(x, list) and x for x in (b, u, d)):
                    continue
                su, sd = sum(u) - sum(b), sum(d) - sum(b)
                if su == 0 and sd == 0:
                    out.append(f"{sh}:{ln['name']} switch {p['switch']!r}: bull and bear equal base, the switch does "
                               f"nothing")
                    continue
                if su * sd > 0:
                    out.append(f"{sh}:{ln['name']} switch {p['switch']!r}: bull and bear are on the same side of "
                               f"base")
                    continue
                costly = bool(COST_WORDS.search(f"{ln.get('name', '')} {p.get('label', '')}")) \
                    and not re.search(r"margin|growth", str(p.get("label", "")), re.I)
                if (costly and su > 0) or (not costly and sh in ("Rev",) and su < 0):
                    out.append(f"{sh}:{ln['name']} switch {p['switch']!r}: bull is "
                               f"{'above' if su > 0 else 'below'} base on what reads as a "
                               f"{'cost' if costly else 'revenue or margin'} line. Bull must RAISE value: swap bull "
                               f"and bear unless a {'higher' if su > 0 else 'lower'} figure really lifts value here")
    except Exception:                  # noqa: BLE001
        pass
    # v1.15 (CAT, CRM live): the checker asks why year-1 net income moves more than 25% only after the first full
    # run, which cost one rerun in three of four runs. The 10-Q already shows when a move that size is coming.
    try:
        ev = ((m.get("company") or {}).get("year1_evidence") or {}).get("net_income") or {}
        name = m["income_statement"]["net_income_line"]
        ln = next(d for d in m["income_statement"]["lines"] if d.get("name") == name)
        hist = ln.get("history") or ln.get("reported") or []
        last = hist[-1] if hist else None
        if all(isinstance(ev.get(k), (int, float)) for k in ("ytd", "ytd_prior")) \
                and isinstance(last, (int, float)) and last > 0 and not str(ln.get("reason", "")).strip():
            implied = ev["ytd"] + (last - ev["ytd_prior"])
            if abs(implied / last - 1) > 0.25:
                out.append(
                    f"year-1 net income: the 10-Q's {ev.get('months')}-month figure ({ev['ytd']:,.0f} vs "
                    f"{ev['ytd_prior']:,.0f} a year earlier) puts the year near {implied:,.0f}, "
                    f"{implied / last - 1:+.0%} on {last:,.0f}. The checker passes a year 1 within 25% of last year "
                    f"or of that figure. If one-off gains or charges in the year to date mean yours will sit outside "
                    f"both, say so now: under params add `\"IS:{name}\": {{reason: \"...\"}}`")
    except Exception:                  # noqa: BLE001
        pass
    return out


def progress(rd, m):
    """v1.4: log what this compile has decided, so the run log times Claude's calls without relying on markers typed
    by hand (the Dec 7 AMZN run typed all six at the end). One line per compile: the calls still on a draft default,
    by sheet; and 'revenue done (auto)' / 'capex done (auto)' the first time those are all Claude's own."""
    try:
        import json
        import runlog
        left = {}
        for sh, sec in SECTIONS.items():
            for ln in m.get(sec, {}).get("lines", []):
                p = ln.get("param") if isinstance(ln.get("param"), dict) else ln
                if "(draft default" in str(p.get("reason", "")):
                    left.setdefault(sh, []).append(ln.get("name"))
        rev_open = len(left.get("Rev", []))
        capex_open = any(ln.get("role") == "capex" and "(draft default" in str((ln.get("param") or {}).get("reason", ""))
                         for ln in m.get("schedules", {}).get("lines", []))
        logged = set()
        path = os.path.join(rd, "run_log.jsonl")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                logged = {json.loads(x).get("step") for x in fh if x.strip().startswith("{")}
        runlog.mark(rd, "compile: draft defaults left " + (", ".join(f"{k} {len(v)}" for k, v in left.items())
                                                            or "none"))
        if rev_open == 0 and "revenue done (auto)" not in logged:
            runlog.mark(rd, "revenue done (auto)")
        if not capex_open and "capex done (auto)" not in logged:
            runlog.mark(rd, "capex done (auto)")
    except Exception:          # noqa: BLE001 - timing never stops a compile
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run_dir")
    ap.add_argument("--check", action="store_true", help="run the checker without scenarios after compiling")
    ap.add_argument("--full", action="store_true", help="run the full checker (scenarios) after compiling")
    a = ap.parse_args(argv)
    rd = a.run_dir.rstrip("/\\")
    draft_p, dec_p, out_p = (os.path.join(rd, f) for f in ("model.draft.yaml", "decisions.yaml", "model.yaml"))
    try:
        with open(draft_p, encoding="utf-8") as fh:
            draft = yaml.safe_load(fh)
        dec, raw, quoted = load_decisions(dec_p)
        if quoted:
            print(f"YAML FIXED: put quotes round {len(quoted)} text value(s) in decisions.yaml (line "
                  f"{', '.join(map(str, quoted[:12]))}); no figure changed. Quote reasons that hold ': ' yourself.")
    except yaml.YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        print(f"YAML ERROR in {dec_p}" + (f" at line {mark.line + 1}" if mark else "") + f": {err}")
        print("  Usual causes: a text value with ': ' or ' #' in it that is not in double quotes; a key with a "
              "colon or comma not in quotes; uneven indentation. Fix that line and compile again.")
        _note(dec_p, "compile failed: YAML error" + (f" at line {mark.line + 1}" if mark else ""))
        return 2
    except OSError as err:
        print(f"MISSING FILE: {err}")
        return 2
    try:
        notes = []
        m = apply(draft, dec, notes)
    except DecisionError as err:
        print(f"DECISION ERROR: {err}")
        print("  (every decision error is listed above; fix them all, then compile again)")
        _note(dec_p, "compile failed: " + str(err)[:200])
        return 2
    gaps = missing(m)
    m["compiled_from"] = {"draft": "model.draft.yaml", "decisions": "decisions.yaml",
                          "decisions_sha256": hashlib.sha256(raw).hexdigest()[:16]}
    with open(out_p, "w", encoding="utf-8") as fh:
        fh.write("# Compiled by scripts/compile_model.py from model.draft.yaml + decisions.yaml. Do not edit: change\n"
                 "# decisions.yaml and compile again. This file is the full audit trail the checker reads.\n")
        yaml.safe_dump(m, fh, sort_keys=False, width=140, allow_unicode=True)
    n = sum(len(dec.get(k) or []) for k in ("params", "lines", "remove", "set", "sources"))
    progress(rd, m)
    print(f"compiled {out_p}: {n} decisions applied" + (f"; {len(gaps)} inputs still open" if gaps else ""))
    for g in gaps[:12]:
        print(f"  open: {g}")
    for x in notes:
        print(f"  note: {x}")
    todo, hints = still_to_fill(m), likely(m)
    if todo:
        print(f"STILL TO FILL ({len(todo)}): the checker asks for every one of these; fill them all before --check")
        for x in todo:
            print(f"  fill: {x}")
    for x in hints:
        print(f"LIKELY: {x}")
    if gaps or todo:
        _note(dec_p, f"compile: {len(gaps) + len(todo)} inputs still to fill")
    todo_fc = [f"{sh}:{ln['name']}" for sh, sec in SECTIONS.items() for ln in m.get(sec, {}).get("lines", [])
               if str(ln.get("forecast", "")).startswith("TODO")]
    if todo_fc:
        # v1.13: an unfilled `forecast: TODO` used to crash the builder with a KeyError
        print(f"NOT BUILT: {len(todo_fc)} line(s) still have `forecast: TODO`: " + "; ".join(todo_fc[:8]) +
              ". Give each a forecast formula with {param}, base values, a reason and a source, then compile again.")
        _note(dec_p, "compile failed: forecast TODO left on " + ", ".join(todo_fc[:4]))
        return 2
    if a.check or a.full:
        t = os.path.basename(os.path.abspath(rd)).upper()
        cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "verify_model.py"), out_p,
               os.path.join(rd, f"{t} model.xlsx")] + ([] if a.full else ["--no-scenarios"])
        return subprocess.call(cmd)
    return 0


if __name__ == "__main__":
    import runlog
    sys.exit(runlog.timed("compile_model", lambda: main(),
                          os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else None))
