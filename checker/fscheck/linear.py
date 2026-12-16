"""Linearizability of a read/write register whose written values are unique.

Every read names the write it observed (versions are unique), so linearizability can be decided
in O(n log n) with the zone test of Gibbons and Korach ("Testing shared memories", SIAM J.
Comput. 26(4), 1997):

  For each value v, its cluster is the write of v plus every read that returned v.
  Let lo(v) = the earliest response in the cluster and hi(v) = the latest invocation.
  If lo(v) < hi(v), the cluster has a forward zone (lo, hi); otherwise a backward zone (hi, lo).
  The history is linearizable iff
    (a) no read of v responds before the write of v is invoked,
    (b) no two forward zones intersect, and
    (c) no backward zone lies inside a forward zone.

A forward zone is the stretch of time during which v must be the register's value: some
operation of the cluster had finished (so v was written) and another had not yet started (so v
was still being read). Two such stretches cannot overlap, and a value whose whole cluster fits
inside another value's stretch has nowhere to go. `brute_force` decides the same question by
search and exists to test this module.

Operations are (inv, res) pairs in one clock; res = INF for a call that never returned.
Intervals can be widened by eps on both sides to stay sound under clock offsets up to 2*eps.
"""
import bisect

INF = float("inf")


class Op:
    __slots__ = ("kind", "value", "inv", "res", "ref")

    def __init__(self, kind, value, inv, res, ref=None):
        self.kind, self.value, self.inv, self.res, self.ref = kind, value, inv, res, ref

    def __repr__(self):
        return "%s(%r)[%s,%s]" % (self.kind, self.value, self.inv, self.res)


def zones(writes, reads, initial=None, eps=0):
    """Check linearizability. writes/reads are lists of Op; returns a list of conflicts.

    Each conflict is a dict: {"why": "read-before-write" | "forward-overlap" |
    "backward-inside-forward", ...}. An empty list means linearizable.
    Reads of values that no write produced (other than `initial`) must be filtered out first.
    """
    by_value = {}
    for w in writes:
        by_value[w.value] = (w, [])
    if initial is not None and initial not in by_value:
        by_value[initial] = (Op("write", initial, -INF, -INF), [])
    conflicts = []
    for r in reads:
        w, rs = by_value[r.value]
        rs.append(r)
        if r.res + eps < w.inv - eps:
            conflicts.append({"why": "read-before-write", "value": r.value, "read": r, "write": w})
    forward, backward = [], []
    for v, (w, rs) in by_value.items():
        lo = min([w.res + eps] + [r.res + eps for r in rs])
        hi = max([w.inv - eps] + [r.inv - eps for r in rs])
        # the operations that define the zone, for witnesses
        if lo < hi:
            forward.append((lo, hi, v, w, rs))
        else:
            backward.append((hi, lo, v, w, rs))
    forward.sort(key=lambda z: z[0])
    # (b) forward zones must be pairwise disjoint: compare each with the widest one before it
    widest = None
    for z in forward:
        if widest is not None and z[0] < widest[1]:
            conflicts.append({"why": "forward-overlap", "zone": _zone(z), "other": _zone(widest)})
        if widest is None or z[1] > widest[1]:
            widest = z
    # (c) a backward zone (b_lo, b_hi) lies inside some forward zone (f_lo, f_hi) iff, among
    # forward zones with f_lo < b_lo, the largest f_hi exceeds b_hi
    los = [z[0] for z in forward]
    best = []   # best[i] = forward zone with the largest hi among forward[0..i]
    for z in forward:
        best.append(z if not best or z[1] > best[-1][1] else best[-1])
    for b in backward:
        i = bisect.bisect_left(los, b[0])
        if i and best[i - 1][1] > b[1]:
            conflicts.append({"why": "backward-inside-forward", "zone": _zone(b), "other": _zone(best[i - 1])})
    return conflicts


def _zone(z):
    lo, hi, v, w, rs = z
    return {"value": v, "lo": lo, "hi": hi, "write": w, "reads": rs}


def brute_force(writes, reads, initial=None):
    """Decide linearizability by search (exponential; for tests on small histories)."""
    ops = list(writes) + list(reads)
    n = len(ops)

    full = (1 << n) - 1

    def ok(done, value, memo):
        if done == full:
            return True
        key = (done, value)
        if key in memo:
            return memo[key]
        rest = [i for i in range(n) if not done >> i & 1]
        # an operation can go next only if no other remaining one finished before it started
        horizon = min(ops[i].res for i in rest)
        res = False
        for i in rest:
            o = ops[i]
            if o.inv > horizon:
                continue
            if o.kind == "read" and o.value != value:
                continue
            nv = o.value if o.kind == "write" else value
            if ok(done | 1 << i, nv, memo):
                res = True
                break
        memo[key] = res
        return res

    return ok(0, initial, {})


def random_history(rng, n_writes=3, n_reads=4, span=20, p_pending=0.15):
    """A random small register history with unique values, for property tests."""
    writes = []
    for v in range(1, n_writes + 1):
        a = rng.uniform(0, span)
        b = INF if rng.random() < p_pending else a + rng.uniform(0.1, span / 3)
        writes.append(Op("write", v, a, b))
    reads = []
    for _ in range(n_reads):
        a = rng.uniform(0, span)
        b = a + rng.uniform(0.1, span / 3)
        reads.append(Op("read", rng.choice([0] + list(range(1, n_writes + 1))), a, b))
    return writes, reads


def _selftest(trials=3000, seed=1):
    import random
    rng = random.Random(seed)
    for t in range(trials):
        w, r = random_history(rng, rng.randint(1, 4), rng.randint(0, 5))
        a = not zones(w, r, initial=0)
        b = brute_force(w, r, initial=0)
        if a != b:
            return t, w, r, a, b
    return None


if __name__ == "__main__":
    bad = _selftest()
    print("zone test agrees with brute force" if bad is None else "MISMATCH %r" % (bad,))
