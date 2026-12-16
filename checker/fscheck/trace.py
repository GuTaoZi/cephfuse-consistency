"""Build a History from the Ceph client's own record of what it served (fscheck-ceph-trace/1).

A client built with the history recorder (testbed/patches/recorder) writes, when
client_history_file is set, one JSON line per open, create, read, write, flush, fsync and
release that ceph-fuse or a libcephfs ll_* caller made: its start and end time, its result,
and a digest of each block it read or wrote whole. The harness keeps one file per mount,
<client>-history.jsonl. This module turns them into a history of block registers:

- object: one block of one file, key "<inode>:<block index>";
- version: each distinct content written to that block, numbered by the writes' start
  (0 = the block does not exist yet, what a read past the end of the file returns);
- write: one write() call; close() and fsync() acknowledge it at the next flush and fsync
  on the same file handle; if one of those fails, the write's outcome is unknown (pending);
- read: one per block that a read() returned whole; zeros that no write produced and
  content written to another block are bad reads, shaped over the whole read call;
- final: the reads of the mount whose name contains "verify" (the harness's fresh mount);
- errors: a failed call, or a metadata call the client refused because it is blocklisted,
  is the error a program got, for the durability check;
- evictions: from the harness's events.jsonl if present, else when the client noticed.

What the record cannot show: reads that the kernel page cache serves never reach the client.
With the page cache on, the reads in the history are the cache misses only; writes, closes
and fsyncs all reach it.
"""
import bisect
import collections
import glob
import json
import os

from .harness import _jsonl
from .model import INF, History, Read, Write

FORMAT = "fscheck-ceph-trace/1"
SUFFIX = "-history.jsonl"
UNKNOWN = 10 ** 9          # versions of contents that no recorded write produced start here


def trace_files(d):
    return sorted(glob.glob(os.path.join(d, "*" + SUFFIX)))


def _read_trace(path):
    head, recs = None, []
    for d in _jsonl(path):   # the last line of a killed client can be torn; _jsonl drops it
        if d.get("type") == "trace":
            if d.get("format") != FORMAT:
                raise ValueError("%s: format %r, expected %r" % (path, d.get("format"), FORMAT))
            head = head or d
        else:
            recs.append(d)
    if head is None:
        raise ValueError("%s: no fscheck-ceph-trace header" % path)
    return head, recs


def _runs(labels):
    """[[start, end, label], ...] over consecutive equal labels, the shape fscheck reads."""
    out = []
    for i, lab in enumerate(labels):
        if out and out[-1][2] == lab and out[-1][1] == i:
            out[-1][1] = i + 1
        else:
            out.append([i, i + 1, lab])
    return out


def load_traces(d, files=None):
    files = files or trace_files(d)
    if not files:
        raise ValueError("%s: no *%s files" % (d, SUFFIX))
    h = History(writes=[], reads=[], name=os.path.basename(os.path.normpath(d)))
    h.mode = "overwrite"
    h.meta = {"source": "ceph-client-trace"}
    writes, reads, failures, noticed, refused = [], [], [], {}, {}

    for path in files:
        client = os.path.basename(path)[:-len(SUFFIX)]
        head, recs = _read_trace(path)
        h.meta.setdefault("block", head.get("block"))
        fhs = {}                       # live file handles: fh -> {ino, opened, reads}
        pending = collections.defaultdict(list)   # fh -> writes not yet closed
        for r in recs:
            op, fh = r.get("op"), r.get("fh")
            if op in ("open", "create"):
                if r["r"] >= 0 and fh:
                    fhs[fh] = {"ino": r["ino"], "opened": r["t1"], "reads": 0}
                else:
                    failures.append((client, r["ino"], r["t0"], "%s: %d" % (op, r["r"])))
            elif op == "write":
                w = {"client": client, "ino": r["ino"], "t0": r["t0"], "t1": r["t1"], "ok": r["r"] >= 0,
                     "blocks": r["blocks"], "close": None, "fsync": None, "err": None}
                if r["r"] < 0:
                    w["err"] = "write: %d" % r["r"]
                    failures.append((client, r["ino"], r["t0"], w["err"]))
                writes.append(w)
                pending[fh].append(w)
            elif op in ("flush", "fsync"):
                slot = "close" if op == "flush" else "fsync"
                for w in pending[fh]:
                    if w["t1"] > r["t0"] or w[slot] is not None:
                        continue
                    if r["r"] < 0:
                        w["ok"], w["err"] = False, w["err"] or "%s: %d" % (op, r["r"])
                    elif op == "flush":
                        w["close"] = r["t1"]
                    else:
                        w["fsync"] = r["t1"]
                if r["r"] < 0:
                    failures.append((client, r["ino"], r["t0"], "%s: %d" % (op, r["r"])))
                if op == "flush":
                    pending[fh] = [w for w in pending[fh] if w["close"] is None and w["ok"]]
            elif op == "release":
                fhs.pop(fh, None)
                pending.pop(fh, None)
            elif op == "read":
                f = fhs.get(fh, {"ino": r["ino"], "opened": None, "reads": 0})
                reads.append({"client": client, "ino": r["ino"], "t0": r["t0"], "t1": r["t1"], "r": r["r"],
                              "blocks": r["blocks"], "opened": f["opened"] if f["reads"] == 0 else None,
                              "final": "verify" in client})
                f["reads"] += 1
            elif op == "blocklisted":
                noticed.setdefault(client, r["t"])
            elif op == "refused":
                # a metadata call refused because the client is blocklisted: an error the
                # caller got, though not on a call the recorder hooks (lookup, getattr, ...)
                refused.setdefault(client, r["t"])

    # versions: each distinct content of a block, in order of the writes' start
    by_key = collections.defaultdict(list)
    for w in writes:
        for i, dg in w["blocks"]:
            if dg is not None:
                by_key["%s:%d" % (w["ino"], i)].append((w, dg))
    version, written_anywhere = {}, set()
    for key, ws in by_key.items():
        ws.sort(key=lambda x: x[0]["t0"])
        vs = version[key] = {}
        for w, dg in ws:
            vs.setdefault(dg, len(vs) + 1)
            written_anywhere.add(dg)
            cycle_ok = w["ok"] and w["close"] is not None
            known = w["ok"]          # a failure after write() returned leaves the outcome unknown
            end = w["close"] or w["t1"]
            # an fsync() that returned keeps its meaning even if the close() after it failed
            h.writes.append(Write(client=w["client"], v=vs[dg], inv=w["t0"], res=w["t1"] if known else INF,
                                  close=w["close"] if cycle_ok else None, fsync=w["fsync"],
                                  ok=cycle_ok, err=w["err"], end=end, key=key))
    # a failed call on a file reports an error for each of its blocks (durability, lenient
    # reading); as an unfinished write nobody saw it can be left out, so it adds no violation
    fresh = UNKNOWN * 10
    for client, ino, t0, err in failures:
        for key in [k for k in by_key if k.startswith(ino + ":")]:
            fresh += 1
            h.writes.append(Write(client=client, v=fresh, inv=t0, err=err, end=t0, key=key))
    # a refused call is an error for every block the client wrote (its first refusal is enough)
    for client, t in refused.items():
        for key in [k for k, ws in by_key.items() if any(w["client"] == client for w, _ in ws)]:
            fresh += 1
            h.writes.append(Write(client=client, v=fresh, inv=t, err="refused: blocklisted", end=t, key=key))

    closes = sorted(w.close for w in h.writes if w.close is not None)
    unknown = collections.defaultdict(dict)
    for r in reads:
        if r["r"] < 0:
            continue
        entries, labels = [], []
        for i, val in r["blocks"]:
            # not observed: covered in part ("null"), cut by the end of the data ("short:n"), or
            # not returned by a short read inside the file ("gap"; the caller asks again)
            if val is None or val == "gap" or str(val).startswith("short"):
                labels.append("ok")
                continue
            key = "%s:%d" % (r["ino"], i)
            vs = version.get(key, {})
            if val == "eof":
                entries.append((key, 0, "ok"))
                labels.append("ok")
            elif val in vs:
                entries.append((key, vs[val], "ok"))
                labels.append("ok")
            elif val == "z":
                entries.append((key, None, "zero"))
                labels.append("Z")
            elif val in written_anywhere:
                entries.append((key, None, "garbage"))      # another block's content
                labels.append("M")
            else:
                u = unknown[key].setdefault(val, UNKNOWN + len(unknown[key]))
                entries.append((key, u, "ok"))               # no recorded write produced it
                labels.append("ok")
        shape = {"map": {"blocks": _runs(labels)}}
        # close-to-open applies to the first read on a freshly opened handle when no close
        # fell between that open and the read: then the read's start stands for the open
        path = "fd"
        if r["opened"] is not None:
            j = bisect.bisect_right(closes, r["opened"])
            if j == len(closes) or closes[j] > r["t0"]:
                path = "reopen"
        for key, v, kind in entries:
            rd = Read(client=r["client"], path="final" if r["final"] else path, inv=r["t0"], res=r["t1"],
                      v=v, kind=kind, extra=shape if kind != "ok" else None, key=key)
            if r["final"]:
                if key not in h.final or h.final[key].res < rd.res:
                    h.final[key] = rd
            else:
                h.reads.append(rd)
    h.reads.sort(key=lambda r: r.inv)

    # evictions: from the harness's events, as for the workload's logs; without a harness (a
    # real cluster), when each client noticed it, which is later than the eviction itself, so
    # the fencing check is then more lenient
    events_path = os.path.join(d, "events.jsonl")
    events = _jsonl(events_path)
    target = None
    for e in events:
        if e.get("ev") == "fault_start":
            target = e.get("target")
        elif e.get("ev") == "evicted":
            c = e.get("client") or target
            if c:
                h.evictions.setdefault(c, e["t"])
    if not os.path.exists(events_path):
        h.evictions = dict(noticed)
    h.origin = next((e["t"] for e in events if e.get("ev") == "workload_start"), None)
    if h.origin is None:
        ts = [w.inv for w in h.writes] + [r.inv for r in h.reads]
        h.origin = min(ts) if ts else 0
    return h
