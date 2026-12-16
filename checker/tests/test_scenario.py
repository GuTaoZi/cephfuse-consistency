"""The scenario files and the runner's bookkeeping (no testbed needed)."""
import glob
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fscheck import scenario   # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sorted(glob.glob(os.path.join(HERE, "scenarios", "*.json")))
KNOWN = {"P1", "P2", "P3", "L", "F", "P4", "P4-ack", "torn", "phantom", "phantom-misplaced",
         "phantom-zero-tail", "phantom-zero-inside", "unknown-version", "lost-acked"}


class Files(unittest.TestCase):
    def test_every_scenario_loads_and_names_known_properties(self):
        self.assertTrue(FILES)
        names = set()
        for p in FILES:
            sc = scenario.load(p)
            self.assertNotIn(sc["name"], names, p)
            names.add(sc["name"])
            self.assertTrue(os.path.basename(p).startswith(sc["name"]), p)
            ex = sc["expect"]
            for k in ("holds", "violates", "allow"):
                self.assertFalse(set(ex.get(k, [])) - KNOWN, "%s: unknown property in %s" % (p, k))
            scenario.command(sc, "sc-x-r1")       # the arguments render


class Xfail(unittest.TestCase):
    sc = {"xfail": [{"images": ["v19.2.7"], "reason": "r3"}, {"images": ["*-kc"], "reason": "kc"}]}

    def test_patterns(self):
        self.assertEqual(scenario.xfail_reason(self.sc, "v19.2.7"), "r3")
        self.assertIsNone(scenario.xfail_reason(self.sc, "v19.2.7-fence"))
        self.assertEqual(scenario.xfail_reason(self.sc, "v19.2.7-kc"), "kc")
        self.assertTrue(scenario.matches("v19.2.7-fix4", ["v19.2.7-fix*"]))
        self.assertFalse(scenario.matches("v19.2.7", ["v19.2.7-fix*"]))

    def test_entries_need_images_and_reason(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"name": "x", "args": {}, "expect": {}, "xfail": [{"images": ["*"]}]}, f)
        try:
            with self.assertRaises(ValueError):
                scenario.load(f.name)
        finally:
            os.unlink(f.name)

    def test_known_bugs_are_expected_on_the_release(self):
        # every scenario that reproduces a known bug says so for the release image
        for p in FILES:
            sc = scenario.load(p)
            if any(s in sc["name"] for s in ("evict-expire", "baseline")):
                self.assertTrue(scenario.xfail_reason(sc, "v19.2.7"), p)


class Judge(unittest.TestCase):
    """scenario judge: recorded runs, each judged for the image it recorded."""

    def setUp(self):
        import contextlib
        import io
        from fscheck import gen
        self.d = tempfile.mkdtemp()
        for name, tag, stale in (("a", "img-a", 5), ("b", "img-b", 0)):
            h = gen.linearizable(seed=1, objects=1, clients=4, ops=3000)
            if stale:
                gen.inject(h, seed=1, stale=stale)
            h.meta = {"ceph_tag": tag}
            h.dump(os.path.join(self.d, "sc-99-x-r1-%s.jsonl.gz" % name))
        self.quiet = lambda: contextlib.redirect_stdout(io.StringIO())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d)

    def scenario(self, **extra):
        p = os.path.join(self.d, "99-x.json")
        with open(p, "w") as f:
            json.dump(dict({"name": "99-x", "args": {}, "expect": {"holds": ["P1", "P3"]}}, **extra), f)
        return p

    def test_per_image_expectations(self):
        with self.quiet():
            # img-a has stale reads: a plain failure, then an expected one, then a known issue
            self.assertEqual(scenario.judge_recorded([self.scenario()], self.d, "unused"), 1)
            self.assertEqual(scenario.judge_recorded(
                [self.scenario(xfail=[{"images": ["img-a"], "reason": "r"}])], self.d, "unused"), 0)
            self.assertEqual(scenario.judge_recorded(
                [self.scenario(known=[{"images": ["img-a"], "allow": ["P3", "P1"], "reason": "r"}])],
                self.d, "unused"), 0)
            # an xfail that matches the clean run is an unexpected pass
            self.assertEqual(scenario.judge_recorded(
                [self.scenario(xfail=[{"images": ["img-*"], "reason": "r"}])], self.d, "unused"), 1)
            # only_on follows each run's recorded image, not the default one
            self.assertEqual(scenario.judge_recorded([self.scenario(only_on=["img-b"])], self.d, "unused"), 0)
            self.assertEqual(scenario.judge_recorded([self.scenario(only_on=["img-a"])], self.d, "unused"), 1)


if __name__ == "__main__":
    unittest.main()
