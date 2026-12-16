"""Properties of the checker itself, on generated histories of realistic size.

soundness:     a linearizable history (with any number of writers, objects, pending writes)
               produces no violation of any property;
completeness:  every planted anomaly is reported, with the exact count where it is defined;
metamorphic:   more clock allowance never adds violations, shifting time changes nothing, and
               dropping reads never adds an L conflict;
locality:      a history of several objects gives the sum of its objects' results;
robustness:    malformed input is rejected with the offending line.
"""
import copy
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fscheck import gen, linear   # noqa: E402
from fscheck.checks import check   # noqa: E402
from fscheck.model import INF, History, HistoryError, Read, Write   # noqa: E402

PROPS = ("P1", "P2", "P3", "L", "F", "P4", "torn", "phantom", "unknown-version")


def shift(h, dt):
    g = copy.deepcopy(h)
    for o in g.writes + g.reads + list(g.final.values()):
        o.inv += dt
        if o.res != INF:
            o.res += dt
        if isinstance(o, Write):
            for f in ("close", "fsync", "end"):
                t = getattr(o, f)
                if t is not None and t != INF:
                    setattr(o, f, t + dt)
    g.evictions = {c: t + dt for c, t in g.evictions.items()}
    return g


class Soundness(unittest.TestCase):
    def test_no_false_alarm(self):
        for seed in range(12):
            for single in (True, False):
                h = gen.linearizable(seed=seed, objects=1 + seed % 5, clients=2 + seed % 7, ops=3000,
                                     single_writer=single, pending_frac=0.03 * (seed % 2))
                res = check(h)
                self.assertEqual(res["violated"], [], (seed, single, res["counts"]))
                self.assertEqual(res["verdict"], "pass")

    def test_no_false_alarm_with_reopen_and_final(self):
        h = gen.linearizable(seed=99, objects=3, clients=5, ops=4000)
        for r in h.reads[::3]:
            r.path = "reopen"
        end = max(w.end for w in h.writes) + 10
        for k in h.keys():
            last = max((w for w in h.writes if w.key == k and w.res != INF), key=lambda w: w.res)
            h.final[k] = Read(client="verify", path="final", inv=end, res=end + 1, v=last.v, key=k)
        self.assertEqual(check(h)["violated"], [])


class Completeness(unittest.TestCase):
    def test_planted_anomalies_are_found(self):
        for seed in range(8):
            h = gen.linearizable(seed=seed, objects=4, clients=6, ops=5000)
            planted = gen.inject(h, seed=seed, stale=7, phantom=5, lost=2)
            res = check(h)
            c = res["counts"]
            self.assertEqual(c["P3"], planted["P3"], seed)
            self.assertEqual(c["phantom"], planted["phantom"], seed)
            # L counts conflicting versions (zones), so several stale reads of one version are one
            self.assertGreaterEqual(c["L"], 1, seed)
            self.assertGreaterEqual(c["lost-acked"], planted["lost"], seed)
            self.assertEqual(res["verdict"], "fail")

    def test_small_histories_match_search(self):
        rng = random.Random(11)
        for _ in range(1500):
            w, r = linear.random_history(rng, rng.randint(1, 4), rng.randint(1, 6))
            h = History(writes=[Write(client="w", v=o.value, inv=o.inv, res=o.res, end=o.res) for o in w],
                        reads=sorted([Read(client="r%d" % i, path="fd", inv=o.inv, res=o.res, v=o.value)
                                      for i, o in enumerate(r)], key=lambda x: x.inv))
            self.assertEqual(check(h)["counts"]["L"] == 0, linear.brute_force(w, r, initial=0))


class Metamorphic(unittest.TestCase):
    def setUp(self):
        self.h = gen.linearizable(seed=5, objects=3, clients=6, ops=4000)
        gen.inject(self.h, seed=5, stale=10, phantom=3, lost=1)

    def test_eps_is_monotone(self):
        last = None
        for eps_ms in (0, 0.5, 1, 2, 5, 20):
            c = check(self.h, eps_ns=eps_ms * 1e6)["counts"]
            if last is not None:
                for p in ("P1", "P2", "P3", "L", "F", "P4"):
                    self.assertLessEqual(c[p], last[p], (eps_ms, p))
            last = c

    def test_time_shift_invariance(self):
        a = check(self.h)["counts"]
        b = check(shift(self.h, 123456789))["counts"]
        self.assertEqual(a, b)

    def test_dropping_reads_never_adds_l_conflicts(self):
        base = check(self.h)["counts"]["L"]
        rng = random.Random(1)
        for _ in range(5):
            g = copy.copy(self.h)
            g.reads = [r for r in self.h.reads if rng.random() < 0.6]
            self.assertLessEqual(check(g)["counts"]["L"], base)


class Locality(unittest.TestCase):
    def test_objects_add_up(self):
        a = gen.linearizable(seed=1, objects=1, ops=2000)
        b = gen.linearizable(seed=2, objects=1, ops=2000)
        gen.inject(a, seed=1, stale=4)
        gen.inject(b, seed=2, stale=6)
        for w in b.writes:
            w.key = "other"
        for r in b.reads:
            r.key = "other"
        both = History(writes=a.writes + b.writes, reads=sorted(a.reads + b.reads, key=lambda r: r.inv))
        ca, cb, cab = check(a)["counts"], check(b)["counts"], check(both)["counts"]
        for p in ("P1", "P2", "P3", "L", "phantom"):
            self.assertEqual(cab[p], ca[p] + cb[p], p)
        self.assertEqual(check(both)["objects"], 2)


class Robustness(unittest.TestCase):
    def _load(self, lines):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write("\n".join(lines) + "\n")
        try:
            return History.load(f.name)
        finally:
            os.unlink(f.name)

    def test_bad_lines_are_reported(self):
        with self.assertRaises(HistoryError) as e:
            self._load(['{"type": "history", "format": "fscheck-history/1"}',
                        '{"type": "write", "client": "a", "v": 1, "inv": 0, "res": 5}',
                        'not json',
                        '{"type": "read", "client": "b", "path": "fd", "inv": 9, "res": 3, "v": 1}',
                        '{"type": "bogus"}'])
        lines = [ln for ln, _ in e.exception.errors]
        self.assertIn(3, lines)
        self.assertIn(5, lines)
        self.assertTrue(any("responds before" in m for _, m in e.exception.errors))

    def test_wrong_format_version(self):
        with self.assertRaises(HistoryError):
            self._load(['{"type": "history", "format": "fscheck-history/99"}'])

    def test_duplicate_versions_make_l_undecided(self):
        h = History(writes=[Write(client="a", v=1, inv=0, res=1, end=1), Write(client="b", v=1, inv=2, res=3, end=3)],
                    reads=[Read(client="c", path="fd", inv=4, res=5, v=1)])
        res = check(h)
        self.assertFalse(res["L"]["decided"])
        self.assertEqual(res["verdict"], "undecided")
        with self.assertRaises(HistoryError):
            h.validate()


class Format(unittest.TestCase):
    def test_gzip_round_trip(self):
        h = gen.linearizable(seed=3, objects=3, clients=4, ops=2000, pending_frac=0.05)
        gen.inject(h, seed=3, stale=4, phantom=2, lost=1)
        with tempfile.TemporaryDirectory() as d:
            for name in ("h.jsonl", "h.jsonl.gz"):
                p = os.path.join(d, name)
                h.dump(p)
                self.assertEqual(check(History.load(p))["counts"], check(h)["counts"], name)


class Compare(unittest.TestCase):
    """fscheck compare: the A/B verdict used to accept a fix."""

    def histories(self, d, name, n, **planted):
        paths = []
        for seed in range(n):
            h = gen.linearizable(seed=seed, objects=2, clients=4, ops=3000)
            if planted:
                gen.inject(h, seed=seed, **planted)
            p = os.path.join(d, "%s%d.jsonl" % (name, seed))
            h.dump(p)
            paths.append(p)
        return paths

    def test_fix_and_regression(self):
        import contextlib
        import io
        from fscheck.cli import compare, main as cli_main

        def main(argv):
            with contextlib.redirect_stdout(io.StringIO()):
                return cli_main(argv)
        with tempfile.TemporaryDirectory() as d:
            bad = self.histories(d, "bad", 3, stale=5, phantom=3)
            good = self.histories(d, "good", 3)
            rep = compare(bad, good)
            st = {r["property"]: r for r in rep["properties"]}
            self.assertEqual(st["P3"]["status"], "fixed")
            self.assertEqual(st["phantom"]["status"], "fixed")
            self.assertEqual(st["L"]["unit"], "runs")
            self.assertAlmostEqual(st["P3"]["fix_rate_upper95"], 3.0 / rep["fix"]["reads"])
            self.assertEqual(main(["compare", "--base"] + bad + ["--fix"] + good + ["--fixes", "P3,L"]), 0)
            # a property the fix did not touch is reported as not fixed
            self.assertEqual(main(["compare", "--base"] + bad + ["--fix"] + good + ["--fixes", "F"]), 1)
            # swapping the sides is a regression, unless it is allowed
            self.assertEqual(compare(good, bad)["properties"][0]["status"], "regressed")
            self.assertEqual(main(["compare", "--base"] + good + ["--fix"] + bad), 1)
            self.assertEqual(main(["compare", "--base"] + good + ["--fix"] + bad
                                  + ["--allow", ",".join(r["property"] for r in compare(good, bad)["properties"])]), 0)


if __name__ == "__main__":
    unittest.main()
