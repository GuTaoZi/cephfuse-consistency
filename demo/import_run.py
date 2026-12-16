#!/usr/bin/env python3
"""Copy what a replay needs from a raw testbed run into demo/runs/.

    python3 demo/import_run.py testbed/runs/<trial> NAME

Writes demo/runs/NAME.jsonl.gz, the run's history in fscheck's format, and
demo/runs/NAME.extra.json with what that format leaves out: the trial's settings, the harness
events, and the readers' stat() calls (each mapped to the version whose mtime it reported).
Raw runs are not in git (testbed/runs/ is ignored), so the copies are what the replay builds from.
"""
import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "checker"))
from fscheck.cli import load  # noqa: E402

TRIAL_KEYS = ("trial", "fault", "fault_at", "fault_dur", "writer", "readers", "writer_interval",
              "reader_interval", "paths", "duration", "session_timeout", "client_oc", "ceph_tag", "kernel")


def jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Copy a raw testbed run into demo/runs/ for the replay.")
    ap.add_argument("run", help="raw run directory (testbed/runs/<trial>)")
    ap.add_argument("name", help="name of the copies in demo/runs/")
    a = ap.parse_args(argv)

    h = load(a.run)
    out = os.path.join(HERE, "runs")
    os.makedirs(out, exist_ok=True)
    h.dump(os.path.join(out, a.name + ".jsonl.gz"))

    def rel(t):
        return round((t - h.origin) / 1e9, 4)

    # stat() reports an mtime, not a version: name the write that set it
    by_mtime = {}
    for p in glob.glob(os.path.join(a.run, "init*.jsonl")) + glob.glob(os.path.join(a.run, "writer*.jsonl")):
        for r in jsonl(p):
            if r.get("op") == "write" and "mtime" in r:
                by_mtime[r["mtime"]] = r["v"]
    stat = {}
    for p in sorted(glob.glob(os.path.join(a.run, "reader-*.jsonl"))):
        for r in jsonl(p):
            if r.get("op") == "read" and r.get("path") == "stat" and r.get("ok"):
                stat.setdefault(r["host"], []).append([rel(r["t0"]), rel(r["t1"]), by_mtime.get(r["mtime"])])

    events = []
    if os.path.exists(os.path.join(a.run, "events.jsonl")):
        for e in jsonl(os.path.join(a.run, "events.jsonl")):
            events.append([rel(e.pop("t")), e.pop("ev"), e])
    with open(os.path.join(a.run, "trial.json")) as f:
        trial = {k: v for k, v in json.load(f).items() if k in TRIAL_KEYS}

    with open(os.path.join(out, a.name + ".extra.json"), "w") as f:
        json.dump({"trial": trial, "events": events, "stat": stat}, f, separators=(",", ":"))
    print("wrote demo/runs/%s.jsonl.gz (%d writes, %d reads) and %s.extra.json (%d stat calls)" % (
        a.name, len(h.writes), len(h.reads), a.name, sum(map(len, stat.values()))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
