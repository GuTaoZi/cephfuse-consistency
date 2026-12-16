"""fscheck must agree with testbed/harness/props.py on every recorded run.

props.py is the checker the analysis docs were written with; fscheck keeps its definitions of
P1-P4, torn and phantom and adds L, F and unknown versions. Set FSCHECK_RUNS to a directory of
run directories (default: testbed/runs); runs absent on this machine are skipped.

Known, intended differences:
  - a writer killed mid-cycle: fscheck adds its in-flight version as a pending write. A final
    state or read holding that version is recognised (props.py ranks the unknown version oldest),
    and because that write never returned it is not "older" than later writes: P4 (a) holds and
    only F (fencing) is violated, as docs/analysis/result3-zombie-overwrite.md argues. Such runs
    are not compared on P4 and lost-acked, and not at all if a read returned the in-flight version.

fscheck orders versions by real-time precedence (spec section 1) and props.py by acknowledgement
order; with one writer at a time, as in every recorded run, the two coincide.
Quarantined trials (any directory with "invalid" in its path) are not compared.
"""
import glob
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "testbed", "harness"))

from fscheck.checks import check   # noqa: E402
from fscheck.harness import load_run   # noqa: E402

RUNS = os.environ.get("FSCHECK_RUNS", os.path.join(ROOT, "testbed", "runs"))


def runs():
    out = []
    for d in sorted(glob.glob(os.path.join(RUNS, "*")) + glob.glob(os.path.join(RUNS, "*", "*"))):
        if "invalid" in os.path.relpath(d, RUNS):
            continue
        if os.path.isdir(d) and (glob.glob(os.path.join(d, "reader-*.jsonl")) or glob.glob(os.path.join(d, "writer*.jsonl"))):
            out.append(d)
    return out


def killed_writer(d):
    for fn in glob.glob(os.path.join(d, "writer*.jsonl")):
        with open(fn) as f:
            if '"op": "stop"' not in f.read().replace('"op":"stop"', '"op": "stop"'):
                return True
    return False


def compare(d):
    import props
    p = props.check(props.History(d))
    f = check(load_run(d))
    pc, fc = p["counts"], f["counts"]
    pairs = {"P1": (pc["P1"], fc["P1"]), "P2": (pc["P2"], fc["P2"]), "P3": (pc["P3"], fc["P3"]),
             "torn": (pc["torn"], fc["torn"]), "phantom": (p["phantom"]["strict"], fc["phantom"]),
             "phantom-lenient": (p["phantom"]["lenient"], fc["phantom-lenient"]),
             "P4": (pc["P4"], fc["P4"]), "documented-P3": (pc["documented"], f["documented"].get("P3", 0))}
    if killed_writer(d):
        pairs.pop("P4")     # a final state holding the in-flight version: see the module docstring
        known = {w["v"] for w in props.History(d).writes}
        if any(r.v is not None and r.v not in known for r in load_run(d).reads):
            pairs = {}      # reads of the in-flight version: see the module docstring
    else:
        pairs["lost-acked"] = (p["p4"].get("lost_acked"), f["P4"].get("lost_acked"))
    return {k: v for k, v in pairs.items() if v[0] != v[1]}


class AgreesWithProps(unittest.TestCase):
    def test_all_runs(self):
        rs = runs()
        if not rs:
            self.skipTest("no runs under %s" % RUNS)
        bad = {}
        for d in rs:
            diff = compare(d)
            if diff:
                bad[os.path.basename(d)] = diff
        self.assertEqual(bad, {}, "%d of %d runs differ" % (len(bad), len(rs)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--report":
        rs = runs()
        n = 0
        for d in rs:
            diff = compare(d)
            if diff:
                n += 1
                print(os.path.basename(d), diff)
        print("%d runs compared, %d differ" % (len(rs), n))
    else:
        unittest.main()
