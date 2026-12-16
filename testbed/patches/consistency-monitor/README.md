# consistency-monitor: in-client invariant checks for ceph-fuse (v19.2.7)

`consistency-monitor.diff` applies to Ceph tag v19.2.7 (`patch -p1` from the source root). It also
applies on top of `fc-revoke/client-fc-revoke.diff`. It has **not been compiled yet**.

## What it checks

ceph-fuse cannot see reads that the kernel answers from its page cache, so it cannot observe a stale
read itself. Instead it checks the invariant whose violation makes a stale read possible:

> File data that the kernel may serve from its page cache must stay covered by a valid Fc.

The monitor checks the two moments at which that coverage ends.

| Check | Logged when | Related result |
| --- | --- | --- |
| **I1** | the client tells the MDS it no longer holds Fc on an inode whose data it handed to the kernel since the last full invalidation it scheduled | Result 1 (stale read with no fault) |
| **I1-async** | as I1, but the invalidation was scheduled and had not yet run | tracker #69761 window |
| **I2** | a session lease lapses while such an inode is still uncovered | stale reads during a partition |

The monitor only writes log lines. It does not change what the client does.

## How it works

Each `Inode` gets four counters (`Inode.h`):

- `kc_fill_gen` is incremented whenever file data goes into the kernel page cache: a FUSE read reply
  (`Client::ll_read`) or a write-through write (`Client::ll_write`). Files opened with `O_DIRECT` are skipped.
- `kc_inval_gen` is set to `kc_fill_gen` when a full-file invalidation is scheduled
  (`Client::_schedule_invalidate_callback` with `off == 0 && len == 0`).
- `kc_inval_done_gen` is set when that invalidation has run (`C_Client_CacheInvalidate::finish`, after
  the kernel callback returns; it takes `client_lock` there, as the existing comment allows).
- `kc_fills_without_fc` counts fills made while the client held neither Fc nor LazyIO (logged at
  `debug_client=5`). Such data is not covered from the moment it enters the kernel.

The kernel may hold uncovered data while `kc_fill_gen > kc_inval_gen`.

- **I1** is checked in `Client::send_cap`, where `cap->implemented` loses Fc. That message is how the MDS
  learns that the client gave up Fc. The check is skipped while another MDS's cap still implements Fc,
  and when LazyIO is held, because LazyIO relaxes coherence on purpose.
- **I2** is checked at the end of `Client::tick()`, once per lapse of each session's `cap_ttl`. It runs
  last so that anything earlier in the tick that drops caches for a lapsed lease (such as the
  stale-lease patch) counts as covering.

## Enabling it

The monitor runs only when all of these hold:

- `client_debug_consistency_monitor=true` (new option, default false);
- `fuse_use_invalidate_cb=true` (the default), so ceph-fuse opens files with `keep_cache`;
- `fuse_disable_pagecache=false` (the default).

Pass the option on the ceph-fuse command line, not with `ceph config set`: the monitors run the release
build and do not know the new option.

```
run_trial.py ... --extra-fuse-args "--client_debug_consistency_monitor=true"
grep consistency-monitor <run-dir>/client*-ceph-fuse.log
```

## Building

The new option changes the generated option table, which lives in `libceph-common`. Build both targets
from the same tree and ship both, as the fc-revoke image does:

```
cmake --build build --target ceph-fuse ceph-common -j24
```

## Expected results (hypotheses to test)

| Setup | props.py | Monitor, expected |
| --- | --- | --- |
| v19.2.7 (libfuse 2), no fault, Result 1 workload | readers stuck | I1 on the readers, at or before stale onset |
| + fc-revoke | stale reads ~3.4%, at most ~0.4 s | no I1; some I1-async |
| + fc-revoke, partition longer than `session_timeout` | stale run 20-24 s | I2 on the cut-off reader |
| + fc-revoke + stale-lease, same partition | stale run at most 0.4 s | no I2 |
| v20.2.5 (libfuse 3), no fault | no stale `read()` | I1 still expected: the Client condition is unchanged, and the kernel's mtime check hides it for `read()` but not for mmap |

The last row is where the two checkers differ by design: props.py reports what readers saw, and the
monitor reports when coverage was lost.

## Limitations

- A read that passes the cap check just before an invalidation runs can put pages back after it. FUSE
  offers no way to order the two, so the monitor counts that data as covered.
- Partial invalidations (truncate ranges) are not counted as covering.
- `_chk_on_inval_done` looks the inode up by vino. If an inode is freed and a new one gets the same
  vino before the callback finishes, the new inode may be marked as invalidated.
- A file that stays in MIX never has Fc released, so data filled without Fc there produces no I1; only
  `kc_fills_without_fc` records it.
