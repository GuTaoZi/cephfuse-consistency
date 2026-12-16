# sp: bound ceph-fuse page-cache staleness by the cap lease (v19.2.7, on top of Fc-revoke)

## Files
- `stale-lease.diff`: this patch only.
  - Applies to v19.2.7 + `testbed/patches/fc-revoke/client-fc-revoke.diff`.
  - Touches `src/client/Client.cc`, `Client.h` and `MetaSession.h` (49 added lines, about half of them comments).
- `combined.diff`: Fc-revoke + stale-lease against v19.2.7 (`git diff`, 58 insertions).
- Image `cephfuse-testbed/ceph:v19.2.7-patched2`, recipe in `image/Dockerfile`:
  - ceph-fuse gets RPATH `/usr/lib64/ceph-patched` (`patchelf --force-rpath`).
  - `libceph-common.so.2` comes from the same tree (`strip --strip-debug`). Its build-id (b05213e5...) is the same as the
    library in v19.2.7-patched, because the patch does not touch libceph-common.
- Build: in `sp-builder` from volume `q5-cephbuild`.
  - Afterwards `/build/ceph` was put back to Fc-revoke only; its `git diff` is byte-identical to the one found.
  - The tree was rebuilt, so `build/bin/ceph-fuse` matches the source again.
- `trials.txt`: the trial list (name, image, directory, arguments).
- Each trial directory holds `props-detail.txt` (`props.py --detail`) and `check.txt` (`check.py`).
- `scripts/`: the trial runners and the summarizers (`sp-summ.py`, `sp-timeline.py`, `sp-rate.py`).

## Mechanism
- **When a cap counts.** Only while `cap.gen >= session->cap_gen && now < session->cap_ttl`
  ([Inode.cc#L227-L238](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Inode.cc#L227-L238)).
- **Reads that reach ceph-fuse block.**
  - `_read` calls `get_caps(Fr, want Fc)`
    ([Client.cc#L11044-L11050](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L11044-L11050)).
  - `get_caps` waits on `waitfor_caps` while no valid cap covers Fr
    ([#L3781-L3886](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L3781-L3886)).
- **Page-cache hits do not reach ceph-fuse.**
  - With keep_cache ([fuse_ll.cc#L849-L856](https://github.com/ceph/ceph/blob/v19.2.7/src/client/fuse_ll.cc#L849-L856)),
    the kernel keeps serving its pages after the lease lapses.
  - That is the 21-24 s window in q6 cells b and d.
- **New function `Client::_drop_session_caches(s)`.** For every cap of session `s` whose issued or implemented bits
  include Fc or Fr, it does two things:
  - `objectcacher->release_set()`, which drops clean buffers only
    ([ObjectCacher.cc#L2379-L2419](https://github.com/ceph/ceph/blob/v19.2.7/src/osdc/ObjectCacher.cc#L2379-L2419));
  - `_schedule_invalidate_callback(in, 0, 0)`, which leads to `fuse_lowlevel_notify_inval_inode`
    ([fuse_ll.cc#L1230-L1237](https://github.com/ceph/ceph/blob/v19.2.7/src/client/fuse_ll.cc#L1230-L1237)).

  `remove_session_caps` already does the same two calls when a session closes
  ([#L4786-L4797](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L4786-L4797)).
- **Hook 1: `tick()`.**
  - Runs every `client_tick_interval` (1 s), right after `renew_and_flush_cap_releases`
    ([#L7227-L7281](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L7227-L7281)).
  - It calls the function once per lapse, when `!s->caches_dropped && !s->caps.empty() && now >= s->cap_ttl`.
  - A RENEWCAPS reply clears `caches_dropped`
    ([#L2589-L2597](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L2589-L2597)).
- **Hook 2: `CEPH_SESSION_STALE`.**
  - Location: [#L2599-L2605](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L2599-L2605).
  - It is needed because, after a STALE, two code paths set the caps to PIN without taking the revoke path, so the
    Fc-revoke patch never invalidates:
    - `handle_cap_grant` with `was_stale`
      ([#L5904-L5914](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L5904-L5914));
    - `wake_up_session_caps`
      ([#L4426-L4445](https://github.com/ceph/ceph/blob/v19.2.7/src/client/Client.cc#L4426-L4445)).
- **Why Fr is included.** Under MIX, `_read_sync` fills kernel pages without Fc (result 1, steps 8-9).
- **Why the ObjectCacher is cleared.**
  - On resume, the MDS may re-issue Fc unchanged: `resume_stale_caps` calls `issue_caps`
    ([Locker.cc#L2807-L2832](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/Locker.cc#L2807-L2832)).
  - The client then sees no revoke, so stale ObjectCacher data would survive.
- **Other candidate hooks, rejected.**
  - `renew_caps` runs when a renewal is sent and cannot see a lapse.
  - `_dentry_valid` is used only for name lookups.
  - `Cap::gen` versus `cap_gen` changes only on STALE, which hook 2 covers.

## Reads after the drop
- A kernel miss sends FUSE_READ → `_read` → `get_caps`. While the lease is lapsed, `caps_issued()` returns 0, so the
  read waits in `wait_on_context_list(waitfor_caps)`.
- Any of these wakes the read:
  - the resume grants, which the MDS sends before its RENEWCAPS reply
    ([Server.cc#L785-L797](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/Server.cc#L785-L797));
  - the RENEWCAPS reply: `was_stale` → `wake_up_session_caps` → `signal_caps_inode`;
  - session close: `remove_session_caps`, then `I_CAP_DROPPED` → `_renew_caps`.
- Measured: client2's fd reads blocked from the drop (37.7 s) until reconnect (67.6-68.9 s), then returned fresh data.
  The kernel client and page cache off behave the same way.

## Race with the MDS session_timeout
- **Client side.**
  - `cap_ttl` = send time of the last acknowledged renew + session_timeout.
  - The drop runs at the first tick at or after `cap_ttl`: at most 1 s late (measured 0-20 ms).
- **MDS side.**
  - The MDS marks a session stale when `now - max(last_cap_renew, last_seen) >= session_timeout + queue_max_age`
    ([Server.cc#L1163-L1245](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/Server.cc#L1163-L1245)).
  - `last_cap_renew` and `last_seen` are receipt times
    ([SessionMap.cc#L733](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/SessionMap.cc#L733),
    [MDSRank.cc#L1051-L1055](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/MDSRank.cc#L1051-L1055)).
  - It checks every 5 s (`mds_tick_interval`,
    [MDSRank.cc#L755](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/MDSRank.cc#L755)), and only while it is revoking
    caps from the client (`mds_defer_session_stale`).
  - Only then does `revoke_stale_caps` complete the pending revokes, so other clients can get conflicting caps
    ([Locker.cc#L2740-L2804](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/Locker.cc#L2740-L2804),
    [Server.cc#L1248-L1258](https://github.com/ceph/ceph/blob/v19.2.7/src/mds/Server.cc#L1248-L1258)).
- **Ordering.**
  - `t_stale >= t_recv + timeout >= cap_ttl + one-way delay`, so the drop comes before any conflicting write.
  - The exception needs both: the MDS tick lands within the client's tick delay (under 1 s after `cap_ttl`), and the
    client sent nothing after its last acknowledged renew. So the remaining exposure is under `client_tick_interval`.
  - Only clock rates matter, not clock synchronization.
- **Measured margin** (writer resumes minus drop): 7.8-10.9 s. It is larger than the bound because `last_seen` (cap acks
  sent after the last renew) and the 5 s MDS tick both push the MDS later.

## Not covered
- **In-flight reads.** A read that passed `get_caps` before the drop and replies after it can refill kernel pages.
  FUSE has no generation check for this.
  - With OSDs reachable, the window is one OSD read.
  - With OSDs cut off, the read completes after heal, and the STALE drop or the resume revoke then clears the pages.
- **Availability.** During a lapse, reads of cached files block even if nobody writes, because the MDS defers marking
  the session stale. This matches the kernel client and page cache off.
- **Multi-MDS.** The patch also drops caches when another session's cap is still valid. The cost is one refetch.

## Results (60 s trials, 2026-11-18, project cephfuse-sp)
- **Common options:** `--readers client2,client3 --paths fd,reopen,mmap,stat --no-create --session-timeout 30 --fault-at 15 --tail 30`.
- **Builds:** P2 = patched2. P = v19.2.7-patched, as same-session controls and in the q6 rows.
- **Times** are seconds from workload start; the fault starts at 15.1 s.
- **Columns:**
  - "c2 fd win" is client2's longest fd stale window from props. When props lists none, it is check.py `age_max`.
  - "blocked read" is client2's longest fd read.

| trial | img | cell | P1/P2/P3 | torn | c2 fd stale | c2 fd win | writer max block | blocked read | drop(s) | writer resumes | margin |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sp-P2-b-r1 | P2 | b | 0/72/151 | 0 | 28/1199 | 0.19 | 30.38 | 31.1 (37.7-68.9) | 37.72; STALE 68.86 | 45.63 | 7.9 |
| sp-P2-b-r2 | P2 | b | 0/83/170 | 0 | 42/1224 | 0.40 (@74, post) | 33.48 | 30.6 (37.8-68.4) | 37.74; STALE 68.37 | 48.61 | 10.9 |
| sp-P2-d-r1 | P2 | d | 0/76/162 | 0 | 29/1199 | 0.25 (@90) | 30.30 | 30.9 (37.8-68.6) | 37.73; STALE 68.63 | 45.49 | 7.8 |
| sp-P2-d-r2 | P2 | d | 0/68/141 | 0 | 28/1239 | 0.20 | 32.38 | 29.9 (37.8-67.6) | 37.72; STALE 67.62 | 47.67 | 9.95 |
| sp-P1ctl-b-r1 | P | b | 0/66/586 | 0 | 463/1835 | **22.21** (@46.4) | 31.10 | 0.02 | - | 46.38 | - |
| sp-P1ctl-d-r1 | P | d | 0/125/674 | 0 | 461/1833 | **20.61** (@48.3) | 33.04 | 0.04 | - | 48.32 | - |
| q6P-b-r1 | P | b | 0/38/82 | 0 | 17/904 | 0.26 | 31.73 | 46.6 (in flight at fault) | - | 47.03 | - |
| q6P-b-r2 | P | b | 0/75/584 | 0 | 462/1830 | **21.37** | 33.31 | 0.04 | - | 48.55 | - |
| q6P-d-r1 | P | d | 0/64/610 | 7 | 503/1830 | **23.86** | 31.05 | 0.07 | - | 46.25 | - |
| q6P-d-r2 | P | d | 0/51/493 | 0 | 406/1760 | **21.89** | 31.40 | 0.17 | - | 46.71 | - |
| sp-P2-a-r1 | P2 | a | 0/54/112 | 8 (client3, 46.2 s) | 33/826 | 0.40 (@46, post) | 26.42 | 21.6 (in flight at fault) | 37.73 (after heal; MDS never stale) | 41.74 | - |
| sp-P2-f-r1 | P2 | f | 0/86/177 | 0 | 52/934 | 0.21 | 19.91 | 0.05 | none | 35.16 | - |
| sp-P2-n-r1 | P2 | n | 0/97/204 | 0 | 36/1228 | 0.25 | 0.19 | 0.04 | none | - | - |
| sp-P2-n-r2 | P2 | n | 0/102/214 | 0 | 48/1231 | 0.20 | 0.09 | 0.05 | none | - | - |
| sp-P1ctl-n-r1 | P | n | 0/149/316 | 0 | 75/1228 | 0.40 | 0.71 | 0.20 | - | - | - |
| sp-P1ctl-n-r2 | P | n | 0/77/161 | 0 | 52/1230 | 0.20 | 0.28 | 0.08 | - | - | - |

- **All trials:** P1 = 0, P4 = 0, no lost acked writes, every run exited 0. client1 and client3 never ran a drop.
- **Recovery after heal** (check.py) is unchanged: 7.5-8.7 s, against 8.1-9.9 s for P. The reconnect sets it.
- **Cells a and f against q6 P:**

  | | P2 | q6 P (2 runs) |
  |---|---|---|
  | a, writer longest block | 26.4 s | 27.3 s, 26.6 s |
  | a, longest window | 0.40 s | 0.21-0.25 s |
  | f, writer longest block | 19.9 s | 19.9 s, 20.0 s |
  | f, longest window | 0.25 s | 0.40 s, 0.41 s |

- **Torn reads in a-r1** were client3's, and client3's lease never lapsed. q6 P had 7-8 torn reads before the fault in
  cells c and d.
- **Fault-free stale rate** (fd, both readers, pooled):

  | build | runs | stale | per trial |
  |---|---|---|---|
  | P2 | 2 | 206/4919 (4.2%) | 4.0%, 4.4% |
  | P, same-session control | 2 | 244/4909 (5.0%) | 6.5%, 3.4% |
  | P, q6 | 2 | 3.2% | |
  | P, q5 | 3 | 3.4% | |

  Windows stay at or under 0.41 s. The patch never ran in the fault-free trials, so the difference is run-to-run variance.
