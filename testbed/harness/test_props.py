#!/usr/bin/env python3
"""Unit tests for props.py on small synthetic histories: python3 harness/test_props.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import props  # noqa: E402

S = 10**9  # ns


def trial(writes, reads, final=None, writer="client1", extra_writers=None):
    d = tempfile.mkdtemp(prefix="props-test-")
    with open(os.path.join(d, "trial.json"), "w") as f:
        json.dump({"writer": writer}, f)
    with open(os.path.join(d, "events.jsonl"), "w") as f:
        f.write(json.dumps({"ev": "workload_start", "t": 0}) + "\n")
    with open(os.path.join(d, "writer.jsonl"), "w") as f:
        for w in writes:
            f.write(json.dumps(dict({"op": "write", "ok": True}, **w)) + "\n")
    for client, ws in (extra_writers or {}).items():
        with open(os.path.join(d, "writer-%s.jsonl" % client), "w") as f:
            for w in ws:
                f.write(json.dumps(dict({"op": "write", "ok": True}, **w)) + "\n")
    by = {}
    for r in reads:
        by.setdefault(r.pop("client", "client2"), []).append(r)
    for client, rs in by.items():
        with open(os.path.join(d, "reader-%s.jsonl" % client), "w") as f:
            for r in rs:
                f.write(json.dumps(dict({"op": "read", "kind": "ok"}, **r)) + "\n")
    if final is not None:
        with open(os.path.join(d, "final.json"), "w") as f:
            json.dump(final, f)
    try:
        return props.check(props.History(d))
    finally:
        shutil.rmtree(d)


def w(v, t, dur=0.1, **kw):  # write of version v starting at t seconds; write() returns halfway
    return dict({"v": v, "t0": int(t * S), "tw": int((t + dur / 2) * S), "t1": int((t + dur) * S)}, **kw)


def r(v, t, path="reopen", client="client2", dur=0.01, **kw):
    return dict({"v": v, "path": path, "client": client, "t0": int(t * S), "t1": int((t + dur) * S)}, **kw)


class Props(unittest.TestCase):
    def test_clean_history_has_no_violations(self):
        res = trial([w(1, 1), w(2, 2), w(3, 3)], [r(1, 1.5), r(2, 2.5), r(3, 3.5), r(3, 3.6, path="fd")])
        self.assertEqual(res["counts"], {"P1": 0, "P2": 0, "P3": 0, "torn": 0, "documented": 0, "P4": 0})

    def test_read_during_write_may_return_old_version(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.02)])  # write(2) has not returned yet
        self.assertEqual(res["counts"]["P3"], 0)

    def test_stale_reopen_breaks_p2_and_p3_weakest_p2(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.5)])
        self.assertEqual((res["counts"]["P2"], res["counts"]["P3"]), (1, 1))
        self.assertEqual(res["weakest"], {"P2": 1})
        self.assertEqual(res["witnesses"]["P2"][0]["required"], 2)

    def test_between_write_return_and_close_is_p3_only(self):
        res = trial([w(1, 1), w(2, 2, dur=1.0)], [r(1, 2.7)])  # write() returned at 2.5, close at 3.0
        self.assertEqual((res["counts"]["P2"], res["counts"]["P3"]), (0, 1))

    def test_stale_fd_read_is_p3_not_p2(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.5, path="fd")])
        self.assertEqual((res["counts"]["P2"], res["counts"]["P3"]), (0, 1))

    def test_monotonic_reads(self):
        res = trial([w(1, 1), w(2, 2), w(3, 3)], [r(3, 3.5, path="fd"), r(2, 3.6, path="fd")])
        self.assertEqual(res["counts"]["P1"], 1)
        self.assertEqual(res["weakest"], {"P1": 1})

    def test_read_your_writes_on_writer_client(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.06, path="fd", client="client1")])  # own write() returned at 2.05
        self.assertEqual(res["counts"]["P1"], 1)

    def test_mmap_staleness_is_documented(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.5, path="mmap")])
        self.assertEqual((res["counts"]["P3"], res["counts"]["documented"]), (0, 1))

    def test_torn_read_allowed_only_when_overlapping_a_write(self):
        res = trial([w(1, 1), w(2, 2)], [r(1, 2.03, kind="torn:1-2"), r(2, 2.5, kind="torn:1-2")])
        self.assertEqual(res["counts"]["torn"], 1)

    def test_window_and_censoring(self):
        reads = [r(1, 1.5)] + [r(1, 2.2 + i * 0.1) for i in range(5)] + [r(2, 3.0)]
        res = trial([w(1, 1), w(2, 2)], reads)
        win = res["longest_window"]
        self.assertFalse(win["censored"])
        self.assertAlmostEqual(win["dur_s"], 0.8, places=2)
        res2 = trial([w(1, 1), w(2, 2)], [r(1, 2.2), r(1, 2.4)])
        self.assertTrue(res2["longest_window"]["censored"])

    def test_p4_fsynced_version_overwritten_by_older_pending_write(self):
        # client2 starts v76 at 15 s and never returns; client1 fsyncs v1000000 at 51 s; final = v76
        zombie = [dict(w(75, 14.8)), {"v": 76, "t0": 15 * S, "t1": 90 * S, "ok": False, "err": "ESHUTDOWN"}]
        healthy = {"client1": [w(1000000, 51, tf=int(51.2 * S))]}
        res = trial(zombie, [], final={"v": 76, "kind": "ok"}, writer="client2", extra_writers=healthy)
        self.assertEqual(res["counts"]["P4"], 1)
        p4 = res["witnesses"]["P4"][0]
        self.assertTrue(p4["final_write_started_before_fsync"])
        self.assertTrue(p4["final_write_never_returned"])

    def test_lost_acknowledged_writes_reported_with_later_error(self):
        ws = [w(v, v) for v in range(1, 6)] + [{"v": 6, "t0": 6 * S, "t1": 70 * S, "ok": False, "err": "ESHUTDOWN"}]
        res = trial(ws, [], final={"v": 2, "kind": "ok"})
        self.assertEqual(res["p4"]["lost_acked"], 3)
        self.assertEqual(res["p4"]["lost_range"], [3, 5])
        self.assertTrue(res["p4"]["error_seen_after"])
        self.assertEqual(res["counts"]["P4"], 0)  # no fsync in this history: P4 proper is not at stake


def aw(v, t, dur=0.1, blk=512, **kw):  # append-mode write of version v: one block at offset (v-1)*blk
    return w(v, t, dur, off=(v - 1) * blk, n=blk, size=v * blk, **kw)


def zr(t, kind="zero", k=1, zero_off=512, length=1024, **kw):  # phantom read (no version)
    extra = {"zero_off": zero_off, "zero_blocks": 1} if kind == "zero" else {"bad_off": zero_off}
    return r(None, t, kind=kind, k=k, len=length, **dict(extra, **kw))


class Phantom(unittest.TestCase):
    def test_clean_append_history(self):
        res = trial([aw(1, 1), aw(2, 2), aw(3, 3)], [r(0, 0.5), r(1, 1.5), r(2, 2.5, path="fd"), r(3, 3.5)])
        self.assertEqual(res["counts"], {"P1": 0, "P2": 0, "P3": 0, "torn": 0, "documented": 0, "P4": 0})
        self.assertEqual(res["phantom"], {"strict": 0, "lenient": 0, "documented": 0})
        self.assertEqual(res["mode"], "append")

    def test_zero_read_during_a_write_is_strict_only(self):
        res = trial([aw(1, 1), aw(2, 2)], [zr(2.02)])  # write(2) runs 2.0..2.1
        self.assertEqual(res["phantom"], {"strict": 1, "lenient": 0, "documented": 0})
        self.assertEqual(res["witnesses"]["phantom"][0]["overlapping_writes"], [2])
        self.assertNotIn("phantom-lenient", res["witnesses"])

    def test_zero_read_with_no_write_in_progress_is_lenient_too(self):
        res = trial([aw(1, 1), aw(2, 2)], [zr(2.5)])
        self.assertEqual(res["phantom"], {"strict": 1, "lenient": 1, "documented": 0})
        wit = res["witnesses"]["phantom-lenient"][0]
        self.assertEqual(wit["bad_version"], 2)             # the zeros sit where version 2 was appended
        self.assertEqual(wit["writer_newest_returned"], 2)
        self.assertAlmostEqual(wit["bad_version_closed_rel_s"], -0.4, places=3)

    def test_garbage_is_phantom(self):
        res = trial([aw(1, 1), aw(2, 2)], [zr(2.5, kind="garbage")])
        self.assertEqual(res["phantom"]["lenient"], 1)
        self.assertEqual(res["witnesses"]["phantom"][0]["bad_version"], 2)

    def test_phantom_is_not_an_error_and_not_stale(self):
        res = trial([aw(1, 1), aw(2, 2)], [zr(2.5)])
        self.assertEqual(res["counts"]["P3"], 0)
        self.assertEqual(res["per_path"]["client2/reopen"], {"reads": 1, "phantom": 1})

    def test_mmap_phantom_is_documented(self):
        res = trial([w(1, 1), w(2, 2)], [r(None, 2.5, path="mmap", kind="zero")])
        self.assertEqual(res["phantom"], {"strict": 0, "lenient": 0, "documented": 1})

    def test_overwrite_mode_zero_read_is_phantom(self):  # overwrite logs carry no k or offsets
        res = trial([w(1, 1), w(2, 2)], [r(None, 2.5, kind="zero", len=16384)])
        self.assertEqual(res["phantom"]["lenient"], 1)
        self.assertEqual(res["mode"], "overwrite")

    def test_append_staleness_uses_k(self):
        res = trial([aw(1, 1), aw(2, 2), aw(3, 3)], [r(2, 3.5), r(2, 3.6, path="fd")])
        self.assertEqual((res["counts"]["P2"], res["counts"]["P3"]), (1, 2))
        self.assertEqual(res["witnesses"]["P3"][0]["required"], 3)

    def test_short_read_during_append_is_fine_and_counted(self):
        res = trial([aw(1, 1), aw(2, 2)], [r(1, 2.02, kind="short", len=700)])
        self.assertEqual(res["short"], 1)
        self.assertEqual(res["counts"]["P3"], 0)
        self.assertEqual(res["phantom"]["strict"], 0)

    def test_short_read_is_still_checked_on_k(self):
        res = trial([aw(1, 1), aw(2, 2), aw(3, 3)], [r(1, 3.5, kind="short", len=700)])
        self.assertEqual((res["short"], res["counts"]["P3"]), (1, 1))

    def test_held_open_writes_set_no_p2_requirement(self):
        res = trial([aw(1, 1, close="held"), aw(2, 2, close="held")], [r(1, 2.5)])
        self.assertEqual((res["counts"]["P2"], res["counts"]["P3"]), (0, 1))

    def test_overwrite_short_read_is_counted_not_error(self):
        res = trial([w(1, 1)], [r(None, 1.5, kind="short", len=100)])
        self.assertEqual(res["short"], 1)
        self.assertEqual(res["per_path"]["client2/reopen"], {"reads": 1, "short": 1})


class DecodeAppend(unittest.TestCase):
    """workload.decode_append on synthetic append-mode files."""

    @classmethod
    def setUpClass(cls):
        import workload
        cls.W = workload

    def f(self, n, nb=1, host=b"client1"):
        return b"".join(self.W.stamped(v, host, b) for v in range(1, n + 1) for b in range(nb))

    def kind(self, buf, nb=1):
        k, kind, _ = self.W.decode_append(buf, nb)
        return k, kind

    def test_prefixes(self):
        self.assertEqual(self.kind(b""), (0, "ok"))
        self.assertEqual(self.kind(self.f(5)), (5, "ok"))
        self.assertEqual(self.kind(self.f(5)[:-100]), (4, "short"))
        self.assertEqual(self.kind(self.f(5)[:7]), (0, "short"))
        self.assertEqual(self.kind(self.f(4, nb=2), nb=2), (4, "ok"))
        self.assertEqual(self.kind(self.f(4, nb=2)[:-512], nb=2), (3, "short"))  # between blocks of v4

    def test_zero(self):
        k, kind, info = self.W.decode_append(self.f(3) + b"\0" * 1024)
        self.assertEqual((k, kind, info["zero_off"], info["zero_blocks"], info["len"]), (3, "zero", 1536, 2, 2560))
        self.assertEqual(self.kind(self.f(3) + b"\0" * 100), (3, "zero"))          # partial trailing zero block
        self.assertEqual(self.kind(self.f(2) + b"\0" * 512 + self.W.stamped(4, b"client1", 0)), (2, "zero"))

    def test_garbage(self):
        self.assertEqual(self.kind(self.f(3) + self.W.stamped(5, b"client1", 0)), (3, "garbage"))  # skipped v4
        self.assertEqual(self.kind(self.f(3) + b"x" * 512), (3, "garbage"))
        buf = bytearray(self.f(3))
        buf[600] = 0                                                                 # stray NUL inside v2
        self.assertEqual(self.kind(bytes(buf)), (1, "garbage"))
        self.assertEqual(self.kind(self.f(4, nb=2), nb=1), (1, "garbage"))          # wrong layout

    def test_describe_misplaced_block(self):
        # what ceph-fuse returned when a short sync read was retried through the object cacher:
        # the newest block at the start of the request, then (page cache) zeros to a page boundary
        buf = self.W.stamped(9, b"client1", 0) + b"\0" * 3584 + self.f(9)[4096:]
        self.assertEqual(self.kind(buf), (0, "zero"))
        m = self.W.describe(buf)
        self.assertEqual(m["blocks"], [[0, 1, "s9/0"], [1, 8, "Z"], [8, 9, "ok"]])
        self.assertEqual(m["nul_runs"], [[512, 4096]])
        self.assertEqual(m["bad_head"][0], 0)

    def test_overwrite_decode_unchanged(self):
        self.assertEqual(self.W.decode(self.W.payload(7, 32)), (7, "ok"))
        self.assertEqual(self.W.decode(b""), (None, "short"))
        self.assertEqual(self.W.decode(b"\0" * 512), (None, "zero"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
