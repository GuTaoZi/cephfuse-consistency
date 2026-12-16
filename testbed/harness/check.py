#!/usr/bin/env python3
"""Offline consistency checker for one trial directory (runs on the host).

Model: single writer, versions v = 1..N. A version is *committed* when its write's close()
returned (writer t1). A read that starts at t0 must return a version >= the newest version
committed before t0 (CephFS documents cross-client coherence stronger than close-to-open,
so this applies to every path; mmap is reported separately because the CephFS docs concede
it is not coherent across hosts).

For each (client, path) we report:
  stale_rate         stale reads / successful reads
  staleness age      t0 - commit time of the first version newer than the one returned
  visibility delay   for each version, first time a read returned >= v, minus its commit time
  stale windows      maximal runs of stale reads (start, duration, max version lag)
  recovery           heal -> first successful, non-stale read on that path
  blocked            ops slower than --blocked-ms, and error counts by errno
and for the trial: writer latency, lost acknowledged writes and missing creates in final.json.
"""
import argparse
import bisect
import collections
import json
import os
import statistics
import sys

CONTENT_PATHS = ("fd", "reopen", "mmap")


def load(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # torn last line if the process was killed
    return out


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round(p / 100.0 * (len(xs) - 1)))))
    return xs[k]


class Commits:
    """Sorted commit times for versions, with 'newest committed before t' queries."""

    def __init__(self, recs):
        ok = sorted((r["t1"], r["v"]) for r in recs if r.get("ok"))
        self.t = [x[0] for x in ok]
        self.v = [x[1] for x in ok]
        self.by_v = {v: t for t, v in ok}
        # running max so that out-of-order completion cannot make 'committed' go backwards
        run = 0
        self.vmax = []
        for v in self.v:
            run = max(run, v)
            self.vmax.append(run)

    def committed_before(self, t):
        i = bisect.bisect_left(self.t, t)
        return self.vmax[i - 1] if i > 0 else 0

    def next_commit_after_version(self, v):
        """Commit time of the smallest committed version > v (when v became stale)."""
        best = None
        for vv, tt in self.by_v.items():
            if vv > v and (best is None or vv < best[0]):
                best = (vv, tt)
        return best[1] if best else None


def contiguous_prefix(creates):
    ok = {r["v"]: r["t1"] for r in creates if r.get("ok")}
    out, v = [], 1
    while v in ok:
        out.append({"v": v, "t1": ok[v], "ok": True})
        v += 1
    return out


def phase_of(t, faults):
    for f in faults:
        if f["start"] <= t < f["end"]:
            return "fault"
    for f in faults:
        if t >= f["end"]:
            return "after"
    return "before"


def analyze_path(obs, commits, faults, t_origin, blocked_ns, mtime_to_v=None, first_mtime=None):
    res = collections.OrderedDict()
    ok_obs, errs = [], collections.Counter()
    blocked = []
    for o in obs:
        lat = o["t1"] - o["t0"]
        if lat >= blocked_ns:
            blocked.append({"start_s": (o["t0"] - t_origin) / 1e9, "dur_s": lat / 1e9,
                            "ok": o.get("ok"), "err": o.get("err")})
        if not o.get("ok"):
            errs[o.get("err", "?")] += 1
            continue
        if mtime_to_v is not None:  # stat path: map mtime -> version
            m = o.get("mtime")
            if m in mtime_to_v:
                o["v"] = mtime_to_v[m]
            elif first_mtime is not None and m is not None and m < first_mtime:
                o["v"] = 0
            else:
                o["v"] = None
                o["kind"] = "unmapped-mtime"
        ok_obs.append(o)

    corrupt = collections.Counter(o.get("kind") for o in ok_obs
                                  if o.get("kind") not in (None, "ok"))
    n_stale, ages, lags = 0, [], []
    windows, cur = [], None
    by_phase = collections.Counter()
    stale_by_phase = collections.Counter()
    for o in ok_obs:
        v = o.get("v")
        if v is None:
            continue
        need = commits.committed_before(o["t0"])
        ph = phase_of(o["t0"], faults)
        by_phase[ph] += 1
        o["stale"] = v < need
        if o["stale"]:
            n_stale += 1
            stale_by_phase[ph] += 1
            since = commits.next_commit_after_version(v)
            age = (o["t0"] - since) / 1e9 if since else None
            if age is not None:
                ages.append(age)
            lags.append(need - v)
            if cur is None:
                cur = {"t0": o["t0"], "t_last": o["t1"], "max_lag": need - v, "n": 1,
                       "phase": ph, "max_age_s": age or 0}
            else:
                cur["t_last"] = o["t1"]
                cur["max_lag"] = max(cur["max_lag"], need - v)
                cur["max_age_s"] = max(cur["max_age_s"], age or 0)
                cur["n"] += 1
        elif cur is not None:
            cur["t_end"] = o["t0"]
            windows.append(cur)
            cur = None
    if cur is not None:
        cur["t_end"] = None  # still stale at end of trial (censored)
        windows.append(cur)

    # per-version visibility delay
    vis = []
    never = 0
    reads_sorted = sorted((o["t1"], o["v"]) for o in ok_obs if o.get("v") is not None)
    max_seen_after = []  # suffix max of versions seen
    run = -1
    for t1, v in reversed(reads_sorted):
        run = max(run, v)
        max_seen_after.append((t1, run))
    max_seen_after.reverse()
    t1s = [x[0] for x in reads_sorted]
    for v, tc in sorted(commits.by_v.items()):
        if not reads_sorted or tc > reads_sorted[-1][0]:
            continue  # committed after the last read of this path
        # first read finishing after commit that returned >= v
        i = bisect.bisect_left(t1s, tc)
        found = None
        for j in range(i, len(reads_sorted)):
            if reads_sorted[j][1] >= v:
                found = reads_sorted[j][0]
                break
            if max_seen_after[j][1] < v:
                break
        if found is None:
            never += 1
        else:
            vis.append((found - tc) / 1e9)

    n_ok = len(ok_obs)
    res["reads_ok"] = n_ok
    res["errors"] = dict(errs)
    res["stale"] = n_stale
    res["stale_rate"] = round(n_stale / n_ok, 4) if n_ok else None
    res["stale_rate_by_phase"] = {p: round(stale_by_phase[p] / by_phase[p], 4)
                                  for p in by_phase if by_phase[p]}
    res["corrupt"] = dict(corrupt)
    res["staleness_age_s"] = {"p50": pct(ages, 50), "p99": pct(ages, 99),
                              "max": max(ages) if ages else None}
    res["max_version_lag"] = max(lags) if lags else 0
    res["visibility_delay_s"] = {"p50": pct(vis, 50), "p99": pct(vis, 99),
                                 "max": max(vis) if vis else None, "never_seen": never}
    res["stale_windows"] = [{
        "start_s": round((w["t0"] - t_origin) / 1e9, 3),
        "dur_s": round(((w["t_end"] or w["t_last"]) - w["t0"]) / 1e9, 3),
        "censored": w["t_end"] is None, "reads": w["n"], "max_lag": w["max_lag"],
        "max_age_s": round(w["max_age_s"], 3), "phase": w["phase"]} for w in windows]
    res["blocked_ops"] = blocked[:50]
    rec = []
    for f in faults:
        first_ok = next((o for o in ok_obs if o["t0"] >= f["end"]), None)
        first_fresh = next((o for o in ok_obs if o["t0"] >= f["end"] and o.get("v") is not None
                            and not o.get("stale")), None)
        # ops that were in flight at heal and completed later
        rec.append({"fault": f["kind"],
                    "heal_to_first_ok_s": round((first_ok["t1"] - f["end"]) / 1e9, 3) if first_ok else None,
                    "heal_to_first_fresh_s": round((first_fresh["t1"] - f["end"]) / 1e9, 3) if first_fresh else None})
    res["recovery"] = rec
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trial_dir")
    ap.add_argument("--blocked-ms", type=float, default=1000)
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    d = a.trial_dir
    blocked_ns = int(a.blocked_ms * 1e6)

    meta = json.load(open(os.path.join(d, "trial.json"))) if os.path.exists(os.path.join(d, "trial.json")) else {}
    events = load(os.path.join(d, "events.jsonl"))
    t_origin = next((e["t"] for e in events if e.get("ev") == "workload_start"), None)
    faults = []
    starts = {}
    for e in events:
        if e.get("ev") == "fault_start":
            starts[e["id"]] = e
        elif e.get("ev") == "fault_end" and e["id"] in starts:
            s = starts.pop(e["id"])
            faults.append({"kind": s["kind"], "target": s.get("target"), "start": s["t"], "end": e["t"]})

    writer = load(os.path.join(d, "writer.jsonl"))
    writes = [r for r in writer if r.get("op") == "write"]
    creates = [r for r in writer if r.get("op") == "create"]
    if t_origin is None:
        t_origin = min((r["t0"] for r in writes), default=0)
    wc = Commits(writes)
    cc = Commits(contiguous_prefix(creates))
    mtime_to_v = {r["mtime"]: r["v"] for r in writes if r.get("ok") and "mtime" in r}
    first_mtime = min(mtime_to_v) if mtime_to_v else None

    summary = collections.OrderedDict()
    summary["trial"] = meta
    summary["faults"] = [{"kind": f["kind"], "target": f["target"],
                          "start_s": round((f["start"] - t_origin) / 1e9, 3),
                          "dur_s": round((f["end"] - f["start"]) / 1e9, 3)} for f in faults]
    wl = [(r["t1"] - r["t0"]) / 1e9 for r in writes]
    summary["writer"] = {
        "writes": len(writes), "ok": sum(1 for r in writes if r.get("ok")),
        "errors": dict(collections.Counter(r.get("err") or r.get("close") for r in writes if not r.get("ok"))),
        "latency_s": {"p50": pct(wl, 50), "p99": pct(wl, 99), "max": max(wl) if wl else None},
        "creates_ok": sum(1 for r in creates if r.get("ok")),
        "slow_writes": [{"v": r["v"], "start_s": round((r["t0"] - t_origin) / 1e9, 3),
                         "dur_s": round((r["t1"] - r["t0"]) / 1e9, 3)}
                        for r in writes if r["t1"] - r["t0"] >= blocked_ns][:50],
    }

    readers = {}
    for fn in sorted(os.listdir(d)):
        if fn.startswith("reader-") and fn.endswith(".jsonl"):
            client = fn[len("reader-"):-len(".jsonl")]
            allrecs = load(os.path.join(d, fn))
            recs = [r for r in allrecs if r.get("op") == "read"]
            by_path = collections.defaultdict(list)
            for r in recs:
                by_path[r["path"]].append(r)
            readers[client] = collections.OrderedDict()
            for r in allrecs:
                if r.get("op") == "setup_error":
                    readers[client][r["path"]] = {"setup_error": r.get("err")}
            for path in ("fd", "reopen", "mmap", "stat", "readdir", "lookup"):
                if path not in by_path:
                    continue
                obs = sorted(by_path[path], key=lambda r: r["t0"])
                if path in ("readdir", "lookup"):
                    readers[client][path] = analyze_path(obs, cc, faults, t_origin, blocked_ns)
                elif path == "stat":
                    readers[client][path] = analyze_path(obs, wc, faults, t_origin, blocked_ns,
                                                         mtime_to_v, first_mtime)
                else:
                    readers[client][path] = analyze_path(obs, wc, faults, t_origin, blocked_ns)
    summary["readers"] = readers

    final_p = os.path.join(d, "final.json")
    if os.path.exists(final_p):
        fin = json.load(open(final_p))
        last_ok = max((r["v"] for r in writes if r.get("ok")), default=0)
        lost = [r["v"] for r in writes if r.get("ok") and fin.get("v") is not None and r["v"] > fin["v"]]
        present = set(fin.get("files", []))
        missing = [r["v"] for r in creates if r.get("ok") and ("f%06d" % r["v"]) not in present]
        summary["final"] = {"v_final": fin.get("v"), "kind": fin.get("kind"), "last_ok_write": last_ok,
                            "lost_acked_writes": len(lost), "missing_creates": len(missing),
                            "missing_create_versions": missing[:20]}

    with open(os.path.join(d, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    if not a.quiet:
        print_table(summary)


def fmt(x, nd=3):
    if x is None:
        return "-"
    if isinstance(x, float):
        return ("%." + str(nd) + "f") % x
    return str(x)


def print_table(s):
    t = s.get("trial", {})
    print("trial: %s  fault=%s target=%s" % (t.get("name"), t.get("fault"), t.get("target")))
    for f in s["faults"]:
        print("  fault %-12s on %-8s at %6.1fs for %6.1fs" % (f["kind"], f["target"], f["start_s"], f["dur_s"]))
    w = s["writer"]
    print("writer: %d/%d ok, latency p50=%s max=%s, slow=%d, errors=%s" % (
        w["ok"], w["writes"], fmt(w["latency_s"]["p50"]), fmt(w["latency_s"]["max"]),
        len(w["slow_writes"]), w["errors"] or "{}"))
    hdr = "%-8s %-7s %6s %6s %7s %8s %8s %9s %8s %6s %s" % (
        "client", "path", "reads", "stale", "rate", "age_max", "vis_p99", "vis_max", "never", "errs", "recovery(heal->fresh)")
    print(hdr)
    for c, paths in s["readers"].items():
        for p, r in paths.items():
            if "setup_error" in r:
                print("%-8s %-7s setup failed: %s" % (c, p, r["setup_error"]))
                continue
            rec = ",".join(fmt(x["heal_to_first_fresh_s"], 1) for x in r["recovery"]) or "-"
            print("%-8s %-7s %6d %6d %7s %8s %8s %9s %8s %6d %s%s" % (
                c, p, r["reads_ok"], r["stale"], fmt(r["stale_rate"]), fmt(r["staleness_age_s"]["max"], 2),
                fmt(r["visibility_delay_s"]["p99"], 2), fmt(r["visibility_delay_s"]["max"], 2),
                r["visibility_delay_s"]["never_seen"], sum(r["errors"].values()), rec,
                ("  corrupt=%s" % r["corrupt"]) if r["corrupt"] else ""))
    if "final" in s:
        f = s["final"]
        print("final: v=%s (last acked %s) lost_acked_writes=%d missing_creates=%d" % (
            f["v_final"], f["last_ok_write"], f["lost_acked_writes"], f["missing_creates"]))


if __name__ == "__main__":
    main()
