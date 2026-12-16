# close-writeback: `close()` reports the fate of the data it acknowledged (v19.2.7, result 2)

## Problem
Analysis: [docs/analysis/result2-eviction-loss.md](../../../docs/analysis/result2-eviction-loss.md).
- **The setup.** ceph-fuse with the object cache on (`client_oc=true`, the default) buffers
  writes. `close()` returns before the data reaches any OSD:
  - FUSE FLUSH (`Client::_flush(Fh*)`) only returns an error stored earlier;
  - FUSE RELEASE starts the writeback and does not wait.
- **What goes wrong.** Cut off from the cluster, the client keeps acknowledging `write()` and
  `close()` for up to `session_timeout`. It is then evicted, and when the link heals it discards
  the buffered data (`ObjectCacher::purge_set`). No call that acknowledged that data ever gets
  an error.
- **Why it is not a bug in itself.** CephFS documents that eviction loses unflushed data
  (`doc/cephfs/eviction.rst`), and with `fsync()` nothing is lost (scenario 12).
- **What is missing.** An application that does not fsync, but checks `close()`, as NFS
  applications do, has no way to learn that its data is gone.

## Fix: option `client_flush_on_close` (default false)
- `closewb.diff`: `src/client/Client.cc` and `src/common/options/mds-client.yaml.in`, 23 added
  lines.
- **When the option is on.** `Client::_flush(Fh*)` handles the FUSE FLUSH sent on every
  `close()`. For a file opened for writing, it now calls `_fsync(in, false)`: it writes the
  buffered data and the metadata back, waits for both, and returns the result, as `fsync()` does.
- **What the application sees.** `close()` returns 0 only once the data is on the OSDs. If the
  data could not be written, `close()` returns the error. While the cluster is unreachable,
  `close()` blocks instead of acknowledging data that may be lost. This is NFS's close-to-open
  rule: flush on close, report errors on close.
- **Cost.** Every `close()` of a written file waits for one writeback round trip. Writes between
  open and close are still buffered.

## Checker rule this relies on
- **Unknown outcomes.** A cycle whose `close()` (or `fsync()`) fails after `write()` returned
  may or may not have taken effect. fscheck treats it as a pending write (spec §1, "Unknown
  outcomes").
- **What this means for this fix.** The error that the fix makes `close()` return is never
  counted as a lost write. A cycle whose `close()` returned 0 and whose data is later missing
  is still a violation of L.

## Results (cluster `cephfuse-fx` on v2k, image `cephfuse-testbed/ceph:v19.2.7-fix4`)
Both scenarios use the same workload: the only writer (client1) runs open/pwrite/close cycles
without fsync and is cut off at 15 s for 75 s; the MDS evicts it during the cut.

| | Scenario 11, option off | Scenario 15, `--client_flush_on_close=true` |
|---|---|---|
| During the cut | `write()` and `close()` keep succeeding for 13 s (v76-v140) | the first cycle's `close()` (v74) blocks for the whole cut |
| After the heal | later calls get ESHUTDOWN; v76-v140 never get an error | v74's `close()` returns ESHUTDOWN; later calls get ESHUTDOWN |
| Final value | v75: 65 acknowledged versions lost | v73, the last version whose `close()` returned 0 |
| fscheck | L violated (allowed in 11 as documented), 65 lost acknowledged writes | pass: L, P4, P4-ack hold |

`fscheck compare` gives these verdicts:
- `--base`: run 11, plus the four unpatched runs `s3-f4-evict-*` of the analysis;
- `--fix`: run 15;
- verdicts: L fixed (5 of 5 runs, then 0 of 1), lost acknowledged writes fixed (5 of 5, then 0 of 1).

## Limits
- **Three runs with the option on.** One is on `v19.2.7-fix4`, two on `v19.2.7-all`; all three
  pass, with nothing acknowledged lost. Losing data reproduced in every run without the option
  (6 of 6). The claim is "did not reproduce in 3 runs", not a measured rate.
- **`close()` can block for a long time.** It blocked for the whole cut (75 s). While the client
  cannot reach the cluster, it cannot learn that it was evicted. The bound is the length of the
  outage, as with an NFS hard mount.
- **Off by default.** The option changes `close()` latency for every writer, so it is opt-in,
  like `fuse_disable_pagecache`.
