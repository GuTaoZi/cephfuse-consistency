"""Unit tests: one small hand-built history per property, plus the zone test against search."""
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fscheck import linear   # noqa: E402
from fscheck.checks import check   # noqa: E402
from fscheck.model import INF, History, Read, Write   # noqa: E402

S = 10**9   # one second in ns


def W(v, inv, res, client="c1", close=None, fsync=None, ok=True, end=None):
    return Write(client=client, v=v, inv=inv * S, res=INF if res is None else res * S,
                 close=None if close is None else close * S, fsync=None if fsync is None else fsync * S,
                 ok=ok, end=(end if end is not None else (close if close is not None else (res or inv))) * S)


def R(v, inv, res, client="c2", path="fd", kind="ok"):
    return Read(client=client, path=path, inv=inv * S, res=res * S, v=v, kind=kind)


def H(writes, reads, final=None, evictions=None):
    h = History(writes=writes, reads=sorted(reads, key=lambda r: r.inv), evictions=evictions or {})
    if final is not None:
        h.final = {"f": Read(client="verify", path="final", inv=final[1] * S, res=(final[1] + 0.1) * S, v=final[0])}
    return h


class ZoneTest(unittest.TestCase):
    def test_agrees_with_search(self):
        rng = random.Random(3)
        for _ in range(4000):
            w, r = linear.random_history(rng, rng.randint(1, 4), rng.randint(0, 6))
            self.assertEqual(not linear.zones(w, r, initial=0), linear.brute_force(w, r, initial=0), (w, r))

    def test_widening_only_removes_conflicts(self):
        rng = random.Random(4)
        for _ in range(2000):
            w, r = linear.random_history(rng, 3, 5)
            if not linear.zones(w, r, initial=0):
                self.assertFalse(linear.zones(w, r, initial=0, eps=0.5))

    def test_new_old_inversion(self):
        # two reads both overlap the write; the first sees the new value, the later one the old
        w = [linear.Op("write", 1, 0, 10)]
        r = [linear.Op("read", 1, 1, 2), linear.Op("read", 0, 3, 4)]
        self.assertTrue(linear.zones(w, r, initial=0))
        self.assertFalse(linear.brute_force(w, r, initial=0))


class Properties(unittest.TestCase):
    def test_clean(self):
        res = check(H([W(1, 0, 1, close=1.1), W(2, 2, 3, close=3.1)],
                      [R(0, 0.2, 0.3), R(1, 1.5, 1.6), R(2, 4, 4.1, path="reopen")], final=(2, 9)))
        self.assertEqual(res["violated"], [])

    def test_p3_and_l(self):
        res = check(H([W(1, 0, 1, close=1.1), W(2, 2, 3, close=3.1)], [R(1, 4, 4.1)]))
        self.assertEqual(res["counts"]["P3"], 1)
        self.assertGreater(res["counts"]["L"], 0)

    def test_p2_needs_reopen(self):
        ws = [W(1, 0, 1, close=1.1), W(2, 2, 3, close=5)]
        # write() of 2 returned at 3 but close only at 5: a reopen at 4 owes only version 1 under P2
        res = check(H(ws, [R(1, 4, 4.1, path="reopen")]))
        self.assertEqual(res["counts"]["P2"], 0)
        self.assertEqual(res["counts"]["P3"], 1)
        res = check(H(ws, [R(1, 6, 6.1, path="reopen")]))
        self.assertEqual(res["counts"]["P2"], 1)

    def test_p1_monotonic_reads(self):
        res = check(H([W(1, 0, 1), W(2, 1.5, 1.8)], [R(2, 1.6, 2.0), R(1, 2.5, 2.6)]))
        self.assertEqual(res["counts"]["P1"], 1)

    def test_p1_read_your_writes(self):
        res = check(H([W(1, 0, 1, client="c2")], [R(0, 2, 2.1, client="c2")]))
        self.assertEqual(res["counts"]["P1"], 1)

    def test_l_catches_what_p3_cannot(self):
        # both reads overlap the write, so P3 owes nothing; but new-then-old is not linearizable
        res = check(H([W(1, 0, 10)], [R(1, 1, 2), R(0, 3, 4, client="c3")]))
        self.assertEqual(res["counts"]["P3"], 0)
        self.assertEqual(res["counts"]["L"], 1)

    def test_lost_acknowledged_writes_are_l_violations(self):
        res = check(H([W(1, 0, 1, close=1.1), W(2, 2, 3, close=3.1)], [], final=(1, 9)))
        self.assertEqual(res["counts"]["L"], 1)
        self.assertEqual(res["P4"]["lost_acked"], 1)

    def test_p4_fsync(self):
        res = check(H([W(1, 0, 1, close=1.2, fsync=1.1), W(2, 2, 3, close=3.1)], [], final=(0, 9)))
        self.assertEqual(res["counts"]["P4"], 1)

    def test_fencing_pending_write_observed_late(self):
        # c2 starts writing 1 at 0 and never returns; it is evicted at 5; c1 writes 2 at 6-7;
        # the final state is 1. Linearizable (the pending write may land late) but not fenced.
        ws = [W(1, 0, None, client="c2", ok=False), W(2, 6, 7, client="c1", close=7.1)]
        res = check(H(ws, [], final=(1, 9), evictions={"c2": 5 * S}))
        self.assertEqual(res["counts"]["L"], 0)
        self.assertEqual(res["counts"]["F"], 1)

    def test_fencing_ignores_unobserved_pending_write(self):
        ws = [W(1, 0, 1, client="c2", close=1.1), W(2, 2, None, client="c2", ok=False),
              W(3, 6, 7, client="c1", close=7.1)]
        res = check(H(ws, [], final=(3, 9), evictions={"c2": 5 * S}))
        self.assertEqual(res["counts"]["F"], 0)

    def test_phantom(self):
        res = check(H([W(1, 0, 1)], [R(None, 0.5, 0.6, kind="zero"), R(None, 3, 3.1, kind="garbage")]))
        self.assertEqual(res["counts"]["phantom"], 2)
        self.assertEqual(res["counts"]["phantom-lenient"], 1)

    def test_documented_mmap(self):
        res = check(H([W(1, 0, 1), W(2, 2, 3)], [R(1, 4, 4.1, path="mmap")]))
        self.assertEqual(res["violated"], [])
        self.assertEqual(res["documented"].get("P3"), 1)

    def test_unknown_version(self):
        res = check(H([W(1, 0, 1)], [R(7, 2, 2.1)]))
        self.assertEqual(res["counts"]["unknown-version"], 1)

    def test_clock_allowance(self):
        h = H([W(1, 0, 1, client="c1"), W(2, 2, 3, client="c1")], [R(1, 3.05, 3.1, client="c2")])
        self.assertEqual(check(h)["counts"]["P3"], 1)
        self.assertEqual(check(h, eps_ns=0.1 * S)["counts"]["P3"], 0)
        self.assertEqual(check(h, eps_ns=0.1 * S)["counts"]["L"], 0)

    def test_round_trip(self):
        h = H([W(1, 0, 1), W(2, 2, None, ok=False)], [R(1, 1.5, 1.6)], final=(1, 9), evictions={"c1": 4 * S})
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.jsonl")
            h.dump(p)
            g = History.load(p)
        self.assertEqual(check(h)["counts"], check(g)["counts"])


if __name__ == "__main__":
    unittest.main()
