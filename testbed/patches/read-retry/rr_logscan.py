#!/usr/bin/env python3
"""Scan a debug_client=20 ceph-fuse log for blocking reads that took the checkeof retry:
per ll_read (matched by thread id), the sequence of _read_sync / _getattr / _read_async calls.
Prints counts of sequences and examples of reads that went _read_sync -> _getattr -> _read_async.
  python3 rr_logscan.py runs/rr/<trial>/client2-ceph-fuse.log"""
import collections, re, sys
start = re.compile(r" (\S+) +\d+ client\.\d+ ll_read (0x[0-9a-f]+) (0x[0-9a-f]+) +(\d+)~(\d+)$")
end = re.compile(r" (\S+) +\d+ client\.\d+ ll_read (0x[0-9a-f]+) (\d+)~(\d+) = (-?\d+)$")
step = re.compile(r" (\S+) +\d+ client\.\d+ (_read_sync|_read_async|_getattr) ")
offre = re.compile(r" (\d+)~(\d+)$")
cur, seqs, ex = {}, collections.Counter(), []
for line in open(sys.argv[1], errors="replace"):
    line = line.rstrip("\n")
    m = start.search(line)
    if m:
        cur[m.group(1)] = [line[:23], m.group(4), m.group(5), []]
        continue
    m = step.search(line)
    if m and m.group(1) in cur:
        s = cur[m.group(1)][3]
        name = m.group(2)
        if name == "_read_async" and "_getattr" in s:   # the retry: record how far it starts
            o = offre.search(line)
            moved = o and int(o.group(1)) > int(cur[m.group(1)][1])
            name += " (from +%d)" % (int(o.group(1)) - int(cur[m.group(1)][1])) if o else ""
            cur[m.group(1)].append(bool(moved))
        if not s or s[-1].split()[0] != name.split()[0]:
            s.append(name)
        continue
    m = end.search(line)
    if m and m.group(1) in cur:
        t, off, ln, s, *moved = cur.pop(m.group(1))
        key = " > ".join(x.split()[0] for x in s)
        if moved:
            key += "  [retry starts %s]" % ("past the request offset: bytes dropped" if moved[0] else "at the request offset")
        seqs[key] += 1
        if moved and moved[0] and len(ex) < 8:
            ex.append("%s ll_read %s~%s = %s  [%s]" % (t, off, ln, m.group(5), " > ".join(s)))
for k, n in seqs.most_common():
    print("%6d  %s" % (n, k))
print("\n".join(ex))
