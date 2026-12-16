# fence: an evicted client's in-flight writes never land (v19.2.7, result 3)

## Problem
Analysis: [docs/analysis/result3-zombie-overwrite.md](../../../docs/analysis/result3-zombie-overwrite.md).
- A ceph-fuse client is cut off and evicted. The MDS blocklists its address without an expiry, so
  the monitor's default applies (`mon_osd_blocklist_default_expire`, 1 h).
- If the cut lasts past the entry's expiry, two things go wrong after the network heals:
  - **OSD.** The client's writes that were in flight arrive on the original connection, still
    stamped with the map epoch of the time they were sent (e143, e146 in the analysis). The OSD
    checks only its current map. The entry is gone from it, so the writes apply and overwrite
    data that other clients wrote during the cut.
  - **Client.** The Objecter applies every incremental of one map message in a single loop.
    `Client::handle_osd_map` then looks only at the newest map. An entry added and removed
    within that message is never seen, so the client does not abort its sessions or drop its
    dirty buffers.
- A fix on either side alone is not enough. Cancelling on the client cannot recall bytes already
  queued on the socket (analysis F7). The OSD alone would let the client keep flushing buffered
  data under a newer epoch.

## Fix
- `osd-fence.diff` (`src/osd/PrimaryLogPG.cc`, 33 added lines):
  - `do_op` already refuses a request whose sender is blocklisted in the current map.
  - It now also refuses, with `-EBLOCKLISTED`, a request whose sender was blocklisted in any map
    from the request's own epoch (`m->get_map_epoch()`) to the current one.
  - The maps come from `OSDService::try_get_map`. Maps the OSD no longer stores are skipped, and
    at most 500 epochs are scanned.
  - Each refusal is logged at level 1: `was blocklisted after epoch N, refusing …`.
- `client-fence.diff` (`src/client/Client.cc`, 12 added lines):
  - `StandaloneClient::init` calls `objecter->enable_blocklist_events()`.
  - `Client::handle_osd_map` drains `consume_blocklist_events()`. If any of the client's own
    addresses was added in any epoch since the last map (compared as `TYPE_ANY`, as blocklist
    entries are), it takes the existing "I was blocklisted" path: abort the MDS sessions, purge
    the buffered data, and cancel the writes.

## Results (cluster `cephfuse-fx` on v2k, image `cephfuse-testbed/ceph:v19.2.7-fence`)
Each run was checked with fscheck (`checker/`). The scenarios are in `checker/scenarios/`.

| Scenario | v19.2.7 | With the fix |
|---|---|---|
| 09 cut past blocklist expiry | L, F, P4 violated in 3 of 3 runs: the final value is the evicted client's stale write | pass: the final value is client1's fsynced v1000000 |
| 10 control: reconnect while still listed | pass | pass |
| 13 as 09, the evicted writer fsyncs | F violated in 4 of 4 runs (13 and 14 together): the write that never returned lands after eviction | pass |
| 14 as 09, `client_oc=false` | (as 13) | pass |

On `v19.2.7-all` (all six fixes), 09, 13 and 14 passed twice more each, so each passed in 3 of 3
runs. Unpatched, they failed in 7 of 7.

`fscheck compare` gives the same verdicts:
- `--base` the unpatched runs `zombie-expire-*`, `zombie-expire-fsync-*` and `zombie-expire-nooc-*`;
- `--fix` the runs above.

It reports L, F, P4 and P4-ack as fixed for 09, and F as fixed for 13 and 14.

The fix fired:
- **Run 09, client side.** ceph-fuse logged `blocklisted in an epoch since the last map`, then
  `I was blocklisted at osd epoch 20`.
- **Run 09, OSD side.** 9 s later, osd.0 refused the 74 stale writes queued on the old connection:
  `do_op 172.29.7.102:0/946030481 was blocklisted after epoch 18, refusing osd_op(client.4305.0:79 …`.
  There were 74 such lines, from tid 79 on. In the unpatched run of the analysis, 74 such writes
  were applied.
- **Runs 13 and 14.** osd.1 and osd.2 each refused the one write that never returned.

## Build
- Tree: v19.2.7 (9ec952b) in the Docker volume `fx-cephbuild` on v2k, container `fx-builder`.
- Commands:
  - `git apply osd-fence.diff client-fence.diff`
  - `cmake --build build --target ceph-osd ceph-fuse`
- Image: as for the other patches (`Dockerfile` here). The patched `ceph-osd` and `ceph-fuse`
  load their own `libceph-common.so.2` from `/usr/lib64/ceph-patched`, via RPATH set with
  `patchelf`.
- The OSD containers run the patched `ceph-osd`. MON and MDS are unchanged.

## Before upstreaming
- **Cost of the OSD scan.** The check walks the maps between the request's epoch and the
  current one, for every request that carries an older epoch. Clients are usually a few epochs
  behind, but during map churn every request pays for the walk, and old maps may have to be read
  from disk. Upstream would keep an in-memory index of recent blocklist additions (address to
  epoch), filled as the OSD consumes incrementals, so the check becomes one lookup.
- **Trimmed maps.** A request older than the oldest map the OSD keeps is not checked. The index
  above would close this.
- **Placement.** The helper sits between `do_op`'s doc comment and the function; move it above
  the comment.
- **Not covered: the Linux kernel client.** Scenario 17 makes the kernel client the evicted
  writer, and it still fails on this image (F violated, final value v154).
  - The OSD refused none of its requests.
  - libceph never reads the OSD map blocklist (analysis K1), so the kernel client does not learn
    it was evicted. After the entry expires, it writes its dirty page back as a *new* request
    stamped with the current epoch (K5).
  - No epoch check can tell that request from a legitimate one. The fix belongs in the kernel:
    libceph would check each incremental map for its own address, as this ceph-fuse change does.
  - Scenario 17 is marked as an expected failure on every image.
