"""Build a History from a testbed run directory (testbed/harness/run_trial.py, zombie.py).

Files read: trial.json, events.jsonl, writer.jsonl, writer-<client>.jsonl, reader-<client>.jsonl,
final.json. Nothing else in the run directory (daemon logs, props.json) is used.
"""
import json
import os

from .model import DEFAULT_KEY, INF, History, Read, Write

CONTENT = ("fd", "reopen", "mmap")


def _json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def _jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # the last line of a killed process can be torn
    return out


def load_run(d):
    meta = _json(os.path.join(d, "trial.json"), {})
    events = _jsonl(os.path.join(d, "events.jsonl"))
    h = History(writes=[], reads=[], name=os.path.basename(os.path.normpath(d)))
    # the image and kernel the run used, when the harness recorded them
    h.meta = {k: meta[k] for k in ("ceph_tag", "kernel") if meta.get(k)}

    for fn in sorted(os.listdir(d)):
        if fn == "writer.jsonl":
            client = meta.get("writer", "writer")
        elif fn.startswith("writer-") and fn.endswith(".jsonl"):
            client = fn[len("writer-"):-len(".jsonl")]
        else:
            continue
        recs = _jsonl(os.path.join(d, fn))
        mine = []
        for r in recs:
            if r.get("op") != "write":
                continue
            ack = r.get("tw", r["t1"] if r.get("ok") else None)
            if not r.get("ok") and r.get("tw") is not None:
                # the cycle reported an error after write() returned (close or fsync failed):
                # its outcome is unknown, so it is a pending write (it may or may not take effect)
                ack = None
            mine.append(Write(
                client=r.get("host") or client, v=r["v"], inv=r["t0"], res=INF if ack is None else ack,
                close=r["t1"] if r.get("ok") and r.get("close") != "held" else None,
                fsync=r.get("tf"), ok=bool(r.get("ok")), err=r.get("err") or (
                    r.get("close") if r.get("close") not in (None, "ok", "held") else None),
                off=r.get("off"), n=r.get("n"), end=r.get("t1", INF)))
        h.writes += mine
        # The writer logs a cycle only when it ends. A writer killed mid-cycle (no "stop" record)
        # leaves its next version in flight: add it as a pending write, invoked no later than the
        # end of the previous cycle (an earlier invocation only makes the check more permissive).
        start = next((r for r in recs if r.get("op") == "start"), None)
        if start is not None and not any(r.get("op") == "stop" for r in recs):
            host = start.get("host") or client
            if mine:
                nxt, inv = max(w.v for w in mine) + 1, max(w.end for w in mine if w.end != INF)
            else:
                nxt, inv = start.get("args", {}).get("start_version", 0) + 1, start["t0"]
            h.writes.append(Write(client=host, v=nxt, inv=inv, err="never returned (writer killed)"))

    for fn in sorted(os.listdir(d)):
        if not (fn.startswith("reader-") and fn.endswith(".jsonl")):
            continue
        client = fn[len("reader-"):-len(".jsonl")]
        for r in _jsonl(os.path.join(d, fn)):
            if r.get("op") != "read" or r.get("path") not in CONTENT:
                continue
            extra = {k: r[k] for k in ("k", "len", "zero_off", "zero_blocks", "bad_off", "map") if k in r}
            h.reads.append(Read(client=client, path=r["path"], inv=r["t0"], res=r["t1"], v=r.get("v"),
                                kind=r.get("kind", "ok"), err=r.get("err"), extra=extra))
    h.reads.sort(key=lambda r: r.inv)

    h.origin = next((e["t"] for e in events if e.get("ev") == "workload_start"), None)
    if h.origin is None:
        ts = [w.inv for w in h.writes] + [r.inv for r in h.reads]
        h.origin = min(ts) if ts else 0
    h.mode = meta.get("writer_mode") or ("append" if any(w.off is not None for w in h.writes) else "overwrite")

    final = _json(os.path.join(d, "final.json"))
    if final is not None:
        # the verifying mount reads after the run ended: later than every logged operation
        last = max([w.end for w in h.writes if w.end != INF] + [r.res for r in h.reads]
                   + [e["t"] for e in events if "t" in e], default=0)
        h.final[DEFAULT_KEY] = Read(client="verify", path="final", inv=last + 1, res=last + 2, v=final.get("v"),
                       kind=final.get("kind", "ok"))

    # an "evicted" event refers to the target of the partition in progress
    target = None
    for e in events:
        if e.get("ev") == "fault_start":
            target = e.get("target")
        elif e.get("ev") == "evicted":
            client = e.get("client") or target
            if client:
                h.evictions.setdefault(client, e["t"])
    return h
