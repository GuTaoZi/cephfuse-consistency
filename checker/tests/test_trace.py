"""The adapter for the Ceph client's own record (fscheck/trace.py), on hand-written traces."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fscheck.checks import check   # noqa: E402
from fscheck.cli import load   # noqa: E402
from fscheck.model import INF   # noqa: E402

INO = "0x10000000000"
A, B, C = "a" * 16, "b" * 16, "c" * 16


class Trace:
    """Writes one <client>-history.jsonl as the recorder would; times in ms, stored as ns."""

    def __init__(self, d, client, block=512):
        self.path = os.path.join(d, client + "-history.jsonl")
        open(self.path, "w").close()
        self.emit({"type": "trace", "format": "fscheck-ceph-trace/1", "name": "client." + client,
                   "pid": 1, "block": block, "t": 0})

    def emit(self, rec):
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def op(self, op, fh, t0, t1, r=0, **kw):
        self.emit(dict({"op": op, "fh": fh, "ino": INO, "t0": t0 * 10 ** 6, "t1": t1 * 10 ** 6, "r": r}, **kw))

    def cycle(self, fh, t, blocks, r=0, flush=0, fsync=None):
        """open, write the blocks [(index, digest)], optional fsync, close: t..t+4 ms"""
        self.op("open", fh, t, t + 1, flags=1)
        self.op("write", fh, t + 1, t + 2, r=512 * len(blocks) if r == 0 else r,
                off=512 * blocks[0][0], len=512 * len(blocks), blocks=[list(b) for b in blocks])
        if fsync is not None:
            self.op("fsync", fh, t + 2, t + 3, r=fsync)
        self.op("flush", fh, t + 3, t + 4, r=flush)
        self.op("release", fh, t + 4, t + 4)

    def read(self, fh, t, blocks, reopen=True):
        if reopen:
            self.op("open", fh, t, t + 1, flags=0)
        self.op("read", fh, t + 1, t + 2, r=512 * len(blocks), off=512 * blocks[0][0], len=512 * len(blocks),
                blocks=[list(b) for b in blocks])
        if reopen:
            self.op("flush", fh, t + 2, t + 3)
            self.op("release", fh, t + 3, t + 3)


class Adapter(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def run_check(self):
        return check(load(self.d))

    def test_clean_history_passes(self):
        w, r = Trace(self.d, "client1"), Trace(self.d, "client2")
        w.cycle("0x1", 0, [(0, A), (1, B)])
        r.read("0x2", 10, [(0, A), (1, B)])
        w.cycle("0x1", 20, [(0, C), (1, A)])
        r.read("0x2", 30, [(0, C), (1, A)])
        v = Trace(self.d, "client3-verify")
        v.read("0x3", 40, [(0, C), (1, A)])
        res = self.run_check()
        self.assertEqual(res["verdict"], "pass", res["violated"])
        self.assertEqual(len(load(self.d).final), 2)

    def test_stale_read_after_close(self):
        w, r = Trace(self.d, "client1"), Trace(self.d, "client2")
        w.cycle("0x1", 0, [(0, A)])
        w.cycle("0x1", 10, [(0, B)])
        r.read("0x2", 20, [(0, A)])          # B was closed at 14 ms
        c = self.run_check()["counts"]
        self.assertGreaterEqual(c.get("P3", 0), 1)
        self.assertGreaterEqual(c.get("P2", 0), 1)    # a fresh open after the close: close-to-open
        self.assertGreaterEqual(c.get("L", 0), 1)

    def test_lost_write_that_close_acknowledged(self):
        w = Trace(self.d, "client1")
        w.cycle("0x1", 0, [(0, A)])
        w.cycle("0x1", 10, [(0, B)])
        Trace(self.d, "client3-verify").read("0x3", 30, [(0, A)])
        res = self.run_check()
        self.assertGreaterEqual(res["counts"].get("L", 0), 1)
        self.assertGreaterEqual(res["counts"].get("lost-acked", 0), 1)

    def test_failed_close_is_an_unknown_outcome(self):
        w = Trace(self.d, "client1")
        w.cycle("0x1", 0, [(0, A)])
        w.cycle("0x1", 10, [(0, B)], flush=-108)     # close() reported the loss
        Trace(self.d, "client3-verify").read("0x3", 30, [(0, A)])
        h = load(self.d)
        self.assertEqual([x.res for x in h.writes if x.v == 2], [INF])
        self.assertEqual(self.run_check()["verdict"], "pass")

    def test_misplaced_and_zero_blocks(self):
        w, r = Trace(self.d, "client1"), Trace(self.d, "client2")
        w.cycle("0x1", 0, [(0, A), (1, B)])
        r.read("0x2", 10, [(0, B), (1, B)])          # block 0 holds block 1's data
        r.read("0x2", 20, [(0, A), (1, "z")])        # zeros nobody wrote, at the end
        c = self.run_check()["counts"]
        self.assertEqual(c.get("phantom-misplaced", 0), 1)
        self.assertEqual(c.get("phantom-zero-tail", 0), 1)

    def test_read_past_the_end_is_the_initial_version(self):
        w, r = Trace(self.d, "client1"), Trace(self.d, "client2")
        r.read("0x2", 0, [(0, "eof")])
        w.cycle("0x1", 10, [(0, A)])
        r.read("0x2", 20, [(0, "eof")])              # the file was written and closed at 14 ms
        c = self.run_check()["counts"]
        self.assertGreaterEqual(c.get("P3", 0), 1)

    def test_write_after_eviction_breaks_fencing(self):
        w = Trace(self.d, "client1")
        w.cycle("0x1", 0, [(0, A)])
        with open(os.path.join(self.d, "events.jsonl"), "w") as f:
            f.write(json.dumps({"ev": "fault_start", "t": 5 * 10 ** 6, "target": "client2"}) + "\n")
            f.write(json.dumps({"ev": "evicted", "t": 6 * 10 ** 6}) + "\n")
        z = Trace(self.d, "client2")
        z.op("open", "0x9", 1, 2, flags=1)
        z.op("write", "0x9", 7, 8, r=512, off=0, len=512, blocks=[[0, B]])   # sent after its eviction
        Trace(self.d, "client3-verify").read("0x3", 30, [(0, B)])
        res = self.run_check()
        self.assertTrue(res["F"]["applies"])
        self.assertGreaterEqual(res["counts"].get("F", 0), 1)

    def test_refusal_reports_the_loss(self):
        w = Trace(self.d, "client1")
        w.cycle("0x1", 0, [(0, A)])
        w.cycle("0x1", 10, [(0, B)])              # acknowledged, then lost
        Trace(self.d, "client3-verify").read("0x3", 30, [(0, A)])
        res = self.run_check()
        self.assertTrue(res["P4"]["ack_lost_silently"])
        w.emit({"op": "refused", "t": 20 * 10 ** 6})   # a later call failed: the loss was reported
        res = self.run_check()
        self.assertGreaterEqual(res["counts"].get("lost-acked", 0), 1)
        self.assertFalse(res["P4"]["ack_lost_silently"])

    def test_eviction_times(self):
        w = Trace(self.d, "client1")
        w.cycle("0x1", 0, [(0, A)])
        w.emit({"op": "blocklisted", "t": 9 * 10 ** 6})
        self.assertEqual(load(self.d).evictions, {"client1": 9 * 10 ** 6})   # no harness: the notice
        with open(os.path.join(self.d, "events.jsonl"), "w") as f:
            f.write(json.dumps({"ev": "workload_start", "t": 0}) + "\n")
        self.assertEqual(load(self.d).evictions, {})                          # the harness saw none

    def test_paths(self):
        w, r = Trace(self.d, "client1"), Trace(self.d, "client2")
        w.cycle("0x1", 0, [(0, A)])
        r.op("open", "0x2", 5, 6, flags=0)
        r.read("0x2", 6, [(0, A)], reopen=False)     # the first read on a fresh handle
        r.read("0x2", 20, [(0, A)], reopen=False)    # a later read on the same handle
        paths = [x.path for x in load(self.d).reads]
        self.assertEqual(paths, ["reopen", "fd"])

    def test_auto_prefers_the_workload_logs(self):
        Trace(self.d, "client1").cycle("0x1", 0, [(0, A)])
        self.assertEqual(load(self.d).meta.get("source"), "ceph-client-trace")
        open(os.path.join(self.d, "writer.jsonl"), "w").close()
        self.assertNotEqual(load(self.d).meta.get("source"), "ceph-client-trace")
        self.assertEqual(load(self.d, "recorder").meta.get("source"), "ceph-client-trace")


if __name__ == "__main__":
    unittest.main()
