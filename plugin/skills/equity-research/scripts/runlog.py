"""Time each script call and append one line to RUN_DIR/run_log.jsonl, so a run's slow steps can be found.

Each line: {"script", "args", "start", "seconds", "exit"}. Logging never stops a script: any error here is ignored.
"""
import datetime as dt
import json
import os
import sys
import time

VERSION = "2.5.3"  # shown in every run_log line, the draft report and the checker report


def timed(name, main, run_dir):
    t0, start = time.monotonic(), dt.datetime.now().isoformat(timespec="seconds")
    code = 1
    try:
        code = main()
        return code
    finally:
        try:
            if run_dir and os.path.isdir(run_dir):
                rec = {"script": name, "version": VERSION, "args": sys.argv[1:], "start": start,
                       "seconds": round(time.monotonic() - t0, 2), "exit": code}
                with open(os.path.join(run_dir, "run_log.jsonl"), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
        except Exception:      # noqa: BLE001 - timing is best effort
            pass


def mark(run_dir, step):
    """A step marker Claude writes between scripts (research done, revenue done, ...), so the log splits the time
    Claude spends between scripts: python SKILL/scripts/runlog.py runs/TICKER "research done"."""
    os.makedirs(run_dir, exist_ok=True)
    with open(os.path.join(run_dir, "run_log.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"step": step, "version": VERSION, "start": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")


def report(run_dir):
    """v1.2.1: a table of the run in time order, splitting Claude's own time (the gap before each entry) from the
    scripts' time, so the slow calls show: python SKILL/scripts/runlog.py runs/TICKER --report"""
    path = os.path.join(run_dir, "run_log.jsonl")
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    r = json.loads(ln)
                    r["_t"] = dt.datetime.fromisoformat(r["start"])
                    rows.append(r)
                except (ValueError, KeyError):
                    continue
    except OSError:
        print(f"no log at {path}")
        return 1
    if not rows:
        print("log is empty")
        return 1
    rows.sort(key=lambda r: r["_t"])
    out = []                                     # v1.7: the table is written whole, total row included
    try:
        return _table(rows, out.append)
    finally:
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()


def _table(rows, print):                         # noqa: A002
    print("| Step or script | Started | Claude before it (min) | Script (s) |\n|---|---|---|---|")
    busy_until, tc, tsc = rows[0]["_t"], 0.0, 0.0
    for r in rows:
        gap = max(0.0, (r["_t"] - busy_until).total_seconds()) / 60
        sec = r.get("seconds", 0) if "script" in r else 0.0
        end = r["_t"] + dt.timedelta(seconds=r.get("seconds", 0))
        tc += gap
        if end > busy_until:                     # a script called by another (the checker inside compile) overlaps
            tsc += max(0.0, (end - max(r["_t"], busy_until)).total_seconds()) / 60
            busy_until = end
        name = str(r.get("step") or r.get("script", "?")).replace("|", "/").replace("\n", " ")
        print(f"| {name} | {r['_t'].strftime('%H:%M:%S')} | {gap:.1f} | {f'{sec:.0f}' if 'script' in r else ''} |")
    wall = (max(busy_until, rows[-1]["_t"]) - rows[0]["_t"]).total_seconds() / 60
    print(f"| **Total** | {wall:.1f} min start to end | **{tc:.1f}** | **{tsc * 60:.0f}** |")
    return 0


EVIDENCE_KEEP = (".yaml", ".json", ".jsonl", ".md", ".txt", ".xlsx", ".csv")
EVIDENCE_SKIP = (".tmp.xlsx", ".formulas.tmp.xlsx", ".evidence.zip", ".out", ".log", ".tmp")


def _no_contact(text):
    """The run log keeps each script's arguments. A contact given as --user-agent (a name and an email address) is
    the person's own: it is taken out of the copy that goes into the bundle."""
    out = []
    for ln in text.splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        args = r.get("args")
        if isinstance(args, list):
            clean, skip = [], False
            for a in args:
                if skip:
                    clean.append("<removed>")
                    skip = False
                elif str(a) == "--user-agent":
                    clean.append(a)
                    skip = True
                elif str(a).startswith("--user-agent="):
                    clean.append("--user-agent=<removed>")
                else:
                    clean.append(a)
            r["args"] = clean
        out.append(json.dumps(r))
    return "\n".join(out) + "\n"


def evidence(run_dir):
    """v1.21 (outside review of v1.18): the published example workbooks could not be rebuilt, because the inputs
    behind them stayed in the session that made them. This writes `<TICKER> model.evidence.zip` beside the
    workbook: the data as pulled (statements, facts, prices, notes, releases), the draft, the decisions, the
    compiled model, the filing extract, the checker's report as JSON and as text, the run log and the build
    version, each file with its SHA-256 in MANIFEST.json. Unzip it and run `compile_model.py FOLDER --full` with
    the same build to get the same workbook: python SKILL/scripts/runlog.py runs/TICKER --evidence"""
    import hashlib
    import zipfile
    if not os.path.isdir(run_dir):
        print(f"no run folder at {run_dir}")
        return 1
    files = []
    for root, dirs, names in os.walk(run_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for n in sorted(names):
            rel = os.path.relpath(os.path.join(root, n), run_dir)
            if n.startswith(".") or n.endswith(EVIDENCE_SKIP) or not n.endswith(EVIDENCE_KEEP):
                continue
            files.append(rel)
    need = [f for f in ("decisions.yaml", "model.yaml") if f not in files]
    if need:
        print(f"not written: {run_dir} has no {' or '.join(need)} yet (compile the model first)")
        return 1
    book = next((f for f in files if f.endswith(" model.xlsx")), None)
    stem = book[:-5] if book else "model"
    status, asof = "", ""
    try:
        with open(os.path.join(run_dir, stem + ".checks.json"), encoding="utf-8") as fh:
            rep = json.load(fh)
        status = str(rep.get("status", ""))
    except (OSError, ValueError):
        status = "no checker report in the folder: the workbook was not checked"
    try:
        with open(os.path.join(run_dir, "model.yaml"), encoding="utf-8") as fh:
            for ln in fh:
                if ln.strip().startswith("valuation_date:"):
                    asof = ln.split(":", 1)[1].strip().strip("'\"")
                    break
    except OSError:
        pass
    out = os.path.join(run_dir, stem + ".evidence.zip")
    manifest = {"skill_version": VERSION, "created": dt.datetime.now().isoformat(timespec="seconds"),
                "workbook": book, "valuation_date": asof, "checker_status": status,
                "rebuild": "unzip, then: python SKILL/scripts/compile_model.py FOLDER --full (same build version)",
                "files": {}}
    with zipfile.ZipFile(out + ".tmp", "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            with open(os.path.join(run_dir, rel), "rb") as fh:
                data = fh.read()
            if rel == "run_log.jsonl":
                data = _no_contact(data.decode("utf-8", "replace")).encode("utf-8")
            manifest["files"][rel.replace(os.sep, "/")] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            z.writestr(rel.replace(os.sep, "/"), data)
        z.writestr("MANIFEST.json", json.dumps(manifest, indent=1))
    os.replace(out + ".tmp", out)
    print(f"wrote {out}: {len(files)} files, build {VERSION}"
          + (f", valued {asof}" if asof else "") + (f", {status}" if status else ""))
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] == "--report":
        sys.exit(report(sys.argv[1]))
    if len(sys.argv) == 3 and sys.argv[2] == "--evidence":
        sys.exit(evidence(sys.argv[1]))
    if len(sys.argv) != 3:
        print('usage: python runlog.py RUN_DIR "step name"   or   python runlog.py RUN_DIR --report   or   '
              'python runlog.py RUN_DIR --evidence')
        sys.exit(2)
    mark(sys.argv[1], sys.argv[2])
    print(f"logged: {sys.argv[2]}")
