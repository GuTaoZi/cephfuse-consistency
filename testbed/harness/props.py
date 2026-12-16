#!/usr/bin/env python3
"""P1-P4 checker: decides from client histories alone whether one trial satisfied the
proposal's properties (section 3.1). It never looks at server state.

  P1  per-client session guarantees: monotonic reads (a read that starts after another read
      on the same client completed never returns an older version) and read-your-writes
      (a read on the writer's client returns at least the newest version that client's
      write() returned before the read began).
  P2  close-to-open: a read through a file opened after the writer's close() returned
      returns that version or a newer one. Applies to the 'reopen' path (open per read).
  P3  real-time freshness, the non-overlapping part of linearizability: a read returns at
      least the newest version whose write() returned before the read began.
  P4  durability: the final state is not older than the newest version whose fsync()
      returned (lost, or overwritten by a write that started earlier); acknowledged writes
      (write() and close() returned) missing from the final state are listed, with whether
      the writer saw any error afterwards.
  torn  a read mixing versions is a violation only if no write overlapped it in time.
  phantom  a read returning data no write produced: all-zero blocks (kind zero) or bytes that
      are not the stamped blocks of any version (kind garbage). Counted two ways: strict (every
      such read) and lenient (only reads that no write overlapped in time, t0..t1). Phantom
      reads carry no version, so they are not checked for P1-P3.

Append mode (run_trial.py --writer-mode append): the file holds versions 1..N in order and a
read reports k, the number of complete versions in the prefix it saw, as its version, so
P1-P3 compare k against the versions acknowledged before the read. A short read (valid data
ending inside version k+1) is no violation in itself and is checked on its k; it is counted
under "short". Overwrite-mode short reads carry no version and are only counted.

"Newer" means acknowledged later, so histories with one writer at a time but several writers
(e.g. zombie.py) are ordered correctly. mmap reads are checked but classified as documented
exception E3 (CephFS: multi-host mmap is not coherent). One writer at a time makes P2 imply
P3, so each stale read is also labelled with the weakest property it breaks.

  python3 harness/props.py runs/<trial> [runs/<trial> ...]   # one line per trial
  python3 harness/props.py runs/<trial> --detail              # witnesses and windows
  (both write runs/<trial>/props.json)
"""
import argparse
import bisect
import collections
import json
import os
import sys

CONTENT = ("fd", "reopen", "mmap")
DOCUMENTED = {"mmap": "E3"}
PHANTOM = ("zero", "garbage")
NS = 1e9


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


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
                    pass  # torn last line of a killed process
    return out


class Acks:
    """Versions ordered by one kind of acknowledgement time."""

    def __init__(self, pairs):
        pairs = sorted((t, v) for t, v in pairs if t is not None)
        self.t = [t for t, _ in pairs]
        self.v = [v for _, v in pairs]
        self.at = {}
        for t, v in pairs:
            self.at.setdefault(v, t)

    def newest_before(self, t):
        """Version with the latest ack strictly before t, or None."""
        i = bisect.bisect_left(self.t, t)
        return self.v[i - 1] if i else None


class History:
    def __init__(self, d):
        self.dir = d
        self.meta = read_json(os.path.join(d, "trial.json"), {})
        ev = load(os.path.join(d, "events.jsonl"))
        self.origin = next((e["t"] for e in ev if e.get("ev") == "workload_start"), None)
        self.writes = []
        for fn in sorted(os.listdir(d)):
            if fn == "writer.jsonl" or (fn.startswith("writer-") and fn.endswith(".jsonl")):
                client = fn[len("writer-"):-len(".jsonl")] if fn != "writer.jsonl" else self.meta.get("writer", "writer")
                for r in load(os.path.join(d, fn)):
                    if r.get("op") == "write":
                        r["client"] = client
                        self.writes.append(r)
        self.reads = []
        for fn in sorted(os.listdir(d)):
            if fn.startswith("reader-") and fn.endswith(".jsonl"):
                client = fn[len("reader-"):-len(".jsonl")]
                for r in load(os.path.join(d, fn)):
                    if r.get("op") == "read" and r.get("path") in CONTENT:
                        r["client"] = client
                        self.reads.append(r)
        self.reads.sort(key=lambda r: r["t0"])
        self.final = read_json(os.path.join(d, "final.json"))
        if self.origin is None:
            ts = [r["t0"] for r in self.writes + self.reads]
            self.origin = min(ts) if ts else 0
        # acknowledgement kinds; logs without tw/tf fall back to the conservative close time
        self.w_ack = Acks((r.get("tw", r["t1"] if r.get("ok") else None), r["v"]) for r in self.writes)
        # close acknowledgements (P2); a writer that holds the file open (--hold-open) never closes
        self.c_ack = Acks((r["t1"] if r.get("ok") and r.get("close") != "held" else None, r["v"])
                          for r in self.writes)
        self.f_ack = Acks((r.get("tf"), r["v"]) for r in self.writes)
        # rank = order of first acknowledgement; unacknowledged versions rank by invocation
        first = {}
        for r in self.writes:
            t = r.get("tw", r["t1"] if r.get("ok") else None)
            first.setdefault(r["v"], (t if t is not None else r["t0"], r["t0"]))
        self.rank = {v: i for i, v in enumerate(sorted(first, key=lambda v: first[v]))}
        self.invoked = {r["v"]: r["t0"] for r in self.writes}
        self.writes_by_t0 = sorted(self.writes, key=lambda r: r["t0"])
        self.write_t0s = [w["t0"] for w in self.writes_by_t0]
        self.max_write_dur = max((r["t1"] - r["t0"] for r in self.writes), default=0)
        self.mode = self.meta.get("writer_mode") or ("append" if any("off" in w for w in self.writes) else "overwrite")
        self.write_of = {r["v"]: r for r in self.writes}
        self.by_off = sorted((r["off"], r.get("n", 0), r["v"]) for r in self.writes if "off" in r)

    def rel(self, t):
        return round((t - self.origin) / NS, 3) if t is not None else None

    def older(self, a, b):
        """Version a is older than version b."""
        if b is None:
            return False
        if a is None:
            return True
        return self.rank.get(a, -1) < self.rank.get(b, -1)

    def overlapping_writes(self, r):
        i = bisect.bisect_left(self.write_t0s, r["t0"] - self.max_write_dur)
        out = []
        for w in self.writes_by_t0[i:]:
            if w["t0"] > r["t1"]:
                break
            if w["t1"] >= r["t0"]:
                out.append(w)
        return out

    def overlaps_write(self, r):
        return bool(self.overlapping_writes(r))

    def version_at(self, off):
        """Append mode: the version whose write covered byte offset off, or None."""
        i = bisect.bisect_right(self.by_off, (off, float("inf"), float("inf")))
        if i and self.by_off[i - 1][0] <= off < self.by_off[i - 1][0] + self.by_off[i - 1][1]:
            return self.by_off[i - 1][2]
        return None

    def phantom_witness(self, r, overlapping):
        """What the read returned, and what the writer had done by then."""
        wit = {"client": r["client"], "path": r["path"], "t": self.rel(r["t0"]), "kind": r.get("kind"),
               "len": r.get("len"), "k": r.get("k"), "read_dur_ms": round((r["t1"] - r["t0"]) / 1e6, 3),
               "overlapping_writes": [w["v"] for w in overlapping]}
        for f in ("zero_off", "zero_blocks", "bad_off", "map"):
            if f in r:
                wit[f] = r[f]
        last = self.w_ack.newest_before(r["t0"])
        if last is not None:
            lw = self.write_of.get(last, {})
            wit.update(writer_newest_returned=last, writer_size_then=lw.get("size"),
                       writer_returned_ago_s=round((r["t0"] - self.w_ack.at[last]) / NS, 3))
        off = r.get("zero_off", r.get("bad_off"))
        zv = self.version_at(off) if off is not None else None
        if zv is not None:
            zw = self.write_of[zv]
            wit["bad_version"] = zv   # the version whose bytes came back as zeros/garbage
            for f, rf in (("t0", "t0"), ("write_returned", "tw"), ("closed", "t1")):
                if zw.get(rf) is not None:
                    wit["bad_version_%s_rel_s" % f] = round((zw[rf] - r["t0"]) / NS, 3)
        return wit


def check(h):
    writer_clients = {w["client"] for w in h.writes}
    viol = collections.defaultdict(list)       # property -> [witness]
    labels = collections.Counter()              # weakest property broken, per stale read
    per_path = collections.defaultdict(lambda: collections.Counter())
    flags = collections.defaultdict(list)       # (client, path) -> [(read, stale?)]
    phantom = {"strict": 0, "lenient": 0, "documented": 0}
    kinds = collections.Counter()

    # P1 monotonic reads: newest version among reads on the same client that completed earlier
    by_client = collections.defaultdict(list)
    for r in h.reads:
        if r.get("v") is not None and r["path"] not in DOCUMENTED:
            by_client[r["client"]].append(r)
    own_acks = {c: Acks((w.get("tw", w["t1"] if w.get("ok") else None), w["v"]) for w in h.writes if w["client"] == c)
                for c in writer_clients}
    mono_floor = {}
    for c, rs in by_client.items():
        done = sorted(rs, key=lambda r: r["t1"])
        j, best = 0, None
        for r in rs:                                # rs is in t0 order
            while j < len(done) and done[j]["t1"] < r["t0"]:
                if h.older(best, done[j]["v"]):
                    best = done[j]["v"]
                j += 1
            mono_floor[id(r)] = best

    for r in h.reads:
        key = (r["client"], r["path"])
        st = per_path[key]
        st["reads"] += 1
        kind = r.get("kind", "ok")
        if not r.get("err"):
            kinds[kind.split(":")[0]] += 1
        if not r.get("err") and kind in PHANTOM:
            st["phantom"] += 1
            flags[key].append((r, False))
            overlapping = h.overlapping_writes(r)
            if r["path"] in DOCUMENTED:
                phantom["documented"] += 1
                continue
            phantom["strict"] += 1
            if len(viol["phantom"]) < 3:
                viol["phantom"].append(h.phantom_witness(r, overlapping))
            if not overlapping:
                phantom["lenient"] += 1
                if len(viol["phantom-lenient"]) < 3:
                    viol["phantom-lenient"].append(h.phantom_witness(r, overlapping))
            continue
        if not r.get("err") and kind == "short":
            st["short"] += 1
        if r.get("err") or r.get("v") is None:     # nothing to check (overwrite-mode short: counted above)
            if r.get("err") or kind != "short":
                st["errors"] += 1
            flags[key].append((r, False))
            continue
        broken = []
        need3 = h.w_ack.newest_before(r["t0"])
        if h.older(r["v"], need3):
            broken.append(("P3", need3))
        if r["path"] == "reopen":
            need2 = h.c_ack.newest_before(r["t0"])
            if h.older(r["v"], need2):
                broken.append(("P2", need2))
        need1 = mono_floor.get(id(r))
        if r["client"] in own_acks:
            mine = own_acks[r["client"]].newest_before(r["t0"])
            if h.older(need1, mine):
                need1 = mine
        if r["path"] not in DOCUMENTED and h.older(r["v"], need1):
            broken.append(("P1", need1))
        if kind.startswith("torn") and not h.overlaps_write(r):
            broken.append(("torn", None))
        stale = any(p in ("P2", "P3") for p, _ in broken)
        flags[key].append((r, stale))
        if not broken:
            continue
        st["stale" if stale else "other"] += 1
        names = [p for p, _ in broken]
        weakest = "P1" if "P1" in names else "P2" if "P2" in names else names[0]
        labels[("documented " + DOCUMENTED[r["path"]]) if r["path"] in DOCUMENTED else weakest] += 1
        for p, need in broken:
            prop = p if r["path"] not in DOCUMENTED else "%s (%s)" % (p, DOCUMENTED[r["path"]])
            if len(viol[prop]) < 3:
                acks = h.c_ack if p == "P2" else h.w_ack
                nxt = acks.at.get(need) if need is not None else None
                viol[prop].append({"client": r["client"], "path": r["path"], "t": h.rel(r["t0"]),
                                   "returned": r["v"], "required": need,
                                   "required_acked_t": h.rel(nxt),
                                   "superseded_for_s": round((r["t0"] - nxt) / NS, 3) if nxt else None})
        for p, _ in broken:
            per_path[key]["n_" + (p if r["path"] not in DOCUMENTED else p + "-doc")] += 1

    # stale-visibility windows per (client, path)
    end_t = max([r["t1"] for r in h.reads] + [w["t1"] for w in h.writes], default=0)
    windows = []
    for key, seq in flags.items():
        start = None
        for r, s in seq:
            if s and start is None:
                start = r["t0"]
            elif not s and start is not None and not (r.get("err") or r.get("v") is None):
                windows.append({"client": key[0], "path": key[1], "start": h.rel(start),
                                "dur_s": round((r["t0"] - start) / NS, 3), "censored": False})
                start = None
        if start is not None:
            windows.append({"client": key[0], "path": key[1], "start": h.rel(start),
                            "dur_s": round((end_t - start) / NS, 3), "censored": True})

    # P4 on the final state
    p4 = {"checked": h.final is not None}
    if h.final is not None:
        fv = h.final.get("v")
        newest_f = h.f_ack.newest_before(float("inf"))
        acked = [w["v"] for w in h.writes if w.get("ok")]
        last_acked = max(acked, key=lambda v: h.rank.get(v, -1)) if acked else None
        p4.update(final_v=fv, final_kind=h.final.get("kind"), newest_fsynced=newest_f, last_acked=last_acked)
        if newest_f is not None and h.older(fv, newest_f):
            started_before = fv is not None and h.invoked.get(fv, 0) < h.f_ack.at[newest_f]
            unacked = fv is not None and fv not in h.c_ack.at and fv not in h.w_ack.at
            viol["P4"].append({"final": fv, "newest_fsynced": newest_f,
                               "final_write_started_before_fsync": started_before,
                               "final_write_never_returned": unacked})
        lost = [v for v in acked if h.older(fv, v)]
        if lost:
            first_lost_t = min(h.c_ack.at[v] for v in lost)
            later_err = [w for w in h.writes if w["t0"] > first_lost_t and not w.get("ok")]
            p4.update(lost_acked=len(lost), lost_range=[min(lost), max(lost)],
                      error_seen_after=bool(later_err),
                      first_error=(later_err[0].get("err") or later_err[0].get("close")) if later_err else None)
        else:
            p4["lost_acked"] = 0

    counts = {k: sum(v.get("n_" + k, 0) for v in per_path.values()) for k in ("P1", "P2", "P3", "torn")}
    counts["documented"] = sum(v.get("n_P3-doc", 0) for v in per_path.values())
    counts["P4"] = len(viol.get("P4", []))
    longest = max(windows, key=lambda w: w["dur_s"], default=None)
    return {
        "trial": os.path.basename(os.path.normpath(h.dir)),
        "writes": len(h.writes), "reads": len(h.reads),
        "mode": h.mode,
        "counts": counts,
        "phantom": phantom,
        "short": kinds.get("short", 0),
        "kinds": dict(kinds),
        "weakest": dict(labels),
        "per_path": {"%s/%s" % k: dict(v) for k, v in sorted(per_path.items())},
        "witnesses": dict(viol),
        "windows": sorted(windows, key=lambda w: -w["dur_s"])[:20],
        "longest_window": longest,
        "p4": p4,
        "uses_write_return_time": any("tw" in w for w in h.writes),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trials", nargs="+")
    ap.add_argument("--detail", action="store_true")
    a = ap.parse_args()
    print("%-34s %6s %6s %6s %6s %5s %5s %4s %6s %6s %6s %9s" % (
        "trial", "reads", "P1", "P2", "P3", "torn", "doc", "P4", "phS", "phL", "short", "longest"))
    for d in a.trials:
        res = check(History(d))
        with open(os.path.join(d, "props.json"), "w") as f:
            json.dump(res, f, indent=1)
        c, lw = res["counts"], res["longest_window"]
        ph = res["phantom"]
        print("%-34s %6d %6d %6d %6d %5d %5d %4d %6d %6d %6d %9s" % (
            res["trial"][:34], res["reads"], c["P1"], c["P2"], c["P3"], c["torn"], c["documented"], c["P4"],
            ph["strict"], ph["lenient"], res["short"],
            ("%.1fs%s" % (lw["dur_s"], "+" if lw["censored"] else "")) if lw else "-"))
        if a.detail:
            print("    mode %s  kinds %s  per path: %s" % (res["mode"], json.dumps(res["kinds"], sort_keys=True), "; ".join(
                "%s %s" % (k, " ".join("%s=%d" % kv for kv in sorted(v.items()))) for k, v in res["per_path"].items())))
            for k, ws in res["witnesses"].items():
                print("    %-8s first witness: %s" % (k, json.dumps(ws[0])))
            if res["p4"].get("lost_acked"):
                print("    lost acknowledged writes: %(lost_acked)d %(lost_range)s, error seen after: %(error_seen_after)s" % res["p4"])
            for w in res["windows"][:5]:
                print("    window %-8s %-7s start %7.1fs  %6.1fs%s" % (w["client"], w["path"], w["start"], w["dur_s"], " (censored)" if w["censored"] else ""))


if __name__ == "__main__":
    main()
