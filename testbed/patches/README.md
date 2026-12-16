# Patches to ceph-fuse (v19.2.7), each tested on the 3-OSD testbed

| Patch | Fixes | Result | Image on v2k |
| --- | --- | --- | --- |
| [`fc-revoke/`](fc-revoke/) | Result 1: an Fc revoke skips the kernel page-cache invalidation when the ObjectCacher is empty | Stale reads 96.6% to 3.4%, longest window 60 s to 0.4 s (fault-free) | `cephfuse-testbed/ceph:v19.2.7-patched` |
| [`stale-lease/`](stale-lease/) (on top of fc-revoke) | Under partitions longer than `session_timeout`, the kernel keeps serving pages that no cap covers | fd stale windows 21-24 s to at most 0.4 s in cells b and d; reads block until reconnect, as with the kernel client | `cephfuse-testbed/ceph:v19.2.7-patched2` |
| [`read-retry/`](read-retry/) | A blocking read retried after a short read drops the bytes it already read (wrong data at the read's offset) | Misplaced reads 0.9-2.2% to 0 | `cephfuse-testbed/ceph:v19.2.7-readfix` |
| [`fence/`](fence/) (OSD + ceph-fuse) | Result 3: an evicted client's in-flight writes land after its blocklist entry expires | Scenarios 09, 13, 14 pass in 3 runs each (L, F, P4 hold; unpatched: 7 of 7 runs fail); osd.0 refused the 74 stale writes. The kernel client is not covered (scenario 17) | `cephfuse-testbed/ceph:v19.2.7-fence` |
| [`close-writeback/`](close-writeback/) (option, off by default) | Result 2: eviction drops data that `close()` acknowledged, with no error to the caller | With the option: nothing acknowledged is lost (3 runs); `close()` blocks through the cut and returns ESHUTDOWN. Off: 65 versions lost silently | `cephfuse-testbed/ceph:v19.2.7-fix4` |
| [`eof-direct/`](eof-direct/) (option, off by default; **not recommended**) | Problem 6: a read at the end of a growing file returns zeros (Linux FUSE race) | No gain over fc-revoke, which by itself takes zero tails from 3.8% to 0.1%; the option adds P1/P3 violations | `cephfuse-testbed/ceph:v19.2.7-fix4` |
| [`recorder/`](recorder/) (option, off by default) | Not a fix: ceph-fuse records what it served (`client_history_file`), so fscheck can check programs other than ours | Agrees with the test programs' logs on results 2 and 3, unpatched and fixed; about 4 µs per call; blind to page-cache hits | `cephfuse-testbed/ceph:v19.2.7-rec`, `v19.2.7-all-rec` |
| [`consistency-monitor/`](consistency-monitor/) (option `client_debug_consistency_monitor`, off by default; by Sooyoung Lim) | Not a fix: logs, inside ceph-fuse, the moment data the kernel may serve loses Fc coverage (checks I0, I1, I1-async, I2) | Preliminary run on Result 1: I1 logged 28 ms before the first stale read (report, Appendix A); the Dockerfile packages a ceph-fuse built with the diff | — |

`cephfuse-testbed/ceph:v19.2.7-all` carries all six. The two options stay off unless they are set.

**Build trees.**
- The first three build from the Docker volume `q5-cephbuild` on v2k (a v19.2.7 tree configured
  for ceph-fuse).
- The last three build from `fx-cephbuild`, a copy of it, in the container `fx-builder`.

**Packaging.** Each image ships its own `libceph-common.so.2` under `/usr/lib64/ceph-patched`,
because the release library is not ABI-compatible with a locally built ceph-fuse or ceph-osd.

**Per-folder READMEs.** Each gives the mechanism, the diff's rationale, the build recipe and the
results.

None of these has been submitted upstream.
