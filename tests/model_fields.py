"""Write scripts/model_fields.json: the fields each part of the model file has (v1.21).

    python3 tests/model_fields.py            regenerate the list (runs the five demo drafts for the observed fields)
    python3 tests/model_fields.py --check    exit 1 when the stored list lacks a field this script finds today

The compiler uses the list to refuse a decision written to a field that does not exist (`dcf.terminal_growht`),
naming the closest real field. Three inputs, merged:
  1. fields the scripts read, found by following `m.get("dcf")`-style chains inside each function;
  2. fields present in the bundled example model and in the five demo drafts;
  3. a short hand list below for fields read through a helper's argument, which 1 cannot follow.
`words` is every field-like name any script reads; a key found there but not under its path is still accepted,
so an incomplete list never blocks a real input.
"""
import ast
import collections
import json
import os
import re
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "plugin", "skills", "equity-research")
if "--skill" in sys.argv:                 # test another copy of the skill: --skill PATH
    _i = sys.argv.index("--skill")
    SKILL = os.path.abspath(sys.argv[_i + 1])
    del sys.argv[_i:_i + 2]
SCR = os.path.join(SKILL, "scripts")
OUT = os.path.join(SCR, "model_fields.json")
SHEETS = ("revenue", "income_statement", "balance_sheet", "schedules", "cash_flow_history")
ROOTS = {"m", "model", "draft", "mdl"}
# v1.23: scripts that only draw. They read fields other scripts already read, and their own text is chart styling
# ("bar", "dash", "max"); counting it as field names would let a misspelt key through the compiler's unknown-field stop.
# v2.1: risk.py writes report sheets (its fields are listed by hand below); risk_text.py reads a filing's HTML and
# never the model, so its words are tag names
# v2.2: analysis.py writes report sheets too, and its one block of the model file is listed by hand below
DRAWING_ONLY = ("charts.py", "risk.py", "risk_text.py", "analysis.py")
# names the builder and the checker use for their own bookkeeping (row maps, the scenario results, a border style).
# None is a field of the model file, so none may be accepted as one: `switches:` for `switch:` must still stop.
INTERNAL = {"all", "chart_count", "charts", "charts_last_row", "cv_grid", "cv_pvtv", "medium", "switches", "tm_grid",
            "tm_pvtv",
            # v2.1: the checker's own names for the stress runs it hands to the risk sheets
            "groups", "severe", "stress", "nd_ebitda", "bear_target", "analysis", "other", "register_rows",
            "risk_layout",
            # v2.1: a driver value (not a field), and what the pull records about the risk file it wrote
            "all_bear", "captions", "risk_", "risk_file", "sections", "top_lines",
            # v2.2: the checker's own names for what it hands to and reads back from the analysis sheets
            "case", "cases", "eq_scan", "implied", "overall", "scen", "tie",
            # v2.3: where the Cover's guide starts and where its print stops; an underline style
            "cover_end", "cover_print_rows", "single",
            # v2.4: the rating fill tones, the Charts print scale, the Cover dividend's basis, a pull field and
            # the growth series' spellings
            "buy", "sell", "mid", "for", "charts_scale", "given", "registrant_name", "ibes", "cover_dividend",
            "treasury_contra", "risk_areas", "value_range_cut"}
# v2.1: names that are fields only inside the `risk:` block (every name v2.1 added to the model file)
RISK_ONLY = {"agency", "amount", "area", "credit_ratings", "credit_ratings_note", "debt_maturities",
             "debt_maturities_note", "driver", "exposure", "impact", "impact_reason", "interest_line", "likelihood",
             "likelihood_reason", "market_exposures", "market_exposures_note", "mitigant", "outlook", "rating",
             "register", "risk", "thereafter", "undrawn_credit", "warning_sign", "where", "years",
             # v2.4: the maturity ladder's own total and basis (principal or carrying)
             "total", "basis"}
# v2.2: names that are fields only inside the `scenarios:` block (bull, base, bear and reason are fields elsewhere
# already; these two are not)
SCENARIOS_ONLY = {"scenarios", "probabilities"}
# v2.3: a field only inside a line's `property_depreciation` (the line history it was taken from)
PROPERTY_ONLY = {"of"}
TOP = {"company", "revenue", "income_statement", "balance_sheet", "schedules", "equity", "cost_of_equity", "dcf",
       "cash_flow_history", "cover", "brand", "sources", "risk", "scenarios"}
ROOT_FIELDS = ["corrections", "compiled_from"]              # written by the compiler
IDENT = re.compile(r"[a-z][a-z0-9_]{2,}")
DOTTED = re.compile(r"\b(company|revenue|income_statement|balance_sheet|schedules|equity|cost_of_equity|dcf|"
                    r"cash_flow_history|cover|brand)((?:\.[a-z][a-z0-9_]*)+)")
ANY = ["cost_of_equity.beta_data.series", "cost_of_equity.peer_weights", "company.fiscal_year_by_period_end",
       "risk.debt_maturities.years"]
BY_HAND = {
    "dcf": ["stock_comp_policy", "terminal_policy_reason", "terminal_method", "terminal_method_reason",
            "terminal_capex_reason", "tax_rate_reason", "buyback_year1_reason", "stakes_reason"],
    "dcf.non_operating_assets[]": ["ownership_pct", "ownership_source", "quote", "earnings_reason",
                                   "override_reason", "filing", "url"],
    "cost_of_equity": ["lead_tests_reason", "weights_reason"],
    "cost_of_equity.comparable_peers[]": ["weight", "weight_reason", "reason"],
    "cost_of_equity.company_capital_structure": ["debt_basis_reason"],
    "equity": ["retained_earnings_other"],
    "equity.retained_earnings_other": ["label", "base", "reason", "source"],
    "LINE": ["year1_reason", "debt_reason", "tolerance", "ties_to", "ties_sign", "start", "note",
             "property_depreciation", "reference"],     # v2.5: reference, read by verify_model.value_path_check
    # v2.3: written by the draft on the depreciation line of the schedules (read by analysis.py, not scanned)
    "LINE.property_depreciation": ["history", "of", "basis", "source"],
    # v2.1: the risk profile (read by risk.py, which is not scanned; see DRAWING_ONLY)
    "": ["risk", "scenarios"],
    # v2.2: the probabilities of the three cases (read by analysis.py, which is not scanned)
    "scenarios": ["probabilities", "reason"],
    "scenarios.probabilities": ["bull", "base", "bear"],
    "risk": ["register", "credit_ratings", "credit_ratings_note", "debt_maturities", "debt_maturities_note",
             "undrawn_credit", "market_exposures", "market_exposures_note", "interest_line"],
    "risk.register[]": ["area", "risk", "detail", "source", "where", "likelihood", "likelihood_reason", "driver",
                        "impact", "impact_reason", "mitigant", "warning_sign"],
    "risk.credit_ratings[]": ["agency", "rating", "outlook", "as_of", "source"],
    "risk.debt_maturities": ["source", "as_of", "years", "total", "basis"],
    # v2.4: read by verify_model.sp500_growth_source through its argument
    "cost_of_equity.sp500": ["growth_asof", "growth_quote", "growth_publisher", "growth_basis", "source"],
    # v2.4: the Cover dividend's source, shown as a comment on the Cover
    "cover": ["rating_words", "dividend_source"],

    "risk.undrawn_credit": ["amount", "source", "note"],
    "risk.market_exposures[]": ["exposure", "what", "source", "where"],
}


def code_fields():
    out = collections.defaultdict(set)

    def key_of(node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("get", "setdefault", "pop") and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            return node.func.value, node.args[0].value
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and isinstance(node.slice.value, str):
            return node.value, node.slice.value
        return None

    def path_of(node, env):
        while isinstance(node, ast.BoolOp):                  # (x.get("a") or {})
            node = node.values[0]
        if isinstance(node, ast.Name):
            return env.get(node.id, () if node.id in ROOTS else None)
        k = key_of(node)
        if k:
            base = path_of(k[0], env)
            if base is not None and not (base == () and k[1] not in TOP):
                return base + (k[1],)
        return None

    class Walk(ast.NodeVisitor):
        def __init__(self):
            self.env = {}

        def visit_FunctionDef(self, node):
            saved = dict(self.env)
            self.generic_visit(node)
            self.env = saved

        def visit_Assign(self, node):
            self.generic_visit(node)
            t = node.targets
            if len(t) == 1 and isinstance(t[0], ast.Name):
                p = path_of(node.value, self.env)
                if p is not None:
                    self.env[t[0].id] = p
                else:
                    self.env.pop(t[0].id, None)
            elif len(t) == 1 and isinstance(t[0], ast.Tuple) and isinstance(node.value, ast.Tuple) \
                    and len(t[0].elts) == len(node.value.elts):
                for a, v in zip(t[0].elts, node.value.elts):
                    if isinstance(a, ast.Name):
                        p = path_of(v, self.env)
                        if p is not None:
                            self.env[a.id] = p
                        else:
                            self.env.pop(a.id, None)

        def visit_For(self, node):
            p = path_of(node.iter, self.env)
            if p and isinstance(node.target, ast.Name):
                self.env[node.target.id] = p[:-1] + (p[-1] + "[]",)
            self.generic_visit(node)

        def comp(self, node):
            for g in node.generators:
                p = path_of(g.iter, self.env)
                if p and isinstance(g.target, ast.Name):
                    self.env[g.target.id] = p[:-1] + (p[-1] + "[]",)
            self.generic_visit(node)
        visit_ListComp = visit_GeneratorExp = visit_SetComp = visit_DictComp = comp

        def rec(self, node):
            p = path_of(node, self.env)
            if p and len(p) >= 2:
                out[".".join(p[:-1])].add(p[-1])

        def visit_Call(self, node):
            self.generic_visit(node)
            self.rec(node)

        def visit_Subscript(self, node):
            self.generic_visit(node)
            self.rec(node)

    words = set()
    for f in sorted(os.listdir(SCR)):
        if not f.endswith(".py") or f in DRAWING_ONLY:
            continue
        with open(os.path.join(SCR, f), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        Walk().visit(tree)
        for n in ast.walk(tree):
            k = key_of(n)
            if k:
                words.add(k[1])
            elif isinstance(n, ast.Compare) and isinstance(n.left, ast.Constant) and isinstance(n.left.value, str) \
                    and any(isinstance(o, (ast.In, ast.NotIn)) for o in n.ops):
                words.add(n.left.value)
    # every identifier-like text in a script counts as a word: reason keys reach the checker as arguments
    # (`gate(..., "capex_path_reason", ...)`), which the chain-following above cannot see
    texts = []
    for f in sorted(os.listdir(SCR)):
        if f.endswith(".py") and f not in DRAWING_ONLY:
            with open(os.path.join(SCR, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            texts += [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for doc in (os.path.join(SKILL, "SKILL.md"), os.path.join(SKILL, "references", "format.md")):
        with open(doc, encoding="utf-8") as fh:
            texts.append(fh.read())
    for t in texts:
        if IDENT.fullmatch(t):
            words.add(t)
        words |= {w for w in re.findall(r"`([a-z][a-z0-9_]{2,})`", t)}
        for mo in DOTTED.finditer(t):                         # `dcf.capex_path_reason` in a message or in the docs
            parts = [mo.group(1)] + mo.group(2).strip(".").split(".")
            for i in range(1, len(parts)):
                out[".".join(parts[:i])].add(parts[i])
        for mo in re.finditer(r"`?([a-z_]+(?:\.[a-z_]+)*)`?:\s*\{([a-z_0-9, :/|\[\]\.<>-]+)\}", t):
            head = mo.group(1)                                  # `analyst_range: {low, high, who, asof, source}`
            keys = [k.split(":")[0].strip() for k in mo.group(2).split(",")]
            keys = [k for k in keys if IDENT.fullmatch(k)]
            words |= set(keys)
            if head.split(".")[0] in TOP:
                out[head] |= set(keys)
    words = {w for w in words if len(w) > 2 and w.replace("_", "").isalnum() and w == w.lower() and not w[0].isdigit()}
    return out, words - INTERNAL


def observed(models):
    out = collections.defaultdict(set)

    def walk(o, path):
        if isinstance(o, dict):
            if path in ANY:
                return
            for k, v in o.items():
                out[path].add(str(k))
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(o, list):
            for v in o:
                walk(v, path + "[]")
    for p in models:
        with open(p, encoding="utf-8") as fh:
            m = yaml.safe_load(fh)
        if isinstance(m, dict):
            walk(m, "")
    return out


def demo_drafts(tmp):
    got = []
    for t in sorted(os.listdir(os.path.join(SKILL, "data", "demo"))):
        if not os.path.isdir(os.path.join(SKILL, "data", "demo", t)):
            continue
        rd = os.path.join(tmp, t)
        for cmd in (["pull_data.py", t, rd, "--source", "demo"], ["draft_model.py", rd, os.path.join(rd, "model.draft.yaml")]):
            r = subprocess.run([sys.executable, os.path.join(SCR, cmd[0])] + cmd[1:], capture_output=True, text=True)
            if r.returncode != 0:
                raise SystemExit(f"{t}: {cmd[0]} failed\n{r.stdout[-600:]}\n{r.stderr[-600:]}")
        got.append(os.path.join(rd, "model.draft.yaml"))
    return got


def build(models):
    code, words = code_fields()
    paths = collections.defaultdict(set)
    for src in (code, observed(models), BY_HAND):
        for k, v in src.items():
            kk = k
            for s in SHEETS:                              # one list for the lines of every sheet
                if k.startswith(s + ".lines[]"):
                    kk = "LINE" + k[len(s + ".lines[]"):]
            paths[kk] |= set(v)
    paths[""] |= set(ROOT_FIELDS)
    for v in paths.values():
        words |= {w for w in v if w.replace("_", "").isalnum()}
    # v2.1: the fields of the risk block are fields only inside it. Left in `words` they would be accepted under any
    # path (`cover.rating`, `dcf.impact`), which would loosen the unknown-field stop for the rest of the model.
    words -= RISK_ONLY
    words -= SCENARIOS_ONLY                               # v2.2: the same for the scenarios block
    words -= PROPERTY_ONLY                                # v2.3: and for the draft's property depreciation
    return {"paths": {k: sorted(v) for k, v in sorted(paths.items())}, "words": sorted(words), "any": ANY}


def main(argv):
    check = "--check" in argv
    models = [a for a in argv if not a.startswith("--")]
    with tempfile.TemporaryDirectory() as tmp:
        if not models:
            models = [os.path.join(SKILL, "references", "examples", "GD.model.yaml"),
                      os.path.join(SKILL, "references", "assumptions.yaml")] + demo_drafts(tmp)
        new = build(models)
    if check:
        with open(OUT, encoding="utf-8") as fh:
            old = json.load(fh)
        lost = [f"{p}.{k}" for p, ks in new["paths"].items() for k in ks if k not in old["paths"].get(p, [])]
        lost += [f"word {w}" for w in new["words"] if w not in old["words"]]
        print("model_fields.json is current" if not lost else
              "model_fields.json lacks: " + ", ".join(lost[:40]) + "; run tests/model_fields.py")
        return 1 if lost else 0
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(new, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"wrote {OUT}: {len(new['paths'])} paths, {sum(len(v) for v in new['paths'].values())} fields, "
          f"{len(new['words'])} words")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
