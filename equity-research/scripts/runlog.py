"""Time each script call and append one line to RUN_DIR/run_log.jsonl, so a run's slow steps can be found.

Each line: {"script", "args", "start", "seconds", "exit"}. Logging never stops a script: any error here is ignored.
"""
import datetime as dt
import json
import os
import sys
import time

VERSION = "1.18"      # shown in every run_log line, the draft report and the checker report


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


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] == "--report":
        sys.exit(report(sys.argv[1]))
    if len(sys.argv) != 3:
        print('usage: python runlog.py RUN_DIR "step name"   or   python runlog.py RUN_DIR --report')
        sys.exit(2)
    mark(sys.argv[1], sys.argv[2])
    print(f"logged: {sys.argv[2]}")
