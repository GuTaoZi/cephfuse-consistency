# Consistency properties of a shared file system, as checked by fscheck

This document defines what `checker/fscheck` checks. Each property is a predicate over a
*history*: what the clients observed, with no access to server state. The checker decides each
predicate exactly, and reports a witness for every violation. The input format is in
[format.md](format.md).

## 1. Model

**Objects as registers.**
- Each object (a file, named by its `key`) is a read/write register.
- Every write stores a new *version* with a number unique within the object, and every
  512-byte block carries that number, so each read reveals which write it observed.
- In append mode, each write adds one version, and a read's value is *k*, the number of complete
  versions in the prefix it returned. That is again a register with unique values.

**Operations.** A history *H* is a set of operations. Each operation *o* has a client, an object,
an invocation time *inv(o)* and a response time *res(o)*; *res(o) = ∞* if the call never
returned.

- **Write.** A write *w* of version *v(w)* is one cycle: open, `write()`, optional `fsync()`,
  `close()`.
  - *inv(w)* is the start of the cycle.
  - Its acknowledgements are *ack_w(w) = res(w)* when `write()` returned, *ack_c(w)* when
    `close()` returned, and *ack_f(w)* when `fsync()` returned. A missing acknowledgement is ∞.
- **Read.** A read *r* returns *val(r)*: a version, or no single version (see V below). Its path
  is one of:
  - `fd`: a descriptor kept open;
  - `reopen`: open, read, close;
  - `mmap`;
  - `final`: a fresh mount reading after the run.
- **Initial value.** The value before an object's first write is the initial version, 0.

**Time.** *a →ε b* ("a finished before b started") means *res(a) + ε < inv(b)*.
- With one host and one clock, as in the testbed, ε = 0.
- When clients run on hosts whose clocks differ by at most ε, every comparison between
  operations uses →ε.
- Increasing ε only removes violations (tested in `tests/test_industrial.py`). So a violation
  reported for some ε holds for every clock offset up to ε.

**Version order.** For a version *v*, let *a(v)* and *b(v)* be the invocation and response of its
write; for the initial version, both are −∞.
- Version *u* is **older than** *v* when *b(u) + ε < a(v)*: *u*'s write returned before *v*'s
  began.
- Two versions whose writes overlapped are not ordered. So the properties below need no
  assumption about how many clients write.
- A version whose write never returned is older than nothing.

**Superseded.** Version *v* is *superseded at t*, for acknowledgement kind *x*, if some write *w'*
with *inv(w') > b(v) + ε* has *ack_x(w') = t*. Let *sup_x(v)* be the earliest such *t*, or ∞.

**Unknown outcomes.** A write cycle that reports an error after `write()` returned, because
`close()` or `fsync()` failed, may or may not have taken effect. It is treated as pending
(*res = ∞*), as history checkers usually treat operations with an indeterminate result. So an
error that the file system reports for a write is never counted as that write being lost.

**What the logs miss.** The harness logs a write cycle only when it ends. A writer killed
mid-cycle leaves its next version in flight. The adapter adds it as a pending write (*res = ∞*)
whose invocation is the end of the previous cycle. An earlier invocation only makes the checks
more permissive.

## 2. Properties

| Name | Definition | Everyday meaning |
|---|---|---|
| **P1** session guarantees | For each read *r*, let *F(r)* be the versions of the same client's reads that finished before *r* began, and of its writes that returned before *r* began. *val(r)* is older than no version in *F(r)*. This covers monotonic reads and read-your-writes (Terry et al. 1994). | a client never goes back in time |
| **P2** close-to-open | For a `reopen` read *r*: *sup_c(val(r)) + ε ≥ inv(r)*. | opening after the writer closed shows that version or newer |
| **P3** freshness | For every read *r*: *sup_w(val(r)) + ε ≥ inv(r)*. This is the lower bound of a regular register (Lamport 1986). | a read sees every write that finished before it began |
| **L** linearizability | Some total order of all operations respects →ε, and in it every read returns the latest preceding write (Herlihy and Wing 1990). A pending write may be placed anywhere after its invocation, or omitted. | the object behaves as one copy |
| **F** fencing | For each evicted client *c* with eviction time *t_c*, L must still hold after three changes: every write of *c* responds by *t_c* (*res' = min(res, t_c)*); a pending write of *c* that nobody observed is omitted; and no write of *c* invoked after *t_c* is observed. | an evicted client's writes take effect before eviction, or never |
| **P4** durability | (a) The final value is older than no version whose `fsync()` returned. (b) For every acknowledged write (`write()` and `close()` returned) older than nothing yet newer than the final value, the writer later gets an error. This is the lenient reading: any later failed cycle counts. | fsynced data survives; lost writes are reported |
| **V** value integrity | Every read returns the blocks of one version (or a prefix of versions in append mode). Otherwise it is *phantom* or *torn*. Phantom means zeros, or blocks from another position. Torn means blocks of two versions; a torn read is a violation only if no write overlapped it. Phantom reads are classified by shape: *misplaced*, *zero-tail*, *zero-inside*. A read of a version that no write produced is reported as *unknown-version*. | no read returns bytes that no write produced |

`mmap` reads are checked, but reported separately: CephFS documents that multi-host mmap is not
coherent.

**How they relate.**
- **L is the strongest.** It implies P1, P2 and P3: each of their conditions is a real-time
  constraint that any linearization must respect.
- **Why P1–P3 are kept.** They say *how* a history fails: a stale reopen (P2), a stale read of
  any kind (P3), or a client going backwards (P1).
- **What only L catches.** For example, two reads that overlap a write and return the new value
  and then the old one.
- **Lost acknowledged writes.** A lost acknowledged write is an L violation of the final read,
  whatever P4 (b) says about errors.
- **Writes that never returned.** Such a write may legitimately land late, so P4 (a) and L allow
  it; only F forbids it after eviction.

## 3. Decision procedures and their validation

**Many objects.** A history of many objects is split by `key`, and each object is checked on its
own. For L and F this is exact, because linearizability is a local property (Herlihy and Wing
1990, Theorem 1): a history is linearizable if and only if each object's subhistory is.

**Per property:**
- **P1, P2, P3, P4, V:** one pass over the reads. Superseding times come from a suffix minimum
  over writes sorted by invocation, so the pass is O(n log n).
- **L:** the zone test of Gibbons and Korach ("Testing shared memories", SIAM J. Comput. 26(4),
  1997) for registers with unique values, in O(n log n). For each version *v*, its cluster is its
  write and every read of *v*:
  - *lo(v)* is the earliest response in the cluster;
  - *hi(v)* is the latest invocation in the cluster;
  - the zone is *forward* (lo, hi) if lo < hi, and *backward* (hi, lo) otherwise.

  The history is linearizable if and only if all three of these hold:
  - no read responds before its write is invoked;
  - no two forward zones intersect;
  - no backward zone lies inside a forward zone.
- **F:** the same zone test on the transformed history of §2.

**Verdict.** Each history gets one of:
- *pass*: no property violated;
- *fail*;
- *undecided*: the input breaks a model assumption, for example a version written twice. The
  zone test needs unique values, and the version order is then ambiguous.

`fscheck validate` reports such inputs, and malformed records, with their line numbers.

**How the checker itself is validated** (`checker/tests`):

| Test | What it shows |
|---|---|
| zone test vs exhaustive search, 60,000+ random histories with pending writes | L is decided correctly |
| linearizable histories from a simulator (up to 1M operations, 500 objects, 64 clients, concurrent writers, pending writes) | no false alarm on any property |
| planted anomalies (stale reads, lost writes, zero reads) | every one is reported, with exact P3 and V counts |
| metamorphic: raising ε, shifting time, dropping reads | violations never increase, and results are invariant to the time shift |
| locality: merging independent objects | counts add up |
| agreement with the earlier `props.py` on 211 recorded runs | same P1–P4, torn and phantom counts (two documented, intended differences) |
| `regression.json`: 85 recorded runs of the six known problems | every unpatched run is flagged; every patched run and control passes |

On one core, 1M operations take about 4 s to check.

## 4. The six problems, as properties

| Problem | Violated (unpatched) | Holds after the fix or in the control |
|---|---|---|
| 1. Stale reader, no fault | P2, P3, L; windows to the end of the run | fc-revoke: P1, P4, V hold, and windows ≤ 1 s (the residual is the asynchronous invalidation); page cache off, libfuse 3 and the kernel client: all hold |
| 2. Stale reader during a partition | P3; windows ≥ 15 s | stale-lease: windows ≤ 1 s |
| 3. Overwrite after the blocklist entry expires | L, F, P4 (a); when the stale write never returned, F only; the kernel client too | fence (OSD + ceph-fuse): L, F, P4 hold (scenarios 09, 13, 14); reconnect while the entry exists: hold. The kernel client still fails (17) |
| 4. Eviction drops acknowledged writes | L (each lost write); P4 (a) holds | `client_flush_on_close`: L holds, and `close()` reports the loss (15); with `fsync()`: nothing acknowledged is lost |
| 5. Read retry returns a misplaced block | V (phantom-misplaced) | readfix: V holds; kernel client: V holds |
| 6. Zeros at the end of a growing file | V (phantom-zero-tail) | one reader thread per mount, page cache off, kernel client: V holds. fc-revoke takes it from 3.8% to 0.1% of reads (02 on the all-fixes image and on the fc-revoke-only image); `fuse_cache_requires_fc` adds nothing and breaks P1 (16, 19) |

Beyond these, `checker/scenarios` holds acceptance scenarios for MDS failover, OSD loss, a
frozen client and a lossy network.
- **On `v19.2.7-all`, the failover, OSD-loss and lossy-network scenarios** (05, 06, 08) add
  nothing beyond the fault-free residual. That residual is the fc-revoke one: 3.2% stale reads,
  windows ≤ 0.4 s.
- **A frozen ceph-fuse (07) is a seventh finding.** The kernel keeps serving its cached pages
  after the MDS has timed the session out, until the daemon resumes: a 12.6 s window. libfuse 2.9
  offers no per-read revalidation, so no ceph-fuse change can drop the pages while the daemon is
  stopped.

**Accepting a fix.** `fscheck compare --base <unpatched runs> --fix <patched runs> --fixes <props>`
gives each property one of these verdicts:

| Verdict | Read-level properties (rates per read) | Run-level L, F, P4 (counts of runs) |
|---|---|---|
| fixed | violated before, none after; also prints the rule-of-three 95% bound (3/reads) | violated before, in no run after |
| reduced, same, increased | the rate went down, stayed, or went up | the share of runs went down, stayed, or went up |
| regressed | none before, some after | no run before, some after |

The scenario files record, per image, the bugs they are expected to show (`xfail`). On an image
that has the fix, an expected failure that passes is reported (XPASS), so a stale expectation
cannot hide.

## 5. A second source: the Ceph client's own record
A ceph-fuse built with `testbed/patches/recorder` writes, when `client_history_file` is set, a
line per open, read, write, flush, fsync and release it served. Each line has its times, its
result and a digest of each block it read or wrote whole. `fscheck/trace.py` turns these
records into a history of **block registers**:
- **Objects and versions.** One object per block of each file, and one version per distinct
  content written to it. Version 0 is "not there yet", what a read past the end returns.
- **Acknowledgements.** `close()` and `fsync()` acknowledge a write at the next flush and fsync
  on the same handle. If one of them fails, the write's outcome is unknown, as in §1.
- **Bad reads.** Zeros no write produced and content written to another block are phantom
  reads. They are shaped over the whole read call, so the same three shapes apply.
- **Errors.** A failed call, or a metadata request the client refused because it was
  blocklisted, is the error that P4 (b) looks for.
- **Selecting the source.** `fscheck check RUN --source recorder` reads the record;
  `--source workload` reads the test programs' logs.

What changes with this source:
- **Programs.** It needs no stamped data and no cooperation from the program: any program on
  ceph-fuse, or any libcephfs `ll_*` caller, can be checked.
- **Reads served from the kernel page cache never reach the client.** With the page cache on,
  the reads in the history are the cache misses only: every write, close and fsync is there,
  but stale reads served from the cache (problems 1, 2 and 6) are not. With
  `fuse_disable_pagecache`, or through libcephfs, every read is recorded.
- **Counts are per block,** so a lost write cycle of 32 blocks counts 32 times. Torn reads
  across blocks are not reported.
- **Digests identify contents, not writes.** Two writes of identical data to one block make
  that block undecided.

## 6. Limits

- **Objects are independent registers.** Properties that span objects are out of scope:
  causal order between files, directory operations, rename.
- **Client histories only.** The checker sees what clients observed, not why. Explaining a
  violation needs the daemon logs, or in-client checks such as
  `testbed/patches/consistency-monitor` (in progress).
- **P4 (b) is lenient.** It counts any later failed cycle as the error being reported. The
  analysis documents argue that a later `ESHUTDOWN` does not tell the application which writes
  were lost.
- **Clock bound.** Across hosts, the result is only as good as the clock bound ε that is
  supplied.
