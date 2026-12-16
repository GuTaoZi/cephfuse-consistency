"""Synthetic histories for testing the checker itself (and for load tests).

`linearizable` simulates objects that behave as atomic registers: every operation takes effect
at a random instant inside its interval, and reads return the value current at that instant.
Every history it produces is linearizable by construction, so any L conflict on it is a false
alarm. `inject` then plants known anomalies, each of which must be reported.
"""
import random

from .model import INF, History, Read, Write

MS = 10**6


def linearizable(seed=0, objects=1, clients=4, ops=1000, write_frac=0.3, single_writer=True,
                 pending_frac=0.0, mean_ms=5.0, think_ms=2.0):
    """A linearizable history. single_writer=True also satisfies assumption A1 (writes of an
    object do not overlap), so P1-P3 hold as well."""
    rng = random.Random(seed)
    keys = ["obj%d" % i for i in range(objects)]
    clock = {c: rng.uniform(0, 10) * MS for c in range(clients)}
    writer_of = {k: rng.randrange(clients) for k in keys}
    busy_until = {k: 0 for k in keys}        # single writer: next write may not start before
    events = []                               # (linearization point, op)
    for _ in range(ops):
        c = min(clock, key=clock.get)         # the client that is free first issues next
        k = rng.choice(keys)
        is_write = rng.random() < write_frac and (not single_writer or writer_of[k] == c)
        inv = clock[c]
        if is_write and single_writer:
            inv = max(inv, busy_until[k])
        dur = rng.expovariate(1.0 / mean_ms) * MS + 1000
        res = inv + dur
        lp = rng.uniform(inv, res)
        if is_write:
            busy_until[k] = res
        events.append((lp, is_write, c, k, inv, res))
        clock[c] = res + rng.expovariate(1.0 / think_ms) * MS
    events.sort()
    state = {k: 0 for k in keys}
    next_v = {k: 1 for k in keys}
    h = History(name="synthetic-%d" % seed)
    for lp, is_write, c, k, inv, res in events:
        if is_write:
            v = next_v[k]
            next_v[k] += 1
            state[k] = v
            pend = rng.random() < pending_frac
            h.writes.append(Write(client="c%d" % c, v=v, inv=inv, res=INF if pend else res,
                                  close=None if pend else res, ok=not pend, end=INF if pend else res, key=k))
        else:
            h.reads.append(Read(client="c%d" % c, path="fd", inv=inv, res=res, v=state[k], key=k))
    h.reads.sort(key=lambda r: r.inv)
    return h


def inject(h, seed=0, stale=0, lost=0, phantom=0):
    """Plant anomalies that the checker must report; returns their count by property.

    stale:   a read returns the version before one whose write completed before the read began
             (P3 and L);
    lost:    a final read of an object returns a version older than one acknowledged before
             (L, and lost-acked in P4);
    phantom: a read returns zeros (V).
    Only single-writer histories are used, where these are violations by definition.
    """
    rng = random.Random(seed)
    planted = {"P3": 0, "L": 0, "phantom": 0, "lost": 0}
    by_key = {}
    for w in h.writes:
        by_key.setdefault(w.key, []).append(w)
    for ws in by_key.values():
        ws.sort(key=lambda w: w.inv)
    cands = []
    for r in h.reads:
        ws = by_key.get(r.key, [])
        done = [w for w in ws if w.res + 1 < r.inv]
        if len(done) >= 2 and r.v == done[-1].v:
            cands.append((r, done[-2].v))
    rng.shuffle(cands)
    for r, old in cands[:stale]:
        r.v = old
        planted["P3"] += 1
        planted["L"] += 1
    others = [r for r in h.reads if r.v is not None and all(r is not c[0] for c in cands[:stale])]
    for r in rng.sample(others, min(phantom, len(others))):
        r.v, r.kind = None, "zero"
        planted["phantom"] += 1
    if lost:
        end = max([w.end for w in h.writes if w.end != INF] + [r.res for r in h.reads]) + 1
        for k, ws in list(by_key.items())[:lost]:
            acked = [w for w in ws if w.res != INF]
            if len(acked) >= 2:
                h.final[k] = Read(client="verify", path="final", inv=end, res=end + 1, v=acked[-2].v, key=k)
                planted["lost"] += 1
                planted["L"] += 1
    return planted
