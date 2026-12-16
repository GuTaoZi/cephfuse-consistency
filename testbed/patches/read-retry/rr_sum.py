#!/usr/bin/env python3
"""Summarise read-retry trials: per trial, content reads, phantom reads (garbage/zero) and how
many of them are "misplaced-block" reads: one contiguous bad region of <= 2 blocks (the newest
block landed at the start of a FUSE request, usually not block-aligned) with all other blocks ok.
  python3 rr_sum.py [--md] runs/rr/<trial> ...   (one row per trial, then totals per trial-name group)"""
import collections, glob, json, os, sys

def trial(d):
    ev = [json.loads(l) for l in open(os.path.join(d, "events.jsonl"))]
    t = {e["ev"]: e["t"] for e in ev}
    dur = (t["workload_stop"] - t["workload_start"]) / 1e9
    meta = json.load(open(os.path.join(d, "trial.json")))
    reads = phantom = misplaced = other = zero = 0
    per = collections.Counter()
    for f in sorted(glob.glob(os.path.join(d, "reader-*.jsonl"))):
        for l in open(f):
            r = json.loads(l)
            if r.get("path") not in ("fd", "reopen") or "kind" not in r:
                continue
            reads += 1
            if r["kind"] not in ("zero", "garbage"):
                continue
            phantom += 1
            zero += r["kind"] == "zero"
            segs = r["map"]["blocks"]
            bad = [s for s in segs if s[2] != "ok"]
            if r["kind"] == "garbage" and bad and bad[-1][1] - bad[0][0] <= 2 and \
               all(s[2] == "ok" for s in segs if s not in bad) and \
               bad == [s for s in segs if bad[0][0] <= s[0] < bad[-1][1]]:
                misplaced += 1
                per["%s/%s" % (f.split("reader-")[1][:-6], r["path"])] += 1
            else:
                other += 1
    img = os.path.join(d, "client-image.txt")
    tag = open(img).readline().strip().split(":")[-1] if os.path.exists(img) else meta["ceph_tag"]
    if meta.get("kernel_clients"):
        arm = tag + " kernel client (" + meta["kernel_clients"] + ")"
    else:
        arm = tag + (" ceph-fuse no-pagecache" if meta.get("disable_pagecache") else " ceph-fuse pagecache")
    return dict(trial=os.path.basename(d), group=os.path.basename(d).rsplit("-", 2)[0], arm=arm, dur=dur, reads=reads, phantom=phantom,
                misplaced=misplaced, other=other, zero=zero, per=dict(per))

md = "--md" in sys.argv
if md:
    sys.argv.remove("--md")
rows = [trial(d.rstrip("/")) for d in sys.argv[1:] if "workload_stop" in open(d.rstrip("/") + "/events.jsonl").read()]
if md:
    print("| trial | arm | s | content reads | phantom | misplaced | other | misplaced/min | by reader/path |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| %s | %s | %.0f | %d | %d | %d | %d | %.1f | %s |" % (r["trial"], r["arm"], r["dur"], r["reads"],
              r["phantom"], r["misplaced"], r["other"], r["misplaced"] / r["dur"] * 60,
              ", ".join("%s %d" % kv for kv in sorted(r["per"].items())) or "-"))
else:
    print("%-34s %-28s %5s %6s %7s %9s %5s %7s  %s" % ("trial", "arm", "dur", "reads", "phantom",
          "misplaced", "other", "per_min", "by reader/path"))
    for r in rows:
        print("%-34s %-28s %5.0f %6d %7d %9d %5d %7.1f  %s" % (r["trial"], r["arm"], r["dur"], r["reads"],
              r["phantom"], r["misplaced"], r["other"], r["misplaced"] / r["dur"] * 60, r["per"]))

groups = collections.OrderedDict()
for r in rows:
    g = groups.setdefault((r["group"], r["arm"]), dict(n=0, dur=0, reads=0, misplaced=0, other=0, per=[]))
    g["n"] += 1; g["dur"] += r["dur"]; g["reads"] += r["reads"]; g["misplaced"] += r["misplaced"]
    g["other"] += r["other"]; g["per"].append(r["misplaced"])
if md:
    print("\n| group | arm | trials | content reads | misplaced (per trial) | other phantom | misplaced/min | % of reads |")
    print("|---|---|---|---|---|---|---|---|")
for (name, arm), g in groups.items():
    rate, pct = g["misplaced"] / g["dur"] * 60, 100.0 * g["misplaced"] / max(g["reads"], 1)
    if md:
        print("| %s | %s | %d | %d | %d (%s) | %d | %.1f | %.2f |" % (name, arm, g["n"], g["reads"], g["misplaced"],
              ", ".join(map(str, g["per"])), g["other"], rate, pct))
    else:
        print("TOTAL %-24s %-30s trials=%d reads=%d misplaced=%d %s other=%d per_min=%.1f pct=%.2f" % (
              name, arm, g["n"], g["reads"], g["misplaced"], g["per"], g["other"], rate, pct))
