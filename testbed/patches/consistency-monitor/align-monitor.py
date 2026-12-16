#!/usr/bin/env python3
"""Align consistency-monitor log lines with props.py stale-read windows.

For each client it prints, in seconds since the trial's workload_start:
  - the first and last I1 / I1-async / I2 line in that client's ceph-fuse log, and their counts;
  - the start and length of each stale window props.py found for that client.

  python3 align_monitor.py runs/mon/<trial>/ [runs/mon/<trial2>/ ...]

Run props.py on the trial first; this script reads its props.json.
"""
import datetime
import glob
import json
import os
import re
import sys

TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+)([+-]\d{4})")
KINDS = (("I1 violation", "I1"), ("I1-async", "I1-async"), ("I2 violation", "I2"))


def origin_ns(d):
    with open(os.path.join(d, "events.jsonl")) as f:
        for line in f:
            e = json.loads(line)
            if e.get("ev") == "workload_start":
                return e["t"]
    sys.exit("%s: no workload_start event in events.jsonl" % d)


def log_ts_ns(line):
    m = TS.match(line)
    if not m:
        return None
    frac_digits = m.group(1).split(".")[1]
    stamp = m.group(1).split(".")[0] + "." + (frac_digits + "000000")[:6] + m.group(2)
    dt = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%f%z")
    return int(dt.timestamp() * 1e9)


def monitor_events(d, t0):
    out = {}
    for path in sorted(glob.glob(os.path.join(d, "*-ceph-fuse.log"))):
        client = os.path.basename(path)[: -len("-ceph-fuse.log")]
        ev = {k: [] for _, k in KINDS}
        with open(path, errors="replace") as f:
            for line in f:
                if "consistency-monitor" not in line:
                    continue
                for needle, k in KINDS:
                    if needle in line:
                        t = log_ts_ns(line)
                        if t is not None:
                            ev[k].append(round((t - t0) / 1e9, 3))
                        break
        out[client] = ev
    return out


def main(dirs):
    for d in dirs:
        d = d.rstrip("/")
        pj = os.path.join(d, "props.json")
        if not os.path.exists(pj):
            print("%s: run props.py on this trial first" % d)
            continue
        t0 = origin_ns(d)
        with open(pj) as f:
            props = json.load(f)
        windows = props.get("windows") or []
        mon = monitor_events(d, t0)
        print("== %s" % os.path.basename(d))
        clients = sorted(set(mon) | {w["client"] for w in windows})
        for c in clients:
            print("  %s" % c)
            for k, ts in mon.get(c, {}).items():
                if ts:
                    print("    %-9s n=%-6d first %8.3fs  last %8.3fs" % (k, len(ts), ts[0], ts[-1]))
                else:
                    print("    %-9s n=0" % k)
            for w in sorted((w for w in windows if w["client"] == c), key=lambda w: w["start"]):
                print("    stale     %-7s start %8.3fs  dur %7.1fs%s" % (
                    w["path"], w["start"], w["dur_s"], " (censored)" if w.get("censored") else ""))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
