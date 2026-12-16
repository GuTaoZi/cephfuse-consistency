#!/usr/bin/env python3
"""Time small I/O calls on a mount, to measure what a client-side option costs.

  bench_io.py --dir /mnt/cephfs/bench --mode write|cycle|read [--ops N] [--size BYTES]

write: N pwrite() calls of SIZE bytes at increasing offsets on one open file, then close().
cycle: N times open(), pwrite() of SIZE bytes, close() (a close after every write).
read:  N pread() calls of SIZE bytes at random aligned offsets in a file of N * SIZE bytes.
Prints one JSON line: calls per second and the 50th/99th percentile latency in microseconds.
"""
import argparse
import json
import os
import random
import time


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100.0 * len(xs)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--mode", choices=["write", "cycle", "read"], required=True)
    ap.add_argument("--ops", type=int, default=2000)
    ap.add_argument("--size", type=int, default=4096)
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    os.makedirs(a.dir, exist_ok=True)
    path = os.path.join(a.dir, "f-%s-%d" % (a.mode, os.getpid()))
    buf = os.urandom(a.size)
    lat = []
    if a.mode == "read":
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        for i in range(a.ops):
            os.pwrite(fd, buf, i * a.size)
        os.fsync(fd)
        os.close(fd)
        fd = os.open(path, os.O_RDONLY)
        rng = random.Random(1)
        t0 = time.perf_counter()
        for _ in range(a.ops):
            s = time.perf_counter()
            os.pread(fd, a.size, rng.randrange(a.ops) * a.size)
            lat.append(time.perf_counter() - s)
        total = time.perf_counter() - t0
        os.close(fd)
    elif a.mode == "write":
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        t0 = time.perf_counter()
        for i in range(a.ops):
            s = time.perf_counter()
            os.pwrite(fd, buf, i * a.size)
            lat.append(time.perf_counter() - s)
        os.close(fd)
        total = time.perf_counter() - t0
    else:
        t0 = time.perf_counter()
        for _ in range(a.ops):
            s = time.perf_counter()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
            os.pwrite(fd, buf, 0)
            os.close(fd)
            lat.append(time.perf_counter() - s)
        total = time.perf_counter() - t0
    os.unlink(path)
    print(json.dumps({"label": a.label, "mode": a.mode, "ops": a.ops, "size": a.size,
                      "per_s": round(a.ops / total, 1), "p50_us": round(pct(lat, 50) * 1e6, 1),
                      "p99_us": round(pct(lat, 99) * 1e6, 1)}))


if __name__ == "__main__":
    main()
