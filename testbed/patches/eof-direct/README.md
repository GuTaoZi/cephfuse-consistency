# eof-direct: an attempt at problem 6 that did not work (v19.2.7)

**Verdict: not recommended. Keep `fuse_cache_requires_fc` off.**
- **Without fc-revoke** (`v19.2.7-fix4`), the option barely helps: zero tails drop from 3.8% to
  2.7% of reads.
- **With fc-revoke** (`v19.2.7-all`), it adds nothing. Zero tails are 0.18% with the option and
  0.10% without it, and the option introduces new violations: P1, and stale reads (P3) at
  0.05-0.29% of reads.
- **What actually removes most of problem 6 is the fc-revoke patch**, from the earlier work. It
  takes zero tails from 3.8% to 0.1%: measured on the fc-revoke-only image (0.11%) and on
  `v19.2.7-all` (0.10%).
- **What remains** is about 0.1% of reads with a writer that reopens the file, and none observed
  with a writer that keeps it open. The race itself is in Linux `fs/fuse`.
- The diff is kept here as a record of what was tried and why it fails.

## Problem
Analysis: [docs/analysis/pattern-a-fuse-zero-reads.md](../../../docs/analysis/pattern-a-fuse-zero-reads.md).
- **The setup.** One client appends to a file. Another client's ceph-fuse mount reads it from
  two threads (an open fd and a reopen loop). 1.9-3.4% of the reads return zeros at the end of
  the data: `phantom-zero-tail` in fscheck.
- **The race is in Linux FUSE, not in ceph-fuse:**
  1. A read that ends at the old end of file inside a page leaves that page cached, padded
     with zeros past the old size.
  2. When a GETATTR reply raises the size, `fuse_change_attributes()` publishes the new
     `i_size` first, and only then invalidates the page cache.
  3. A read on another thread in that window copies the padding as file data.
- **Known controls:** one reader thread per mount, `fuse_disable_pagecache` (direct I/O for
  every file), and the kernel client. Each gives 0 such reads.

## Why not drop the page from ceph-fuse before raising the size
That is the first idea:
1. Before a reply that raises the size, ceph-fuse calls `fuse_lowlevel_notify_inval_inode` on
   the old end-of-file page.
2. Then the zero-padded page cannot be read under the new size.

It does not work, because the kernel's handler for that notification also bumps the inode's
`attr_version`. The GETATTR reply that follows then carries an older version. The kernel
discards it as stale and keeps the old size. Readers would see the file shorter than it is, so
the zeros would be traded for stale reads (P3).

## Fix: option `fuse_cache_requires_fc` (default false)
- `eof-direct.diff`, 34 added lines:
  - `src/client/fuse_ll.cc`;
  - `src/client/Client.{h,cc}`: `Client::ll_caps_issued()`;
  - `src/common/options/mds-client.yaml.in`.
- **The rule.** When ceph-fuse answers an open or a create, it checks whether this client
  holds the Fc cap for the file, that is, whether it may cache the file's data. Without Fc, the
  open gets `FOPEN_DIRECT_IO`: reads and writes on it bypass the page cache.
- **What this means.** The page cache is used only while CephFS allows caching. That is the
  rule the kernel client follows: without Fc it reads synchronously.
- **When the patch matters.** While another client writes the file, the MDS holds the lock in
  a state that grants no Fc, so the file's readers open it uncached. Files that nobody else
  writes keep the page cache.
- **Per open.** FUSE fixes the choice at open time. The option text in v19.2.7 already says
  ceph-fuse "can't disable page cache dynamically".

## Limits
- **Descriptors opened with Fc keep the page cache.** An fd opened while the client held Fc
  keeps it after a later revoke. If another client then extends the file, that fd can still
  hit the race. The fc-revoke patch drops the pages on the revoke, which narrows the window but
  does not close it.
- **Shared mmap.** A direct I/O file can be mapped shared only with
  `FUSE_DIRECT_IO_ALLOW_MMAP`. That needs Linux ≥ 6.6 and libfuse ≥ 3.16, but the v19.2.7
  image's ceph-fuse links libfuse 2.9, which cannot request it. So with the option on,
  `mmap(MAP_SHARED)` of a file opened without Fc fails. This is why the option is off by default.
- **The real fix is in fs/fuse.** It would invalidate the old end-of-file page before
  publishing a larger `i_size`, or never leave a zero-padded page uptodate. That is a kernel
  change and is not attempted here.

## Results
**Writer that reopens the file for every write** (image `v19.2.7-fix4`; the workload of the
analysis):
- Scenario 02, option off: 152 zero-tail reads in 4014 (3.79%).
- Scenario 16, option on, 2 runs: 221 in 8159 (2.71%).
- The zeros appear on the reopen path too (20–38 per reader and run).
- `fscheck compare --fixes phantom-zero-tail` says **not fixed** (reduced).

Why it does not help here **[inferred]**:
- A read with direct I/O cannot return zero padding, so most opens were cached: the readers held
  Fc when they opened.
- The writer opens and closes the file for each version (every 20 ms). Each time it lets go,
  nobody wants Fw, the MDS moves the file lock back to SYNC and grants Fc to the readers; the next
  write moves it to MIX again.
- Most reader opens therefore happen while Fc is held.
- This was not traced in the client log (debug_client 1 in these runs).

**On `v19.2.7-all` (with fc-revoke, stale-lease and read-retry):**

| Run | Writer | Option | Zero tails | Other violations |
|---|---|---|---|---|
| 02 | reopens | off | 4 / 4076 (0.10%) | none |
| 16 (4 runs) | reopens | on | 26 / 14327 (0.18%) | P3 7 reads; L in 4 of 4 runs |
| 18 | keeps open | off | 0 / 4082 | P3 2 reads; L in 1 of 1 run |
| 19 (2 runs) | keeps open | on | 0 / 8255 | P1 2 reads, P3 24 reads (0.29%); L in 2 of 2 runs |

`fscheck compare` flags the option's P1 and P3 violations as regressions.

**Why the option causes P1:** with direct I/O, every read goes to ceph-fuse and returns as much
as ceph-fuse's own record of the size allows. Two reader threads of one client can then see that
size out of order, and a read returns one version fewer than an earlier read did. Without the
option, the kernel's single `i_size` keeps the reads in order.

**Attribution: on the fc-revoke-only image** (`v19.2.7-patched`), scenario 02 gives 4 zero
tails in 3676 reads (0.11%). That is the same as `v19.2.7-all`, so fc-revoke accounts for the
drop.
- **What fc-revoke does here.** Each time the writer reopens, it takes Fc from the readers.
  fc-revoke then drops their kernel pages, the zero-padded last page included, before the size
  is raised.
- **What it does not cover.** The other images' read-retry bug still appears on this one
  (misplaced reads).

Scenarios:
- 16 is an expected failure on fix4. On `v19.2.7-all` the 0.1-0.2% residual is a known issue.
- 19 records the P1 regression as a known issue.
- The complete fixes remain `fuse_disable_pagecache` (direct I/O for every file) and a change
  in Linux `fs/fuse`.
