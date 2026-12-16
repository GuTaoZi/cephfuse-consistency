# recorder: the Ceph client records what it served, for fscheck (v19.2.7)

The other patches fix bugs; this one moves the checker's input into Ceph.
- **Before:** fscheck needed our own test programs to log every call and stamp every block with
  a version number.
- **With this patch:** the Ceph client writes a timed record of what its callers saw, so
  fscheck can check any program on ceph-fuse, or any libcephfs `ll_*` caller (for example
  NFS-Ganesha), without changing it.
- **What it does not change:** the checking itself stays outside Ceph. fscheck reads the
  files afterwards, or re-reads them while a run is live.

## What it records
`recorder.diff`, 248 added lines:
- **New class.** `src/client/HistoryRecorder.{h,cc}`.
- **Hooks in `Client.cc`:**
  - one per low-level entry point ceph-fuse calls: `ll_open`, `ll_create`, `ll_read`,
    `ll_write`, `ll_flush`, `ll_fsync`, `ll_release`;
  - one where the client notices it was blocklisted;
  - one where it refuses a metadata request because of that. This is the `ESHUTDOWN` a program
    gets from `open()` or a lookup.
- **Two options, both off unless set.**
  - `client_history_file`: the file to append to.
  - `client_history_block_size`: the digest block size (default 4096; the harness uses 512, the
    workload's block). The harness turns it on with `--record-history`, one
    `<client>-history.jsonl` per mount.

One JSON line per call, written when the call returns (real lines from a run):

```json
{"type":"trace","format":"fscheck-ceph-trace/1","name":"client.client2","pid":79,"block":512,"t":1796072976622187165}
{"op":"open","fh":"0x75cf900026b0","ino":"0x10000000074","flags":32768,"t0":1796072977857558079,"t1":1796072977857732274,"r":0}
{"op":"write","fh":"0x78bf30024de0","ino":"0x10000000050","off":0,"len":16384,"t0":1796070658675790583,"t1":1796070658678260161,"r":16384,"blocks":[[0,"a62247d01a7985bb"],[1,"2ed01dea928bdf81"],…]}
```

**Field meanings.**
- **Times:** wall-clock nanoseconds when the call reached the client and when it returned.
- **`r`:** the result. A read also records `size`, the file size as the client knew it.
- **`blocks`:** a 64-bit digest of each block the call covered whole (two CRC32C with different
  seeds). The other labels:
  - `"z"` for zeros;
  - `"eof"` past the end of the file;
  - `"gap"` not returned by a short read inside the file (the caller asks again);
  - `"short:<n>"` cut by the end of the data;
  - `null` covered only in part.
- **Events:** `{"op":"blocklisted"}` and `{"op":"refused"}`.

## How fscheck reads it
`checker/fscheck/trace.py`; `fscheck check RUN_DIR --source recorder`.
- **Objects and versions.** Each block of each file is an object, and each distinct content
  written to it is a version.
- **Acknowledgements.** `close()` and `fsync()` acknowledge a write at the next flush and fsync
  on the same handle; if one fails, the write's outcome is unknown.
- **Bad reads.** Zeros that no write produced, and content written to another block.
- **Errors.** Failed calls and refusals are the errors a program got.
- **Final contents and evictions.** The verifying mount gives the final contents; the
  harness's events give the eviction times.

## Results (cluster `cephfuse-fx` on v2k, 2026-11-30)
**Images:**
- `v19.2.7-rec`: v19.2.7 with only the recorder;
- `v19.2.7-all-rec`: the six fixes plus the recorder.

**Method.** Each run kept both records: our test programs' logs and ceph-fuse's own. fscheck
judged the run from each.

| Run | Unpatched + recorder | All fixes + recorder |
|---|---|---|
| Result 3: eviction past blocklist expiry | both fail with the same violations (L, F, P4, lost acknowledged writes) | both pass |
| Result 2: sole writer evicted (fixed side with `client_flush_on_close`) | both fail: 64 lost acknowledged writes; both see that the program got an error | both pass |
| Appending file read with the page cache off | logs: 66 misplaced reads; record: **misses them**, no false alarm | both pass; no false alarm in 5.6 million block reads |

**Counts.** The record counts per block: 64 lost writes of 32 blocks are 2,048 violations.

**Evidence.** The result 2 and 3 runs, judged from the record, are in
`checker/evidence/2026-11-29/*-recorder.jsonl.gz`, with "route 2" cases in its manifest.

**Why the misplaced reads are missed.** With the page cache off, the kernel splits a read at
the program's buffer pages, so the requests reaching ceph-fuse start at arbitrary byte offsets
(here 389,536 = 760 blocks + 416 bytes). The bad 512 bytes span two blocks that the request
covers only in part, and the recorder digests only whole blocks. With the page cache on,
requests are page-aligned.

**Two recorder bugs, found and fixed during these runs.**
- It digested `r` bytes of a read instead of the whole buffer, which ceph-fuse sends to the
  kernel. The read bug returns a buffer longer than `r`.
- It labelled the rest of a short read inside the file as `eof`, which produced thousands of
  false stale reads.

## Cost
**Setup.** One mount with the page cache off, so every call reaches ceph-fuse (the worst case).
2,000 calls of 4 KiB, medians of 3 interleaved rounds (`testbed/harness/bench_io.py`).

| Calls | Off | On | Change | Median latency |
|---|---|---|---|---|
| sequential `write()` | 22,359 /s | 20,747 /s | −7% | 37.6 → 41.1 µs |
| `open` + `write` + `close` | 3,944 /s | 3,875 /s | −2% | ≈ 250 µs |
| random `read()` | 25,159 /s | 22,604 /s | −10% | 39.3 → 43.6 µs |

**What that means.**
- **Per call:** about 4 µs for each call that reaches ceph-fuse. With the page cache on, reads
  served from the cache cost nothing.
- **Volume:** about 360 bytes per call, about 1.3 GB per hour at 1,000 calls per second.
- **Normal operation** would need buffered writes (this version flushes every line so a killed
  client keeps its record) and sampling, with the checking done elsewhere.

## What it cannot see
- **Cache hits.** Reads that the kernel page cache serves never reach ceph-fuse. With the page
  cache on, the record has every write, close and fsync but only the cache misses, so stale
  reads served from the cache (result 1, the partition case, the zeros) are invisible. Through
  libcephfs, every read is recorded.
- **Partial blocks.** Only whole blocks are digested, so damage inside a block that a request
  covers in part is not seen (above).
- **Torn reads.** Each block is checked on its own, so a read that mixes versions across blocks
  is not reported as torn.
- **Program intent.** Digests identify contents, not writes. Two writes of identical data to
  one block make that block undecided.
