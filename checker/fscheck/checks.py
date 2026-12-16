"""The properties of docs/checker/spec.md, each decided from a History.

P1-P4, torn and phantom keep the exact definitions of testbed/harness/props.py, so the two
agree on every run (checked by tests/test_regression.py). L, F and unknown versions are new.

Comparisons between operations of different clients are made with a clock allowance eps (ns):
"a returned before b started" means a.res + eps < b.inv. With eps = 0 (one host, one clock, as in
the testbed) this is the plain comparison. A larger eps only removes violations, never adds one.
"""
import bisect
import collections

from . import linear
from .model import DOCUMENTED, INF, PHANTOM_KINDS

NS = 1e9


def shape(r):
    """Shape of a read that returned bytes no write produced, from its block map.

    misplaced:  some block holds another position's data (the ceph-fuse read-retry bug)
    zero-tail:  valid blocks, then zeros to the end of the read (the Linux FUSE page-cache race)
    zero-inside: zeros followed by valid data
    """
    blocks = (r.extra.get("map") or {}).get("blocks")
    if not blocks:
        return "misplaced" if r.kind == "garbage" else "zero-unmapped"
    labels = [b[2] for b in blocks]
    if any(lab not in ("ok", "Z") for lab in labels) or r.kind == "garbage":
        return "misplaced"
    if labels in (["ok", "Z"], ["Z"]):
        return "zero-tail"
    return "zero-inside"


class Superseded:
    """When a version was definitely superseded, for one kind of acknowledgement.

    Version v is superseded at time t if some write w' started after v's write had returned
    (inv(w') > b(v)) and was acknowledged at t. `at(b)` returns the earliest such t and the
    write, in O(log n) after an O(n log n) build.
    """

    def __init__(self, writes, ack, eps):
        ws = sorted(writes, key=lambda w: w.inv)
        self.invs = [w.inv for w in ws]
        self.eps = eps
        self.best = [None] * (len(ws) + 1)    # best[i]: earliest-acked write among ws[i:]
        for i in range(len(ws) - 1, -1, -1):
            t = ack(ws[i])
            nxt = self.best[i + 1]
            self.best[i] = (t, ws[i]) if t is not None and t != INF and (nxt is None or t < nxt[0]) else nxt

    def at(self, b):
        i = bisect.bisect_right(self.invs, b + self.eps)
        return self.best[i] if i < len(self.best) and self.best[i] else (INF, None)


class Checker:
    """Checks one object's history.

    Version order is real-time precedence, which needs no assumption about writers: version u
    is older than v when u's write returned before v's write began (b(u) < a(v)). With one
    writer at a time this is exactly the acknowledgement order props.py used; with concurrent
    writers it never ranks two versions whose writes overlapped, so it raises no false alarm.
    """

    def __init__(self, h, eps_ns=0, max_witnesses=3):
        self.h, self.eps, self.maxw = h, eps_ns, max_witnesses
        ws = h.writes
        self.a, self.b, self.write_of = {}, {}, {}
        for w in ws:
            self.a.setdefault(w.v, w.inv)
            self.b.setdefault(w.v, w.res)
            self.write_of.setdefault(w.v, w)
        if h.initial not in self.a:
            self.a[h.initial] = self.b[h.initial] = -INF
        self.sup_w = Superseded(ws, lambda w: w.res, eps_ns)
        self.sup_c = Superseded(ws, lambda w: w.close, eps_ns)
        self.by_inv = sorted(ws, key=lambda w: w.inv)
        self.invs = [w.inv for w in self.by_inv]
        self.max_dur = max((w.end - w.inv for w in ws if w.end != INF), default=0)
        # model assumptions: unique versions (L and F need them); overlapping writes (counted
        # for information: the version order above does not depend on them)
        counts = collections.Counter(w.v for w in ws)
        self.duplicates = sorted(v for v, n in counts.items() if n > 1)
        self.concurrent = 0
        latest = -INF
        for w in self.by_inv:
            if w.res == INF:
                continue
            if latest > w.inv:
                self.concurrent += 1
            latest = max(latest, w.res)

    # ---- helpers ------------------------------------------------------------------------
    def older(self, u, v, eps=0):
        """u's write returned before v's write began (u is definitely older than v)."""
        if v is None or u == v or u not in self.b or v not in self.a:
            return False
        return self.b[u] + eps < self.a[v]

    def overlapping_writes(self, r):
        i = bisect.bisect_left(self.invs, r.inv - self.max_dur)
        out = []
        for w in self.by_inv[i:]:
            if w.inv > r.res:
                break
            if w.end >= r.inv:
                out.append(w)
        return out

    def known(self, v):
        return v in self.a

    def add(self, viol, prop, wit):
        viol[prop] += 1
        if len(self.wit[prop]) < self.maxw:
            self.wit[prop].append(wit)

    def _p1_floors(self):
        """For each read: the version it must not be older than under P1, from its own client's
        earlier completed reads (monotonic reads) and completed writes (read your writes)."""
        h = self.h
        floors = {}
        by_client = collections.defaultdict(list)
        for r in h.reads:
            if r.v is not None and r.path not in DOCUMENTED and self.known(r.v):
                by_client[r.client].append(r)
        own = collections.defaultdict(list)
        for w in h.writes:
            if w.res != INF:
                own[w.client].append(w)
        for c, rs in by_client.items():
            done = sorted(rs, key=lambda r: r.res)
            mine = sorted(own.get(c, []), key=lambda w: w.res)
            j = k = 0
            best = None   # version with the largest a() seen so far
            for r in rs:
                while j < len(done) and done[j].res < r.inv:
                    v = done[j].v
                    if best is None or self.a[v] > self.a[best]:
                        best = v
                    j += 1
                while k < len(mine) and mine[k].res < r.inv:
                    v = mine[k].v
                    if best is None or self.a[v] > self.a[best]:
                        best = v
                    k += 1
                floors[id(r)] = best
        return floors

    # ---- the checks ---------------------------------------------------------------------
    def run(self):
        h = self.h
        self.wit = collections.defaultdict(list)
        viol = self.viol = collections.Counter()      # property -> number of violating reads
        doc = collections.Counter()       # same, for documented paths
        kinds = collections.Counter()
        per_path = collections.defaultdict(collections.Counter)
        flags = collections.defaultdict(list)
        floors = self._p1_floors()

        for r in h.reads:
            key = (r.client, r.path)
            st = per_path[key]
            st["reads"] += 1
            if not r.err:
                kinds[r.kind.split(":")[0]] += 1
            if not r.err and r.kind in PHANTOM_KINDS:
                st["phantom"] += 1
                flags[key].append((r, False))
                ov = self.overlapping_writes(r)
                if r.path in DOCUMENTED:
                    doc["phantom"] += 1
                    continue
                self.add(viol, "phantom", self.phantom_witness(r, ov))
                self.add(viol, "phantom-" + shape(r), self.phantom_witness(r, ov))
                if not ov:
                    self.add(viol, "phantom-lenient", self.phantom_witness(r, ov))
                continue
            if not r.err and r.kind == "short":
                st["short"] += 1
            if r.err or r.v is None:
                if r.err or r.kind != "short":
                    st["errors"] += 1
                flags[key].append((r, False))
                continue
            if not self.known(r.v):
                self.add(viol, "unknown-version", {"client": r.client, "path": r.path, "t": h.rel(r.inv), "returned": r.v})
                flags[key].append((r, False))
                continue
            broken = []
            t3, w3 = self.sup_w.at(self.b[r.v])
            if t3 + self.eps < r.inv:
                broken.append(("P3", w3.v, t3))
            if r.path == "reopen":
                t2, w2 = self.sup_c.at(self.b[r.v])
                if t2 + self.eps < r.inv:
                    broken.append(("P2", w2.v, t2))
            need1 = floors.get(id(r))
            if r.path not in DOCUMENTED and self.older(r.v, need1):
                broken.append(("P1", need1, self.b.get(need1)))
            if r.kind.startswith("torn") and not self.overlapping_writes(r):
                broken.append(("torn", None, None))
            stale = any(p in ("P2", "P3") for p, _, _ in broken)
            flags[key].append((r, stale))
            for p, need, t_need in broken:
                wit = {"client": r.client, "path": r.path, "t": h.rel(r.inv), "returned": r.v,
                       "superseded_by": need, "superseded_at": h.rel(t_need),
                       "superseded_for_s": round((r.inv - t_need) / NS, 3) if t_need not in (None, INF) else None}
                if r.path in DOCUMENTED:
                    doc[p] += 1
                else:
                    self.add(viol, p, wit)
                st["n_" + p + ("-doc" if r.path in DOCUMENTED else "")] += 1

        p4 = self.durability()   # before the counts: it can add an unknown-version witness
        out = {
            "trial": h.name, "mode": h.mode, "writes": len(h.writes), "reads": len(h.reads),
            "eps_ms": self.eps / 1e6,
            "assumptions": {"duplicate_versions": self.duplicates[:20], "concurrent_writes": self.concurrent},
            "counts": {p: viol[p] for p in ("P1", "P2", "P3", "torn", "phantom", "phantom-lenient",
                                            "phantom-misplaced", "phantom-zero-tail", "phantom-zero-inside",
                                            "phantom-zero-unmapped", "unknown-version")},
            "documented": dict(doc),
            "kinds": dict(kinds),
            "per_path": {"%s/%s" % k: dict(v) for k, v in sorted(per_path.items())},
        }
        out["L"] = self.linearizable()
        out["F"] = self.fencing()
        out["P4"] = p4
        out["counts"]["L"] = out["L"]["conflicts"]
        out["counts"]["F"] = out["F"]["conflicts"] if out["F"]["applies"] else 0
        out["counts"]["P4"] = 1 if out["P4"].get("violated") else 0
        out["counts"]["P4-ack"] = out["P4"].get("lost_acked", 0) if out["P4"].get("ack_lost_silently") else 0
        out["counts"]["lost-acked"] = out["P4"].get("lost_acked", 0)
        out["windows"], out["longest_window"] = self.windows(flags)
        out["witnesses"] = dict(self.wit)
        out["violated"] = sorted(p for p, n in out["counts"].items()
                                 if n and p not in ("phantom-lenient", "lost-acked") and not p.startswith("phantom-"))
        if self.duplicates:
            # the model needs unique versions: with duplicates no property is decided reliably
            out["verdict"] = "undecided"
            out["why_undecided"] = "versions written more than once: %s" % self.duplicates[:5]
        else:
            out["verdict"] = "fail" if out["violated"] else "pass"
        return out

    def phantom_witness(self, r, ov):
        wit = {"client": r.client, "path": r.path, "t": self.h.rel(r.inv), "kind": r.kind,
               "read_dur_ms": round((r.res - r.inv) / 1e6, 3), "overlapping_writes": [w.v for w in ov]}
        wit.update({k: v for k, v in r.extra.items() if k != "map"})
        return wit

    # ---- L: linearizability of the file as a register (Gibbons-Korach zones) ------------
    def _ops(self, evictions=None):
        h = self.h
        reads = []
        for r in h.reads + list(h.final.values()):
            if r.err or r.v is None or r.path in DOCUMENTED or not self.known(r.v):
                continue
            reads.append(linear.Op("read", r.v, r.inv, r.res, r))
        seen = {r.value for r in reads}
        writes, bad = [], []
        for w in h.writes:
            res = w.res
            if evictions and w.client in evictions:
                te = evictions[w.client]
                if w.inv > te:
                    bad.append(w)      # invoked after eviction: may never take effect
                    continue
                if res == INF and w.v not in seen:
                    continue           # pending and never observed: it may simply never happen
                res = min(res, te)
            writes.append(linear.Op("write", w.v, w.inv, res, w))
        return writes, reads, bad

    def _describe(self, c):
        h = self.h

        def op(o):
            ref = o.ref
            d = {"op": o.kind, "value": o.value}
            if ref is not None:
                d.update(client=ref.client)
                if o.kind == "read":
                    d["path"] = ref.path
            d.update(invoked=h.rel(o.inv), returned=h.rel(o.res))
            return d

        def zone(z):
            ops = [z["write"]] + z["reads"]
            first_done = min(ops, key=lambda o: o.res)
            last_start = max(ops, key=lambda o: o.inv)
            return {"value": z["value"], "from": h.rel(z["lo"]), "to": h.rel(z["hi"]),
                    "set_by": op(first_done), "still_seen_by": op(last_start), "reads": len(z["reads"])}

        if c["why"] == "read-before-write":
            return {"why": c["why"], "read": op(c["read"]), "write": op(c["write"])}
        return {"why": c["why"], "zone": zone(c["zone"]), "other": zone(c["other"])}

    def linearizable(self):
        if self.duplicates:
            return {"decided": False, "conflicts": 0, "why": "versions written more than once: %s"
                    % self.duplicates[:5]}
        writes, reads, _ = self._ops()
        conflicts = linear.zones(writes, reads, initial=self.h.initial, eps=self.eps / 2)
        return {"conflicts": len(conflicts), "reads_checked": len(reads),
                "witnesses": [self._describe(c) for c in conflicts[:self.maxw]]}

    # ---- F: fencing -----------------------------------------------------------------
    def fencing(self):
        """An evicted client's writes take effect before its eviction, or never.

        Decided as linearizability of the history in which each evicted client's writes must
        respond by the eviction time; a write invoked after eviction must never be observed.
        """
        ev = self.h.evictions
        if not ev:
            return {"applies": False, "conflicts": 0}
        if self.duplicates:
            return {"applies": True, "decided": False, "conflicts": 0, "why": "versions written more than once"}
        writes, reads, bad = self._ops(ev)
        observed_bad = [w for w in bad if any(r.value == w.v for r in reads)]
        reads = [r for r in reads if all(r.value != w.v for w in bad)]
        conflicts = linear.zones(writes, reads, initial=self.h.initial, eps=self.eps / 2)
        wit = [self._describe(c) for c in conflicts[:self.maxw]]
        wit += [{"why": "write-after-eviction-observed", "value": w.v, "client": w.client,
                 "invoked": self.h.rel(w.inv)} for w in observed_bad[:self.maxw]]
        return {"applies": True, "evicted": {c: self.h.rel(t) for c, t in ev.items()},
                "conflicts": len(conflicts) + len(observed_bad), "witnesses": wit}

    # ---- P4: durability of the final state --------------------------------------------
    def durability(self):
        """(a) the final value is not definitely older than a version whose fsync() returned;
        (b) acknowledged versions definitely newer than the final value were reported lost."""
        h = self.h
        fr = h.final_read()
        if fr is None:
            return {"checked": False}
        fv = fr.v
        if fv is not None and not self.known(fv):
            self.add(self.viol, "unknown-version", {"path": "final", "returned": fv})
        fsynced = [w for w in h.writes if w.fsync is not None]
        acked = [w for w in h.writes if w.ok]
        out = {"checked": True, "final": fv, "final_kind": fr.kind,
               "newest_fsynced": max(fsynced, key=lambda w: w.fsync).v if fsynced else None,
               "last_acked": max(acked, key=lambda w: w.res).v if acked else None}
        if fv is None or not self.known(fv):
            return out
        over = [w for w in fsynced if self.older(fv, w.v, self.eps)]
        if over:
            w = max(over, key=lambda w: w.fsync)
            fw = self.write_of.get(fv)
            out["violated"] = True
            out["fsynced_lost"] = {"fsynced": w.v, "fsynced_at": h.rel(w.fsync),
                                   "final_write_started_before_fsync": fw is not None and fw.inv < w.fsync}
        lost = sorted(w.v for w in acked if self.older(fv, w.v, self.eps))
        out["lost_acked"] = len(lost)
        if lost:
            first = min(self.write_of[v].close or self.write_of[v].res for v in lost)
            later_err = [w for w in h.writes if w.inv > first and not w.ok]
            out.update(lost_range=[lost[0], lost[-1]], error_seen_after=bool(later_err),
                       first_error=later_err[0].err if later_err else None)
            # second clause of P4, lenient reading: any later failed write cycle counts as the
            # error being reported (the analysis docs argue for a stricter reading)
            out["ack_lost_silently"] = not later_err
        return out

    # ---- stale windows per (client, path) ---------------------------------------------
    def windows(self, flags):
        h = self.h
        end = max([r.res for r in h.reads] + [w.end for w in h.writes if w.end != INF], default=0)
        out = []
        for key, seq in flags.items():
            start = None
            for r, s in seq:
                if s and start is None:
                    start = r.inv
                elif not s and start is not None and not (r.err or r.v is None):
                    out.append({"client": key[0], "path": key[1], "start": h.rel(start),
                                "dur_s": round((r.inv - start) / NS, 3), "censored": False})
                    start = None
            if start is not None:
                out.append({"client": key[0], "path": key[1], "start": h.rel(start),
                            "dur_s": round((end - start) / NS, 3), "censored": True})
        out.sort(key=lambda w: -w["dur_s"])
        return out[:20], (out[0] if out else None)


def check_object(h, eps_ns=0, max_witnesses=3):
    """Check a history of one object."""
    return Checker(h, eps_ns, max_witnesses).run()


SUMMED = ("writes", "reads")


def check(h, eps_ns=0, max_witnesses=3):
    """Check a history of any number of objects.

    Each object is checked on its own. For L and F this is exact: linearizability is a local
    property (Herlihy and Wing 1990), so a history is linearizable iff each object's
    subhistory is. P1-P4 and V are defined per object.
    """
    split = h.split()
    if len(split) <= 1:
        res = check_object(next(iter(split.values())) if split else h, eps_ns, max_witnesses)
        res["objects"] = len(split)
        return res
    keys = sorted(split)
    parts = {k: check_object(split[k], eps_ns, max_witnesses) for k in keys}
    out = {"trial": h.name, "mode": h.mode, "objects": len(keys), "eps_ms": eps_ns / 1e6,
           "writes": sum(p["writes"] for p in parts.values()), "reads": sum(p["reads"] for p in parts.values())}
    counts = collections.Counter()
    for p in parts.values():
        counts.update(p["counts"])
    out["counts"] = dict(counts)
    doc = collections.Counter()
    for p in parts.values():
        doc.update(p["documented"])
    out["documented"] = dict(doc)
    out["kinds"] = dict(sum((collections.Counter(p["kinds"]) for p in parts.values()), collections.Counter()))
    out["per_path"] = {"%s:%s" % (k, pp): v for k, p in parts.items() for pp, v in p["per_path"].items()}
    out["assumptions"] = {
        "duplicate_versions": {k: p["assumptions"]["duplicate_versions"] for k, p in parts.items()
                               if p["assumptions"]["duplicate_versions"]},
        "concurrent_writes": sum(p["assumptions"]["concurrent_writes"] for p in parts.values())}
    for prop in ("L", "F", "P4"):
        out[prop] = {"by_object": {k: p[prop] for k, p in parts.items()}}
    out["L"].update(conflicts=sum(p["L"]["conflicts"] for p in parts.values()),
                    decided=all(p["L"].get("decided", True) for p in parts.values()))
    out["F"].update(applies=any(p["F"]["applies"] for p in parts.values()),
                    conflicts=sum(p["F"]["conflicts"] for p in parts.values()))
    out["P4"].update(checked=any(p["P4"].get("checked") for p in parts.values()),
                     violated=any(p["P4"].get("violated") for p in parts.values()),
                     lost_acked=sum(p["P4"].get("lost_acked", 0) for p in parts.values()))
    wins = [dict(w, object=k) for k, p in parts.items() for w in p["windows"]]
    wins.sort(key=lambda w: -w["dur_s"])
    out["windows"], out["longest_window"] = wins[:20], (wins[0] if wins else None)
    wit = collections.defaultdict(list)
    for k, p in parts.items():
        for prop, ws in p["witnesses"].items():
            for w in ws:
                if len(wit[prop]) < max_witnesses:
                    wit[prop].append(dict(w, object=k))
    out["witnesses"] = dict(wit)
    out["violated"] = sorted(set().union(*(p["violated"] for p in parts.values())))
    out["F"]["decided"] = all(p["F"].get("decided", True) for p in parts.values())
    verdicts = {p["verdict"] for p in parts.values()}
    out["verdict"] = "fail" if "fail" in verdicts else ("undecided" if "undecided" in verdicts else "pass")
    out["by_object"] = {k: {"counts": p["counts"], "violated": p["violated"], "verdict": p["verdict"]}
                        for k, p in parts.items()}
    return out
