#!/usr/bin/env python3
"""Versioned workload for cross-client consistency measurement (runs inside a client container).

writer: every --interval seconds, version v is written to <dir>/data and a new file <dir>/f<v>
        is created (with --create).
          --mode overwrite  (default) v replaces the whole file in place: same size every time,
                            open/pwrite(off 0)/[fsync]/close, --blocks 512-byte blocks (32).
          --mode append     v is appended at the current end of the file: open/pwrite(at the end)/
                            [fsync]/close, buffered, --blocks blocks per version (default 1), so the
                            file holds versions 1..N in order and a read sees a prefix 1..k.
          --hold-open       open the file once and keep it open (no close per version), so the
                            client keeps buffered data and its Fb cap between versions.
toucher: every --interval seconds, utime(<dir>/data) (a setattr: the MDS xlocks the filelock),
        the third client in the reproducer of Ceph tracker #82875.
reader: one thread per access path, each in its own loop, logging every observation:
        fd      pread on an fd opened once at start (kernel page cache with keep_cache)
        reopen  open/pread/close every time (close-to-open path)
        mmap    read a long-lived shared mapping
        stat    stat(data) -> mtime/size (attribute cache)
        readdir listdir(dir) -> highest f<v> present
        lookup  stat(f<k+1>) probing -> highest f<v> resolvable by name

In append mode content readers read the whole file (until EOF) and report k, the number of
complete versions in the prefix they saw, as v; see decode_append() for the kinds.

Every log line is JSON with wall-clock ns timestamps (t0 before the syscall, t1 after).
Containers share the host kernel clock, so timestamps are comparable across clients.
Python 3.9 compatible (CentOS Stream 9 in the Ceph image).
"""
import argparse
import errno
import json
import mmap
import os
import re
import signal
import socket
import sys
import threading
import time

BLOCK = 512
STAMP = re.compile(rb"v=(\d{12}) w=(\S+) blk=(\d{4}) ")
HOST = socket.gethostname()
stop = threading.Event()


def now():
    return time.time_ns()


def payload(v, nblocks):
    return b"".join(stamped(v, HOST.encode(), b) for b in range(nblocks))


def decode(buf):
    """Return (version, kind) where kind is ok | torn | zero | short | garbage."""
    if not buf:
        return None, "short"
    vs = set()
    for off in range(0, len(buf), BLOCK):
        blk = buf[off:off + BLOCK]
        if blk.count(0) == len(blk):
            return None, "zero"
        m = STAMP.match(blk)
        if not m:
            return None, "garbage"
        vs.add(int(m.group(1)))
    if len(vs) > 1:
        return min(vs), "torn:%d-%d" % (min(vs), max(vs))
    return vs.pop(), "ok"


def stamped(v, host, b):
    head = b"v=%012d w=%s blk=%04d " % (v, host, b)
    return head + b"." * (BLOCK - len(head) - 1) + b"\n"


def decode_append(buf, nblocks=1):
    """Decode a read of an append-mode file, which must be a prefix of versions 1, 2, ...,
    each nblocks stamped blocks (block i holds v = i // nblocks + 1, blk = i % nblocks).

    Returns (k, kind, info): k = complete versions in the longest valid prefix, kind one of
      ok       the read ends exactly at a version boundary after k whole versions (k=0: empty)
      short    every byte is valid stamped data, but the read ends inside version k+1
               (inside a block, or between the blocks of one version)
      zero     some 512-byte block in the returned length (a trailing partial one included) is
               all zero bytes: data no write produced (a hole read as zeros)
      garbage  some block is neither all zero nor the expected stamped block
    info: {"len", "zero_off": first all-zero block offset, "zero_blocks", "bad_off": first
    garbage block offset}, only the keys that apply besides len."""
    info = {"len": len(buf)}
    good = 0          # whole valid blocks before the first bad one
    zero_off = bad_off = None
    zero_blocks = 0
    n = len(buf)
    for off in range(0, n, BLOCK):
        blk = buf[off:off + BLOCK]
        i = off // BLOCK
        if blk.count(0) == len(blk):
            zero_blocks += 1
            if zero_off is None:
                zero_off = off
            continue
        if zero_off is not None or bad_off is not None:
            if bad_off is None and not _valid_block(blk, i, nblocks):
                bad_off = off
            continue
        if not _valid_block(blk, i, nblocks):
            bad_off = off
            continue
        if len(blk) == BLOCK:
            good += 1
    if zero_off is not None:
        info.update(zero_off=zero_off, zero_blocks=zero_blocks)
        if bad_off is not None:
            info["bad_off"] = bad_off
        return good // nblocks, "zero", info
    if bad_off is not None:
        info["bad_off"] = bad_off
        return good // nblocks, "garbage", info
    k = good // nblocks
    if n == k * nblocks * BLOCK:
        return k, "ok", info
    return k, "short", info


def _valid_block(blk, i, nblocks):
    """blk (a trailing partial block allowed) is a prefix of stamped block i of some writer host."""
    v, b = i // nblocks + 1, i % nblocks
    pre = b"v=%012d w=" % v
    if len(blk) <= len(pre):
        return pre.startswith(blk)
    if not blk.startswith(pre):
        return False
    sp = blk.find(b" ", len(pre))
    if sp < 0:                                  # cut inside the host name
        return all(c > 0x20 for c in blk[len(pre):])
    host = blk[len(pre):sp]
    return len(host) > 0 and stamped(v, host, b)[:len(blk)] == blk


def describe(buf, nblocks=1, max_segs=24):
    """Compact map of a phantom read: runs of NUL bytes, and runs of blocks by class
    (ok = the stamped block expected at that index; Z = all zero; z = some NUL bytes;
    s<v>/<blk> = a stamped block of another index; X = anything else), plus the first bytes
    of the first block that is neither ok nor Z."""
    nul = [[m.start(), m.end()] for m in re.finditer(b"\0+", buf)]
    segs, head = [], None
    for off in range(0, len(buf), BLOCK):
        blk = buf[off:off + BLOCK]
        i = off // BLOCK
        if blk.count(0) == len(blk):
            c = "Z"
        elif _valid_block(blk, i, nblocks):
            c = "ok"
        elif 0 in blk:
            c = "z"
        else:
            m = STAMP.match(blk)
            c = "s%d/%d" % (int(m.group(1)), int(m.group(3))) if m else "X"
        if c not in ("ok", "Z") and head is None:
            head = [off, blk[:64].decode("latin-1")]
        if segs and segs[-1][2] == c:
            segs[-1][1] = i + 1
        else:
            segs.append([i, i + 1, c])
    out = {"nul_runs": nul[:16], "n_nul_runs": len(nul), "blocks": segs[:max_segs], "n_segs": len(segs)}
    if head:
        out["bad_head"] = head
    return out


class Log:
    def __init__(self, path):
        self.path = path
        self.f = open(path, "a", buffering=1)
        self.lock = threading.Lock()

    def emit(self, **rec):
        rec.setdefault("host", HOST)
        line = json.dumps(rec, separators=(",", ":"))
        with self.lock:
            self.f.write(line + "\n")


def err_name(e):
    return errno.errorcode.get(e.errno, str(e.errno)) if isinstance(e, OSError) else type(e).__name__


# ---------------------------------------------------------------- writer
def run_writer(a, log):
    d = a.dir
    os.makedirs(d, exist_ok=True)
    data = os.path.join(d, "data")
    v = a.start_version
    append = a.mode == "append"
    # append: this is the only writer, so it tracks the end of the file itself instead of using
    # O_APPEND (which makes ceph-fuse fetch the size from the MDS before every write)
    end = os.stat(data).st_size if append and os.path.exists(data) else 0
    held = os.open(data, os.O_WRONLY | os.O_CREAT, 0o644) if a.hold_open else None
    while not stop.is_set() and (a.count == 0 or v < a.start_version + a.count):
        v += 1
        buf = payload(v, a.blocks)
        rec = {"op": "write", "v": v}
        if append:
            rec["off"] = end
        t0 = now()
        try:
            fd = held if held is not None else os.open(data, os.O_WRONLY | os.O_CREAT, 0o644)
            try:
                n = os.pwrite(fd, buf, end if append else 0)
                rec["n"] = n
                if append:
                    end += n
                rec["tw"] = now()          # write() returned: P3's commit point
                if a.fsync:
                    os.fsync(fd)
                    rec["tf"] = now()      # fsync() returned: P4's durability point
                st = os.fstat(fd)
                rec["mtime"] = st.st_mtime_ns
                rec["size"] = st.st_size   # file size after the write (append: should be off + n)
            finally:
                tc = now()
                try:
                    if held is None:
                        os.close(fd)
                    rec["close"] = "ok" if held is None else "held"
                except OSError as e:
                    rec["close"] = err_name(e)
                rec["tclose"] = now() - tc
            rec["ok"] = rec.get("close") in ("ok", "held")
        except OSError as e:
            rec["ok"] = False
            rec["err"] = err_name(e)
        rec["t0"], rec["t1"] = t0, now()
        log.emit(**rec)
        if a.create:
            t0 = now()
            r2 = {"op": "create", "v": v}
            try:
                fd = os.open(os.path.join(d, "f%06d" % v), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                os.write(fd, b"%d\n" % v)
                os.close(fd)
                r2["ok"] = True
            except OSError as e:
                r2["ok"] = False
                r2["err"] = err_name(e)
            r2["t0"], r2["t1"] = t0, now()
            log.emit(**r2)
        stop.wait(a.interval)
    if held is not None:
        os.close(held)


def run_toucher(a, log):
    data = os.path.join(a.dir, "data")
    while not stop.is_set():
        rec = {"op": "touch"}
        t0 = now()
        try:
            os.utime(data, None)
            rec["ok"] = True
        except OSError as e:
            rec["ok"] = False
            rec["err"] = err_name(e)
        rec["t0"], rec["t1"] = t0, now()
        log.emit(**rec)
        stop.wait(a.interval)


def final_state(a):
    """Read the data file and list f<v> files; print JSON (used on a freshly mounted client)."""
    data = os.path.join(a.dir, "data")
    out = {}
    try:
        with open(data, "rb") as f:
            buf = f.read()
        if a.mode == "append":
            v, kind, info = decode_append(buf, a.blocks)
            out.update(info)
        else:
            v, kind = decode(buf)
        out.update(v=v, kind=kind)
    except OSError as e:
        out.update(v=None, kind="err:" + err_name(e))
    try:
        out["files"] = sorted(n for n in os.listdir(a.dir) if n.startswith("f"))
    except OSError as e:
        out["files"] = []
        out["list_err"] = err_name(e)
    print(json.dumps(out))


def init_file(a):
    os.makedirs(a.dir, exist_ok=True)
    data = os.path.join(a.dir, "data")
    with open(data, "wb") as f:
        if a.mode != "append":   # append: start empty; version v is the v-th appended record
            f.write(payload(0, a.blocks))
        f.flush()
        os.fsync(f.fileno())


# ---------------------------------------------------------------- readers
def reader_loop(name, a, log, op):
    while not stop.is_set():
        rec = {"op": "read", "path": name}
        t0 = now()
        try:
            rec.update(op())
            rec["ok"] = True
        except OSError as e:
            rec["ok"] = False
            rec["err"] = err_name(e)
        except Exception as e:  # mmap SIGBUS surfaces as exceptions in some paths
            rec["ok"] = False
            rec["err"] = type(e).__name__
        rec["t0"], rec["t1"] = t0, now()
        log.emit(**rec)
        stop.wait(a.interval)


def run_readers(a, log):
    data = os.path.join(a.dir, "data")
    size = a.blocks * BLOCK
    paths = a.paths.split(",")
    threads = []

    append = a.mode == "append"

    def content(buf):
        if append:
            k, kind, info = decode_append(buf, a.blocks)
            rec = {"v": k if kind in ("ok", "short") else None, "k": k, "kind": kind}
            rec.update(info)
            if kind in ("zero", "garbage"):
                rec["map"] = describe(buf, a.blocks)
            return rec
        v, kind = decode(buf)
        return {"v": v, "kind": kind, "len": len(buf)}

    def read_file(fd):
        if not append:
            return os.pread(fd, size, 0)
        # whole file: pread until EOF (the file only grows, so later chunks are never older)
        chunks, off = [], 0
        while off < a.max_read:
            b = os.pread(fd, min(1 << 20, a.max_read - off), off)
            if not b:
                break
            chunks.append(b)
            off += len(b)
        return b"".join(chunks)

    if "fd" in paths:
        fd_held = os.open(data, os.O_RDONLY)
        threads.append(("fd", lambda: content(read_file(fd_held))))

    if "reopen" in paths:
        def reopen():
            fd = os.open(data, os.O_RDONLY)
            try:
                return content(read_file(fd))
            finally:
                os.close(fd)
        threads.append(("reopen", reopen))

    if "mmap" in paths and append:
        # a fixed mapping of a growing file would SIGBUS past EOF; not measured in append mode
        log.emit(op="setup_error", path="mmap", err="unsupported in append mode", t0=now())
    elif "mmap" in paths:
        try:
            mfd = os.open(data, os.O_RDONLY)
            mm = mmap.mmap(mfd, size, mmap.MAP_SHARED, mmap.PROT_READ)
            threads.append(("mmap", lambda: content(mm[:size])))
        except OSError as e:
            # e.g. ENODEV: FUSE direct_io (fuse_disable_pagecache) refuses shared mmap
            log.emit(op="setup_error", path="mmap", err=err_name(e), t0=now())

    if "stat" in paths:
        def st():
            s = os.stat(data)
            return {"mtime": s.st_mtime_ns, "size": s.st_size}
        threads.append(("stat", st))

    if "readdir" in paths:
        def rd():
            names = [n for n in os.listdir(a.dir) if n.startswith("f")]
            idx = [int(n[1:]) for n in names if n[1:].isdigit()]
            return {"v": max(idx) if idx else 0, "count": len(idx)}
        threads.append(("readdir", rd))

    if "lookup" in paths:
        state = {"k": 0}

        def lk():
            probes = 0
            while probes < 200:
                try:
                    os.stat(os.path.join(a.dir, "f%06d" % (state["k"] + 1)))
                except FileNotFoundError:
                    break
                state["k"] += 1
                probes += 1
            return {"v": state["k"], "probes": probes}
        threads.append(("lookup", lk))

    # mm[:size] holds the GIL during its page faults, so an mmap read blocked on the network
    # would freeze every other reader thread. Run mmap in its own process, forked before any
    # thread starts; pkill -f workload.py stops it with the parent.
    for name, op in threads:
        if name == "mmap" and os.fork() == 0:
            reader_loop(name, a, Log(log.path), op)
            os._exit(0)
    ts = []
    for name, op in threads:
        if name == "mmap":
            continue
        t = threading.Thread(target=reader_loop, args=(name, a, log, op), daemon=True)
        t.start()
        ts.append(t)
    while not stop.is_set():
        stop.wait(0.5)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("role", choices=["writer", "reader", "init", "final", "toucher"])
    p.add_argument("--dir", required=True)
    p.add_argument("--log", required=True)
    p.add_argument("--interval", type=float, default=0.2)
    p.add_argument("--mode", choices=["overwrite", "append"], default="overwrite",
                   help="writer (and decoding): overwrite in place, or append each version at the end")
    p.add_argument("--blocks", type=int, default=None,
                   help="512-byte blocks per version (default: overwrite 32 = 16 KiB file, append 1)")
    p.add_argument("--max-read", type=int, default=64 << 20, help="append mode: read at most this many bytes")
    p.add_argument("--fsync", action="store_true")
    p.add_argument("--hold-open", action="store_true", help="writer keeps one fd open for the whole run")
    p.add_argument("--create", action="store_true", help="writer also creates f<v> each tick")
    p.add_argument("--count", type=int, default=0)
    p.add_argument("--start-version", type=int, default=0)
    p.add_argument("--paths", default="fd,reopen,mmap,stat,readdir,lookup")
    a = p.parse_args()
    if a.blocks is None:
        a.blocks = 1 if a.mode == "append" else 32

    def on_term(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    if a.role == "final":
        final_state(a)
        return
    log = Log(a.log)
    log.emit(op="start", role=a.role, t0=now(), args=vars(a))
    if a.role == "init":
        init_file(a)
    elif a.role == "writer":
        run_writer(a, log)
    elif a.role == "toucher":
        run_toucher(a, log)
    else:
        run_readers(a, log)
    log.emit(op="stop", role=a.role, t0=now())
    sys.stdout.flush()
    os._exit(0)  # do not wait for reader threads stuck in syscalls


if __name__ == "__main__":
    main()
