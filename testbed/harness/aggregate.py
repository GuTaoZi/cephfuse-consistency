#!/usr/bin/env python3
"""Aggregate repeated trials in runs/ by name prefix.

  python3 harness/aggregate.py stat-f2-reopen   # fault-free lock-in rate and onset (F2)
  python3 harness/aggregate.py stat-f4-evict    # silent-loss window after a partition (F4)
  python3 harness/aggregate.py zombie           # H3 results
"""
import json
import os
import statistics
import sys

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runs")


def trials(prefix):
    for d in sorted(os.listdir(ROOT)):
        p = os.path.join(ROOT, d)
        if d.startswith(prefix + "-") and os.path.isdir(p):
            yield d, p


def load(p):
    with open(p) as f:
        return [json.loads(l) for l in f if l.strip()]


def f2(prefix):
    rows, locked, onsets = [], 0, []
    n = 0
    for d, p in trials(prefix):
        sp = os.path.join(p, "summary.json")
        if not os.path.exists(sp):
            continue
        s = json.load(open(sp))
        for client, paths in s["readers"].items():
            r = paths.get("reopen")
            if not r or "setup_error" in r:
                continue
            n += 1
            cens = [w for w in r["stale_windows"] if w["censored"]]
            if cens:
                locked += 1
                onsets.append(cens[0]["start_s"])
            rows.append((d, client, r["stale_rate"], cens[0]["start_s"] if cens else None))
    for row in rows:
        print("%-40s %-8s stale_rate=%-6s lock-in onset=%s" % row)
    if n:
        print("\nlock-in: %d/%d reader-trials (%.0f%%); onset s: %s" % (
            locked, n, 100.0 * locked / n, sorted(round(x, 1) for x in onsets)))
        if onsets:
            print("onset median %.1fs, min %.1fs, max %.1fs" % (statistics.median(onsets), min(onsets), max(onsets)))


def f4(prefix):
    print("%-38s %8s %10s %10s %8s %s" % ("trial", "acked", "window_s", "lost", "v_final", "post-heal errors"))
    wins, losts = [], []
    for d, p in trials(prefix):
        evp, wp, sp = (os.path.join(p, x) for x in ("events.jsonl", "writer.jsonl", "summary.json"))
        if not (os.path.exists(evp) and os.path.exists(wp) and os.path.exists(sp)):
            continue
        ev = load(evp)
        fs = next((e["t"] for e in ev if e["ev"] == "fault_start"), None)
        fe = next((e["t"] for e in ev if e["ev"] == "fault_end"), None)
        if fs is None:
            continue
        w = [r for r in load(wp) if r.get("op") == "write"]
        ok_during = [r for r in w if r.get("ok") and fs <= r["t0"] < fe]
        window = (ok_during[-1]["t1"] - fs) / 1e9 if ok_during else 0.0
        s = json.load(open(sp))
        fin = s.get("final", {})
        errs = {}
        for r in w:
            if r["t0"] >= fe and not r.get("ok"):
                errs[r.get("err")] = errs.get(r.get("err"), 0) + 1
        wins.append(window)
        losts.append(fin.get("lost_acked_writes", 0))
        print("%-38s %8d %10.1f %10s %8s %s" % (d, len(ok_during), window, fin.get("lost_acked_writes"),
                                                 fin.get("v_final"), errs))
    if wins:
        print("\nsilent-loss window s: %s (median %.1f); lost acked writes: %s" % (
            [round(x, 1) for x in wins], statistics.median(wins), losts))


def zombie(prefix):
    for d, p in trials(prefix):
        rp = os.path.join(p, "result.json")
        if os.path.exists(rp):
            r = json.load(open(rp))
            print("%-36s mode=%-7s v_final=%-8s client2_last_acked=%-5s zombie_overwrite=%s" % (
                d, r["mode"], r["v_final"], r["client2_last_acked"], r["zombie_overwrite"]))
        else:
            print("%-36s (no result.json)" % d)


if __name__ == "__main__":
    pre = sys.argv[1] if len(sys.argv) > 1 else "stat-f2-reopen"
    if pre.startswith("stat-f4"):
        f4(pre)
    elif pre.startswith("zombie"):
        zombie(pre)
    else:
        f2(pre)
