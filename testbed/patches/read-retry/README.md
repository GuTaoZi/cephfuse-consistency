# rr: ceph-fuse blocking read drops the bytes it already read when it retries after a short read

Investigation of the draft `docs/upstream-read-retry-draft.md`, 2026-11-11, on v2k, project `cephfuse-rr`
(net 172.30.7). Per-trial numbers are in `RESULTS.md`, and every trial dir is under `runs/rr/`.

## Final numbers (all batches, 2026-11-11; see RESULTS.md)

60 s trials, append mode, 1 block per version, writer every 20 ms, readers client2 and client3 on fd and
reopen, page cache disabled (`--disable-pagecache`):

| Build | Trials | Misplaced reads | Share of reads |
| --- | --- | --- | --- |
| v19.2.7 | 3 + 3 controls + 1 fresh-cluster control | 4-70 per trial | 0.6-1.2% |
| v20.2.5 (libfuse 3) | 2 | 90, 93 | 2.2% |
| v21.2.0 | 2 | 83, 87 | 2.1% |
| kernel client, v19.2.7 cluster | 2 | 0 | 0 |
| v19.2.7 + readfix.diff | 6 (incl. a fresh-cluster run) | 0 | 0 |

With the page cache on, the fix also removes the misplaced blocks (7 -> 0). The zero-filled reads from the
separate size-ahead effect remain (82 and 87). The standalone `repro.py` is unreliable: 16 bad reads of 560
in one v19 run, 0 in a later one. Use the harness trials as evidence.

## Verdict
This is a real ceph-fuse bug, not a harness artefact. It is present in v19.2.7, v20.2.5 and v21.2.0, and the same
code is in upstream main. It is absent with the kernel client. A 14-line fix in `Client::_read()` removes it.

## Mechanism (v19.2.7 line numbers)
In `Client::_read()`, for a blocking caller (every ceph-fuse read) whose client lacks Fc:
1. CASE 3: `_read_sync(f, offset, size, bl, &checkeof)` appends S bytes to `bl`, then stops short at the
   old EOF (`checkeof`).
2. `offset += S; size -= S;` then `_getattr(CEPH_STAT_CAP_SIZE)`. The file has grown, so `goto retry`.
3. The retry now holds Fc, granted by the MDS in the meantime, so CASE 1 calls `_read_async(f, offset, size, bl, ...)`
   with the same `bl`.
4. `ObjectCacher::_readx()` starts assembling with `rd->bl->clear()` (ObjectCacher.cc:1681; :1706 in main).
   This drops the S bytes, and `rc` becomes the retry's length R.

`fuse_ll_read()` replies with the contents of `bl`. The application therefore gets the R bytes from file offset
`offset+S` placed at the request's offset, with a short count. Its next pread, at `offset+R`, is correct again. With
512-byte appends, R is one block: the newest block.

Evidence:
- **debug_client=20** (`v19-debug20-*`): `rr_logscan.py` finds 6 calls on client2 (and 7 on client3) where the
  `_read_async` retry starts past the request offset, for example `ll_read 0~129120 = 512` with the retry at
  +57344. That is exactly the number of phantom reads the harness logged on each client in that trial. Another
  134 and 147 retries started at the request offset (S = 0, nothing to drop) and were harmless.
- **Standalone reproducer** (`repro.py`, below): every bad read holds the newest block at a FUSE request start,
  for example `pread(off=0)` gave 128576 B of a 158208 B file, and the bytes at 128064 hold block 308 of
  0..308.
- **Harness maps**: every phantom read (all `garbage`, never `zero`) has exactly one bad region of at most
  2 blocks, at a FUSE request boundary, and every other block is correct. The bad region is at
  128 KiB*m minus the reader buffer's page offset, for example blocks 255/511/767/1023 for the fd reader.
  The block at that boundary keeps its own header, followed by another block's bytes. The draft's
  `[v108][v2..v108]` is the m = 0 case.

## Second defect in the same retry (code reading plus log)
If the retry is again a sync read (no Fc), `bl` is correct but `rc` counts only the second pass. The log has
`ll_read 128560~131072 = 512` while `bl` held 59344 B. ceph-fuse replies with `bl`, so it is unaffected.
libcephfs `preadv()`, however, copies only `rc` bytes, and `read(fd, ..., -1)` advances `f->pos` by `rc`, so
a sequential stream would re-read bytes. This libcephfs effect has not been tested.

## Non-blocking path (tracker #83029/#83030)
`C_Read_Sync_NonBlocking::finish()` (libcephfs non-blocking reads only) retries through the Filer into its own
`tbl` and accumulates `read`, so it does not have this bug. In v21.2.0 and main it never retries at all,
because it compares `pos` with an `effective_size` captured before the getattr (#83030). A fix for #83030
that re-acquires caps (#83029) and then routes the retry through `_read_async()` with the caller's `bl` would
bring this bug into that path. Our fix does not touch the non-blocking path: `rc_retry` stays 0 there, and the
new branch asserts `!onfinish`.

## Fix (`readfix.diff`, against v19.2.7; applies to `Client::_read` only)
- `rc_retry` accumulates the bytes that earlier passes put into `bl`. It is added just before `goto retry`.
- On a retry through the ObjectCacher (`rc_retry > 0`), the rest is read into a temporary bufferlist and
  `claim_append`ed to `bl`.
- At `success:`, `rc += rc_retry`, so the count (and `f->pos` for `movepos`) covers all passes. This also
  fixes the second defect.
- Errors keep upstream behaviour: a failed retry returns the error, not the partial count.

## Reproducer
Harness, the minimum that reliably triggers it (about 1.7 % of reads in the good trials, but the rate varies
a lot between trials; see RESULTS.md):
```
cd testbed && export TB_PROJECT=cephfuse-rr TB_NET=172.30.7 CEPH_TAG=v19.2.7 && bash tb up
python3 harness/run_trial.py --name rr/v19-min-dpc --fault none --duration 60 --writer-mode append --blocks 1 \
  --writer-interval 0.02 --readers client2,client3 --paths fd,reopen --no-create --disable-pagecache
python3 runs/rr/rr_sum.py runs/rr/v19-min-dpc-*/        # misplaced-block reads per trial and per minute
```
Standalone (`repro.py`, 34 lines): run the writer on client1 and the reader on client2, where client2 is mounted
with `--fuse_disable_pagecache=true`; see `/tmp/rr-repro-run.sh`, which is copied here as `repro-run.sh`:
```
bash tb exec client2 python3 /runs/rr/repro.py read  /mnt/cephfs/rr.dat 40 &
bash tb exec client1 python3 /runs/rr/repro.py write /mnt/cephfs/rr.dat 40
```
This gave 16 bad reads out of 560 in 40 s on v19.2.7 (`repro-v19.log`).

## Image `cephfuse-testbed/ceph:v19.2.7-readfix`
Built from the `q5-cephbuild` tree as follows (`git checkout src/client/Client.cc`, then `git apply readfix.diff`):
1. `cmake --build build --target ceph-fuse -j16` (74 s: Client.cc, libclient.a, ceph-fuse).
2. `patchelf --force-rpath --set-rpath /usr/lib64/ceph-patched` on a copy of the binary.
3. `strip --strip-debug` on a copy of `build/lib/libceph-common.so.2`.
4. `docker build` of `image/` (same recipe as `patches/fc-revoke/`).

Afterwards the Fc-revoke patch (`fc-revoke.diff`) was re-applied, and build/ was rebuilt with it.

## Files
`readfix.diff`, `fc-revoke.diff` (the builder's previous patch, identical to `patches/fc-revoke/client-fc-revoke.diff`),
`repro.py`, `repro-run.sh`, `rr_sum.py` (trial summary; `--md` for a table), `rr_logscan.py` (debug-log retry
scanner), `image/` (Dockerfile and build context), `RESULTS.md`, trial dirs `v19-*`, `ctl*-*`, `fix*-*`, `v20-*`, `v21-*`.
