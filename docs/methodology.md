# Methodology: verifying the consistency of CephFS through ceph-fuse

This document is the end-to-end workflow of the project: from finding candidate problems, through code instrumentation and experiments, to root-causing and reporting. It is the methodology half of the work. The other half, defining *which* consistency properties we verify, is Sooyoung's part. The two meet at stage S1, and `consistency-claims.md` is the shared starting point for both.

**Scope.** File-data I/O consistency in CephFS through **ceph-fuse**, the userspace client: `ceph-fuse` plus the libcephfs `Client` it is built on. The kernel client is used only as a baseline for comparison. Metadata-only behaviour (directory listings, renames) and other file systems are out of scope.

## Research questions

- **RQ1 (claims vs. behaviour, no faults).** Which of the consistency properties that CephFS claims (`consistency-claims.md`) does ceph-fuse actually provide, and under which configurations, access paths and releases?
- **RQ2 (under faults).** How do those properties degrade under network faults and client or server failures? Specifically, how often are they violated, for how long, and does acknowledged data survive?
- **RQ3 (mechanisms).** For each violation, which code path causes it, when was it introduced, and what is the smallest fix? Is it a bug, or a documented trade-off?

## The workflow at a glance

```mermaid
flowchart TD
  S1["S1 Claims → properties<br/>(with Sooyoung)"] --> S2["S2 Problem finding<br/>→ hypothesis cards"]
  S2 --> S3["S3 Workload and oracle design"]
  S3 --> S4["S4 Instrumentation"]
  S4 --> S5["S5 Fault and schedule injection"]
  S5 --> S6["S6 Experiments"]
  S6 --> S7{"S7 Triage:<br/>violation?"}
  S7 -- "no" --> S2
  S7 -- "documented exception" --> S9
  S7 -- "undocumented" --> S8["S8 Root cause, minimise,<br/>bisect, validate fix,<br/>demonstrate impact"]
  S8 --> S9["S9 Report:<br/>upstream issue and paper"]
  S8 -. "new mechanism<br/>suggests new hypotheses" .-> S2
  S6 -. "unexpected result" .-> S4
```

Each stage has inputs, outputs and an exit criterion. The loop from S7 and S8 back to S2 is deliberate: every confirmed mechanism tends to suggest relatives. F2, for example, led to the mmap and O_APPEND hypotheses below.

## Division of work and interfaces

| Stage | Owner | Hand-off |
|---|---|---|
| S1 claims → properties | **Sooyoung** (defines properties); methodology checks they are measurable | A list of properties, each written as a predicate over a recorded history (see S3), with the conditions under which Ceph claims it |
| S2–S8 | **Methodology** (this document) | Hypothesis cards, harness, traces, datasets, minimal reproducers |
| Code-level questions arising in S2 and S8 | Sooyoung (code-level scope) and methodology, jointly | For each property, the code conditions that are supposed to enforce it (as in `consistency-claims.md` §2) |
| S9 | Both | Upstream reports, final report |

---

## S1 · From claims to testable properties

- **Input.** The documentation, source and paper claims in `consistency-claims.md` (D1–D5, E1–E6, the ceph-fuse option caveats).
- **Activity.**
  - Turn every claim into a predicate over a *history*. A history is the list of operations, each with client, operation, file and range, value written or read, invoke time, complete time, and result.
  - For each property, record the *conditions* under which it is claimed:
    - file-lock state (SYNC, MIX or EXCL);
    - access path (`read()` on an open file, reopen, mmap, O_DIRECT, LazyIO);
    - configuration (`fuse_disable_pagecache`, `client_oc`);
    - failure regime (none, partition shorter than `session_timeout`, eviction, blocklist expiry).
- **Output.** A property table, with documented exceptions marked as *excluded* rather than *violations* (mmap, writes crossing object boundaries, LazyIO). Starting point: `consistency-claims.md` §3.
- **Exit criterion.** Every property in scope has a checker predicate and a stated claim source.

## S2 · Problem finding: generating hypotheses

Four complementary sources. Each produces **hypothesis cards** (template in the appendix).

1. **Community evidence (done).**
   - Ceph tracker: 22,718 issues indexed, 224 read in full, 44 in-scope entries covering 68 IDs.
   - Also GitHub PRs, mailing lists and the QA suite.
   - The value is finding mechanisms other people already half-diagnosed. Examples: #69761 (asynchronous invalidation), #73321, #12653, and the 2020 dev@ thread that described F2.
2. **Protocol and code analysis: the *coherence-edge inventory*.**
   - List every cache that can serve a read:
     - the kernel page cache;
     - kernel attr and dentry caches;
     - the client's ObjectCacher;
     - the client's inode metadata;
     - the MDS.
   - List every edge that updates or invalidates each cache:
     - cap revoke → `_release` → `notify_inval_inode`;
     - truncation;
     - session loss;
     - the kernel's `auto_inval_data`;
     - lease expiry.
   - Record the condition guarding each edge.
   - **Every edge that is conditional, asynchronous, or missing for some path is a hypothesis.** F2 is the conditional edge `used & revoked & FILE_CACHE`; #69761 is the asynchronous one.
3. **Differential analysis.** Run the same workload on variants that should behave the same, and treat any divergence as a candidate:
   - ceph-fuse vs. the kernel client;
   - libfuse 2 vs. libfuse 3 builds;
   - releases v13 → v20;
   - `client_oc` on vs. off;
   - page cache on vs. off.

   This is how F1 and F2's version dependence were found. A release-level bisect then localises *when* behaviour changed, and git history localises *which commit* (for F2, PR #22450 in 2018).
4. **Specification vs. implementation.** Compare each claim against the code that is supposed to enforce it. Examples: the paper's object locks vs. today's documented tearing; the `fuse_disable_pagecache` caveat vs. the headline "strong coherency".

**Open hypotheses from the work so far** (to be turned into cards):

| ID | Property at risk | Mechanism | Trigger |
|---|---|---|---|
| H-mmap | Linearizable read (documented exception E3, but never measured) | mmap page faults bypass `auto_inval_data`; only Fc-revoke invalidation helps | mmap reader plus remote writer, on libfuse 2 and libfuse 3 builds |
| H-append | Write atomicity / no lost appends | The kernel computes the O_APPEND offset from its cached `i_size` (`fs/read_write.c:1747`) | Two clients appending through long-lived fds |
| H-69761 | Linearizable read | The Fc ack is sent before the kernel invalidation runs | Measure the window on a libfuse 3 build while loading the Finisher thread |
| H-resume | Linearizable read after a partition | The stale → resume path does not invalidate caches | Partition shorter than `session_timeout` with a read-cached file |
| H-locks | Consistency under fcntl locks (ping_pong) | Kernel pages survive a lock hand-off | CTDB `ping_pong -rw` on 3 clients (#12653, #16228) |
| H-fsync-err | Durability error reporting | `fsync` after the purge returns 0; the error surfaces only at `close` | Eviction with buffered data (source map, walkthrough c) |

- **Exit criterion.** Each hypothesis states a predicted observable and a falsifying experiment.

## S3 · Workload and oracle design

**History model.** Each client process logs one JSON record per operation: client, op, path, offset and length, value ID, `t_invoke`, `t_complete`, return value or errno. All containers share one host kernel, so wall-clock timestamps are directly comparable. On real clusters, add per-host clock-offset estimation.

**Value design.**
- Every write carries a **unique, self-describing version**: each 512-byte block is stamped with `(version, writer, block#)`. This lets the checker tell *stale* (a whole older version) apart from *torn* (mixed versions), *zero* (a hole) and *garbage*.
- Keep each write ≤ 128 KiB, so it is a single `FUSE_WRITE` request on libfuse 2 builds, and object-aligned. Unless a hypothesis is *about* splitting or object boundaries, this keeps documented exceptions out of the measurement.

**Checkers** (one per property; the single-writer versions already exist in `testbed/harness/check.py`):

| Property | Check |
|---|---|
| Linearizable read/write | Single writer: a read must return a version ≥ the newest one committed before `t_invoke`. Multiple writers: unique values plus a linearizability checker for registers (Wing–Gong style search, as in Porcupine or Knossos). Report stale-read rate, staleness age, and visibility delay per version. |
| Close-to-open | Pair each writer `close()` with later reader `open()`s and check the reads after them |
| Read-your-writes, monotonic reads | Per-client ordering checks over that client's own history |
| Write atomicity | Torn-block detection from the block stamps |
| Durability | Final state (read on a fresh mount) against the set of `fsync`-acknowledged and `close`-acknowledged writes |
| Fencing | Final state against the timeline of eviction, blocklist expiry and other clients' fsynced writes (`zombie.py`) |

**Workloads.**
- *Targeted microbenchmarks*, one per hypothesis: same-size in-place overwrite; long-lived fd vs. reopen; mmap reader; O_APPEND appenders; truncate and extend; lock-protected update (ping_pong).
- *Application-shaped scenarios* for impact: a configuration file pushed by `scp` or `rsync` while other nodes read it; `tail -f` of a log; a lock-protected counter.

**False-positive control.**
- Never read and write the same file concurrently from the *same* client. An unfixed kernel race would be counted against Ceph.
- Run a no-fault baseline for every configuration, and a page-cache-off control.

**Exit criterion.** Each checker is validated on a known positive (for example F2 on v19 and v20) and a known negative (page cache off: 0 violations).

## S4 · Instrumentation

The goal is to explain *why* a checker fired, at the right layer, while perturbing timing as little as possible.

| Layer | What we observe | How | Cost |
|---|---|---|---|
| L0 application | The history (S3) | Workload logs | Negligible |
| L1 FUSE protocol | Negotiated capabilities (`AUTO_INVAL_DATA`, `max_write`), per-request ops | `ceph-fuse --fuse_debug=true` (INIT reply); `ldd` for the libfuse version | High if left on; use only for the INIT check |
| L2 libcephfs Client | Cap grants and revokes, `revocation of …`, `_release`, `_invalidate_inode_cache`, `_read_sync` vs. `_read_async`, `renew_caps`, `mark_caps_flushing` | `--debug_client=10` or `20`; existing `dout` lines, no rebuild | Medium to high: compare violation rates with debug off |
| L3 kernel FUSE | Whether and when kernel pages are dropped, when attributes are refreshed | `bpftrace` or ftrace kprobes on `fuse_reverse_inval_inode`, `fuse_change_attributes`, `invalidate_inode_pages2_range`, `fuse_readahead`, `fuse_perform_write` | Low; needs root on the VM (not possible in rootless podman) |
| L4 MDS | File-lock state and caps per client; session state | `ceph tell mds.<id> dump inode <ino>`; `session ls` polling (already in `run_trial.py`); `--debug_mds=10` for `Locker` transitions | Low (polling) to medium |
| L5 OSD and maps | Blocklist entries and epochs; which ops reached the OSDs, and when | `ceph osd blocklist ls`; `ceph daemon osd.N dump_historic_ops` | Low |

**Code-level probe points.** If the existing logs are not enough, add targeted log lines or counters, or USDT probes, at these places in v19.2.7. Two ways to do it: (a) uprobes on symbols, if debug info is available for the image (to be checked); (b) rebuild only the `ceph-fuse` target with a small patch. Option (b) is also what fix validation needs (S8).

| Probe point | What to record | Answers |
|---|---|---|
| `Client::handle_cap_grant` revoke branch, `Client.cc#L5997-L6024` | `revoked`, `used`, whether the ObjectCacher set is empty, which branch was taken | F2: why an Fc revoke skipped invalidation |
| `Client::_schedule_invalidate_callback` / `_async_invalidate`, `Client.cc#L4449-L4485` | Time the request was queued vs. time `ino_invalidate_cb` returned | #69761 window length |
| `Client::_read` decision, `Client.cc#L11107-L11120` | Cached or synchronous read, and the caps held | Which reads seed the kernel cache without the ObjectCacher |
| `Client::_write` buffered vs. sync, `Client.cc#L11843-L11948` | Path taken; the time dirty data is flushed | Silent-loss window (F4) |
| `Client::handle_osd_map` / `remove_session_caps` | Blocklist detected, dirty data purged, `async_err` set | F4, F6, H-fsync-err |
| Kernel `fuse_reverse_inval_inode` (kprobe) | Time the pages were actually dropped | Ground truth for the window between ack and invalidation |

**Correlation keys.** Inode number (identical in FUSE and Ceph), cap sequence numbers, OSD op tids, and wall-clock timestamps.

**Exit criterion.** For every confirmed violation, a time-aligned trace across L0–L4 shows the causal chain.

## S5 · Fault and schedule injection

- **Fault catalogue (implemented in `run_trial.py` and validated):**
  - client↔all, client↔MDS, client↔OSD partitions (iptables DROP or REJECT);
  - netem delay and loss;
  - `docker pause`;
  - SIGSTOP of the ceph-fuse daemon only;
  - MDS and OSD kill;
  - blocklist expiry (`zombie.py`).
- **Time regimes.** Measure fault duration relative to the protocol timers:
  - shorter than `session_timeout` (resume);
  - longer than `session_timeout` (stale, or evicted at once if a write cap is wanted);
  - longer than `session_autoclose` (evicted);
  - longer than autoclose plus blocklist expiry (fencing gap).

  Timers can be lowered to 30 s, and blocklist expiry to 60 s, to keep trials short.
- **Protocol-aware triggering (next step).** Inject faults on protocol *events* seen through S4 instead of at fixed times. Examples:
  - right after the MDS sends a revoke to client X;
  - right after a write is acknowledged but before the flusher runs;
  - while the lock is changing state.

  This targets the narrow windows where mechanisms differ, in the spirit of lineage-driven fault injection and of Monarch's faults between syscalls.
- **Schedule perturbation to widen race windows**, for #69761 and other asynchronous edges:
  - CPU-throttle the ceph-fuse container (`docker update --cpus`);
  - load the Finisher with many files;
  - add delay at the invalidation probe point in a patched build.

## S6 · Experiment design and execution

| Factor | Levels |
|---|---|
| Release and libfuse build | v13 (control: before PR #22450), v18.2.8 (libfuse 3), v19.2.7 and v20.2.4 (libfuse 2), v20.2.5 (expected libfuse 3) |
| Cache configuration | default; `client_oc=false`; `fuse_disable_pagecache=true` |
| Access path | `read()` on a long-lived fd; reopen per read; mmap; O_DIRECT; O_APPEND writer |
| Fault and regime | none; the S5 catalogue × the time regimes |
| Workload | targeted microbenchmark; application scenario |
| Baseline | kernel client, same workload |

- **Metrics:**
  - violation rate per property;
  - staleness age and per-version visibility delay;
  - lock-in rate and onset time (F2);
  - silent-loss window and count;
  - overwrites of durable data;
  - writer stall time;
  - recovery time after heal.
- **Statistics.**
  - At least 5 (preferably 10) repetitions per cell, with randomized order.
  - Bernoulli outcomes (lock-in, overwrite) get rates with Wilson confidence intervals.
  - Staleness windows are often *still open at trial end* (censored), so estimate their distribution with Kaplan–Meier rather than averaging.
- **Reproducibility.** Every trial records:
  - the image tag and digest;
  - `ldd` of ceph-fuse and the FUSE INIT flags;
  - `uname -r`;
  - all Ceph settings;
  - the fault timeline;
  - raw logs.

  The harness already writes `trial.json`, `events.jsonl`, `sessions.jsonl`, the reader and writer histories, `summary.json` and the daemon logs per trial.
- **Exit criterion.** Each research question has a filled matrix with confidence intervals.

## S7 · Triage

```mermaid
flowchart TD
  V["Checker reports a violation"] --> FP{"Harness artefact?<br/>(same-client race, clock,<br/>checker bug)"}
  FP -- "yes" --> FIX["Fix the harness, rerun"]
  FP -- "no" --> DOC{"Covered by a documented exception?<br/>(mmap E3, object boundary E2,<br/>LazyIO E4, eviction loss E5)"}
  DOC -- "yes" --> MEAS["Measure it anyway<br/>(how large is the documented gap?)"]
  DOC -- "no" --> REP{"Reproducible<br/>across 5+ runs?"}
  REP -- "no" --> MORE["Add instrumentation,<br/>widen the window (S4/S5)"]
  REP -- "yes" --> CFG{"Default configuration?"}
  CFG -- "yes" --> HIGH["High priority → S8"]
  CFG -- "no" --> MED["Configuration-dependent → S8,<br/>and check the docs for that option"]
```

## S8 · Root cause, minimisation, validation and impact

1. **Trace alignment.** Build the causal chain from the time-aligned L0–L4 traces. Example: F2's `_read_sync` → empty ObjectCacher → a revoke with no invalidation → 0 `ll_read` calls.
2. **Minimise.**
   - Shrink the workload to the smallest reproducer, such as F2's two shell loops.
   - Then shrink the configuration: a single file, no faults if possible.
3. **Localise in history.** Bisect across released container images, then read the git history of the guilty lines. For F2, v13.2.10 had `revoked & FILE_CACHE` and v14.2.0 had `used & revoked & …`, which leads to PR #22450.
4. **Validate the fix.**
   - Patch, rebuild `ceph-fuse`, and rerun the identical matrix cell. The violation must disappear without new ones.
   - Run a regression control (Mimic) where possible.
5. **Demonstrate impact.** Show the consequence at application level, not just in the checker. Examples:
   - nodes keep serving an old configuration file for minutes;
   - a lock-protected counter loses increments (ping_pong);
   - an fsynced record is overwritten after a partition heals (F6).

## S9 · Reporting

- **Upstream.** File a tracker issue containing:
  - a minimal reproducer;
  - version and libfuse details;
  - the trace excerpt;
  - links to related issues and history (for F2: #12653, #19854, #20938, #63361, #73321, #69761, the 2020 dev@ thread, and PR #22450);
  - a proposed fix.

  Filing is a team decision; nothing has been filed yet.
- **Report and paper.** For each property: claim, measurement, violations, mechanism, fix. Follow it with the experiment matrix and its statistics.

---

## Current status

| Stage | Status | Where |
|---|---|---|
| S1 | First draft of claims and candidate properties | `docs/consistency-claims.md` |
| S2 | Community mining, source map and history analysis done; first hypotheses listed above | research notes (`cephfuse_io_issues.md`, `cephfuse_io_prs_tests.md`, `ceph_source_map.md`) |
| S3 | Single-writer harness and checkers working; multi-writer linearizability checker, close-to-open and per-client checks still to do | `testbed/harness/` |
| S4 | L0, L1, L2, L4 and L5 in use; L3 (kprobes) and code probes not started | — |
| S5 | Full fault catalogue validated; protocol-aware triggering not started | `run_trial.py`, `zombie.py` |
| S6 | 39 trials across v18, v19 and v20 | `testbed/runs/` |
| S7–S8 | F2 fully root-caused and localised to a commit; F4 and F6 confirmed with controls | `testbed/FINDINGS.md`, `docs/ceph-fuse-code-path.md` |
| S9 | Draft F2 upstream report; not filed | `testbed/FINDINGS.md` |

**Suggested next steps, in order:**
1. Agree S1 properties with Sooyoung.
2. Run the testbed on the ARM64 laptop.
3. Add the multi-writer, close-to-open and per-client checkers.
4. Run the v13 regression control and v20.2.5 once it is released.
5. Add L3 kprobes and the #69761 probe.
6. Work through the hypothesis cards H-mmap, H-append and H-locks.
7. Decide on the upstream report.

## Appendix A · Hypothesis card template

```
ID:            H-<short-name>
Property:      (from S1) e.g. linearizable read
Claim source:  (consistency-claims.md row) e.g. D1, D4
Mechanism:     code path with permalinks; which cache, which edge, which condition
Trigger:       workload + configuration + fault + timing
Prediction:    observable outcome if the hypothesis holds (and if it does not)
Experiment:    matrix cell(s), repetitions, controls (baseline, kernel client, page cache off)
Instrumentation needed: L-layers / probe points
Status:        open | confirmed (F#) | refuted | documented exception
Evidence:      trial IDs, trace excerpts
```

## Appendix B · Per-trial record (as produced by the harness)

| File | Content |
|---|---|
| `trial.json` | All parameters, image tag, kernel, architecture |
| `events.jsonl` | Workload start and stop; fault start and end (wall-clock ns) |
| `writer.jsonl`, `reader-<client>.jsonl` | The history (S3) |
| `sessions.jsonl` | MDS session state and health, polled every 2 s |
| `<client>-ceph-fuse.log` | Client debug log (level per trial) |
| `final.json` | Final state read through a fresh mount |
| `summary.json` | Checker output |
