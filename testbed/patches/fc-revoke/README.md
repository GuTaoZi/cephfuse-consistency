# q5-patch: ceph-fuse Fc-revoke invalidation (v19.2.7)

`client-fc-revoke.diff` applies to ceph tag v19.2.7 (9ec952b9f9). It changes only `Client::handle_cap_grant`
(src/client/Client.cc).

## Bug
With its default options, ceph-fuse opens files with `keep_cache` (set in `fuse_ll_open` only when `fuse_disable_pagecache` is false and `fuse_use_invalidate_cb` is true). On an Fc revoke it invalidates only if
`used & revoked & (Fc|LAZYIO)`, and `get_caps_used()` counts Fc only while the ObjectCacher holds data.
Two kinds of reads leave the ObjectCacher empty: reads served by `_read_sync` (Fr without Fc), and reads
the kernel answers from its own page cache. In both cases the revoke skips `_release()`, the kernel keeps
its pages, and readers stay stale indefinitely. The condition dates from c6d0c035b2be (PR #22450); v13.2.10
used `revoked & CEPH_CAP_FILE_CACHE`.

## Patch
The patch sets `used |= Fc` whenever Fc is revoked, before `adjust_caps_used_for_lazyio()`. This makes
ceph-fuse treat the kernel page cache as Fc use, as the kernel client does.
- `_release()` then calls `_invalidate_inode_cache()`. With an empty ObjectCacher, `release_set` does
  nothing and the FUSE `ino_invalidate_cb(ino, 0, 0)` is queued. The MDS ack follows through `check_caps`.
- If an Fc cap ref is still held, `_release()` returns false, the same as before the patch.
- LazyIO is unchanged. When LAZYIO is still issued, the adjust step remaps Fc to LAZYIO and nothing is
  invalidated.

## Build and image
- Built in the container q5-builder (quay.io/ceph/ceph:v19.2.7), with the source tree and build in the
  Docker volume q5-cephbuild (~5 GB). Steps: install-deps.sh, then do_cmake.sh with
  `-DWITH_TESTS=OFF -DWITH_MANPAGE=OFF -DWITH_RADOSGW=OFF -DWITH_RBD=OFF -DWITH_KRBD=OFF -DWITH_SPDK=OFF
  -DWITH_SEASTAR=OFF -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_FMT_HEADER_ONLY=ON
  -DCMAKE_BUILD_TYPE=RelWithDebInfo`, then `cmake --build build --target ceph-fuse -j24`.
  Jaeger, LTTng and RDMA were left at their defaults (ON), as in the release build.
- The patched ceph-fuse segfaulted with the release `/usr/lib64/ceph/libceph-common.so.2`. The crash was
  in `Objecter::OSDSession()` at startup and was an ABI mismatch; see `failed-abi-mismatch/`.
  The image `cephfuse-testbed/ceph:v19.2.7-patched` therefore ships its own debug-stripped
  `libceph-common.so.2` in `/usr/lib64/ceph-patched/`. The patched `/usr/bin/ceph-fuse` has its RPATH set
  to that directory, and the original binary is kept as `/usr/bin/ceph-fuse.orig`. Daemons use the
  unchanged release libraries. See `Dockerfile` and `build.sh`.

## Results
Trial command: `run_trial.py --fault none --duration 60 --paths fd,reopen,mmap,stat --no-create
--session-timeout 30`. Project cephfuse-patch, 2026-11-11.
Stale counts are summed over both readers (client2 and client3).

| | trials | fd stale | reopen stale | mmap stale | stat | longest window |
|---|---|---|---|---|---|---|
| patched (q5-patched-f2-*213312/213444/213636) | 3 | 248/7396 (3.4%) | 243/7252 (3.4%) | 248/7397 (3.4%) | 0 | 0.2 / 0.4 / 0.2 s |
| unpatched control (q5-unpatched-ctl-f2-*) | 2 | 4792/4962 (96.6%) | 4726/4894 (96.6%) | 4792/4962 (96.6%) | 0 | 60.1 s+ (censored) |

- With the patch, the remaining stale reads are at most about 0.2 s old, which is one writer interval.
- Reads per path per reader per trial are roughly 1205-1240 in both arms; the reader is paced at 50 ms.
- Read latency p50 is unchanged. p99 rises because of refetches after invalidation:
  mmap 0.06 -> 1.91 ms, reopen 5.45 -> 9.63 ms.

Use `/tmp/q5-sum.py` and `/tmp/q5-lat.py` on v2k (copies are in this directory) to recompute these numbers.
