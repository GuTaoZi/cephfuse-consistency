#!/usr/bin/env python3
"""Standalone reproducer for the ceph-fuse read-retry bug (blocking Client::_read drops the bytes
it already read when it retries a short sync read at the old EOF through the ObjectCacher).
Run the writer on one ceph-fuse client and the reader on another, same file; mount the reader
with --fuse_disable_pagecache=true to keep the kernel page cache out of it:
  python3 repro.py write /mnt/cephfs/rr.dat [seconds]   # appends block i (512 B) every 20 ms
  python3 repro.py read  /mnt/cephfs/rr.dat [seconds]   # rereads the whole file, checks block i == i"""
import os, sys, time
B, mode, path = 512, sys.argv[1], sys.argv[2]
end = time.time() + (float(sys.argv[3]) if len(sys.argv) > 3 else 60)
blk = lambda i: (b"%08d\n" % i).ljust(B, b".")
if mode == "write":
    i = 0
    while time.time() < end:  # open/pwrite/close per block, buffered, like the harness writer
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
        os.pwrite(fd, blk(i), i * B); os.close(fd); i += 1; time.sleep(0.02)
    sys.exit(print("wrote", i, "blocks"))
while not os.path.exists(path): time.sleep(0.1)
fd, reads, bad = os.open(path, os.O_RDONLY), 0, 0
while time.time() < end:
    parts, off = [], 0
    while b := os.pread(fd, 1 << 20, off):            # whole file, until EOF
        parts.append((off, b)); off += len(b)
    data = b"".join(p[1] for p in parts)
    for i in range(len(data) // B):
        if data[i * B:(i + 1) * B] != blk(i):
            p = next(j for j in range(i * B, (i + 1) * B) if data[j] != blk(i)[j - i * B])
            o, b = max(q for q in parts if q[0] <= p)   # the pread that returned byte p
            bad += 1
            print("read %d: bytes from %d wrong (block %d); pread(off=%d) gave %d B of a %d B file;"
                  " bytes there: %r" % (reads, p, i, o, len(b), len(data), data[p:p + 9]), flush=True)
            break
    reads += 1; time.sleep(0.05)
print("reads", reads, "bad", bad)
