"""Where a run stands, read from its files, and the next command. Use it to resume a run that stopped.

    python scripts/next_step.py RUN_DIR          (RUN_DIR is runs/TICKER)

Prints one line per finished step, then NEXT: and what to do. It only reads files; it changes nothing.
"""
import json
import os
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))


def forecast_gaps(m):
    """Lines that still need a forecast call (what draft_model.py listed), and whether the revenue build is done."""
    gaps = []
    for sec in ("income_statement", "balance_sheet"):
        for ln in m.get(sec, {}).get("lines", []):
            if ln.get("header") or ln.get("role") == "cash" or any(k in ln for k in ("sum", "formula", "forecast")):
                continue
            gaps.append(f"{sec}: {ln['name']}")
    rev = [ln for ln in m.get("revenue", {}).get("lines", []) if not ln.get("header")]
    drafted = any("draft default" in str((ln.get("param") or {}).get("reason", "")) for ln in rev)
    revenue_done = (len(rev) > 1 or any("forecast" in ln or "sum" in ln for ln in rev)) and not drafted
    return gaps, revenue_done


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    rd = argv[1].rstrip("/")
    t = os.path.basename(rd).upper()
    s = f"python {HERE}"
    data, model = os.path.join(rd, "data"), os.path.join(rd, "model.yaml")
    xlsx = os.path.join(rd, f"{t} model.xlsx")
    checks = os.path.join(rd, f"{t} model.checks.json")
    say = []

    if not os.path.exists(os.path.join(data, "pull.json")):
        if os.path.isdir(os.path.join(data, ".cache")):
            args = None
            try:                                   # the last pull's own arguments, from the run log
                with open(os.path.join(rd, "run_log.jsonl"), encoding="utf-8") as fh:
                    for ln in fh:
                        rec = json.loads(ln)
                        if rec.get("script") == "pull_data":
                            args = rec.get("args")
            except (OSError, ValueError):
                pass
            cmd = " ".join(f'"{x}"' if " " in x else x for x in args) if args else \
                f"{t} {data} --source live --peers <the same peers>"
            print(f"NEXT: step 1 is part done. Run the same pull_data.py command again (it carries on):\n"
                  f"  {s}/pull_data.py {cmd}")
        else:
            print(f"NEXT: step 1, get the data:\n  {s}/pull_data.py {t} {data}")
        return 0
    say.append("step 1 done: data in " + data)

    if not os.path.exists(model):
        print("\n".join(say) + f"\nNEXT: step 2, draft the model file:\n  {s}/draft_model.py {data} {model}")
        return 0
    dec = os.path.join(rd, "decisions.yaml")
    uses_dec = os.path.exists(dec) and os.path.exists(os.path.join(rd, "model.draft.yaml"))
    if uses_dec and os.path.getmtime(dec) > os.path.getmtime(model):     # v1.2: compile the latest calls first
        import compile_model
        if compile_model.main([rd]) != 0:
            print("NEXT: fix decisions.yaml (the error above), then run this again")
            return 0
    with open(model, encoding="utf-8") as fh:
        m = yaml.safe_load(fh)
    say.append("step 2 done: model file " + model)
    review = bool(m.get("review_mode"))
    gaps, revenue_done = forecast_gaps(m)

    if not revenue_done:
        where = (f"in {dec}, then:\n  {s}/compile_model.py {rd} --check" if uses_dec else "in " + model)
        print("\n".join(say) + "\nNEXT: step 3, the revenue build (SKILL.md step 3), " + where)
        return 0
    say.append("step 3 done: revenue build")
    if review and not m.get("stop_1_approved"):
        print("\n".join(say) + "\nNEXT: review mode, STOP 1: send the revenue workbook and table; wait for approval")
        return 0

    status, facts = None, {}
    if os.path.exists(checks) and os.path.getmtime(checks) >= os.path.getmtime(model):
        with open(checks, encoding="utf-8") as fh:
            rep = json.load(fh)
        status, facts = rep.get("status", ""), rep.get("facts", {})
    if gaps or not status or not (status.startswith("PASSED") or status.startswith("UNVERIFIED")):
        left = f"{len(gaps)} line(s) still need a forecast (first: {gaps[0]}); " if gaps else ""
        last = f"last check: {status}; " if status else ""
        if uses_dec:
            print("\n".join(say) + f"\nNEXT: step 4. {left}{last}edit {dec}, then run:\n"
                  f"  {s}/compile_model.py {rd} --check")
            return 0
        todo = "fill the model file, then run" if gaps else "run"
        print("\n".join(say) + f"\nNEXT: step 4. {left}{last}{todo}:\n"
              f"  {s}/verify_model.py {model} \"{xlsx}\" --no-scenarios")
        return 0
    say.append(f"step 4 done: {status}")
    if review and not m.get("stop_2_approved"):
        print("\n".join(say) + "\nNEXT: review mode, STOP 2: send the workbook and checker report; wait for approval")
        return 0

    has_switches = "switch:" in yaml.safe_dump(m)
    scen_done = "All bull / all bear value" in facts or (status.startswith("UNVERIFIED") and has_switches)
    if not scen_done:
        import glob
        risk_files = sorted(glob.glob(os.path.join(data, "risk_10-K_*.md")))
        risk = ""                                  # v2.1: the risk profile is written before the full check
        if risk_files and not m.get("risk"):
            risk = (f" and the risk profile (the `risk:` block of {dec if uses_dec else model}, from "
                    f"{risk_files[-1]}; SKILL.md step 5)")
        if has_switches and not m.get("scenarios"):          # v2.2: so are the probabilities of the three cases
            risk += (f" and the scenario probabilities (the `scenarios:` block of {dec if uses_dec else model}; "
                     f"SKILL.md step 5)")
        print("\n".join(say) + f"\nNEXT: step 5, scenario switches (rule 0.10){risk}, then:\n"
              + (f"  {s}/compile_model.py {rd} --full" if uses_dec else f"  {s}/verify_model.py {model} \"{xlsx}\"")
              + "\n  (on NOT DONE, run it again; finished runs are kept)")
        return 0
    print("\n".join(say) + f"\nNEXT: step 6, deliver \"{xlsx}\" and \"{checks[:-5]}.md\" with the summary")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
