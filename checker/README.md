# fscheck: a consistency checker for shared-file-system client histories

`fscheck` decides, from what clients observed, whether a run kept these properties:
- **P1** session guarantees;
- **P2** close-to-open;
- **P3** freshness;
- **L** linearizability;
- **F** fencing of evicted clients;
- **P4** durability;
- **V** value integrity: no zeros, misplaced or torn blocks.

The definitions are in [docs/checker/spec.md](../docs/checker/spec.md) and the input format in
[docs/checker/format.md](../docs/checker/format.md).

It works on histories of any size and any number of objects, clients and concurrent writers. One
core checks about 250,000 operations per second. It has no dependencies beyond Python 3.9.

## Install

```
pip install ./checker          # provides the `fscheck` command
# or, without installing:
cd checker && python3 -m fscheck --help
```

## Commands

| Command | What it does |
|---|---|
| `fscheck check RUN_OR_HISTORY... [--detail]` | one line per input; `--detail` adds witnesses and stale windows |
| `fscheck check ... --json report.json --junit report.xml --quiet` | for CI: machine-readable reports and the exit status only |
| `fscheck check ... --eps-ms 5` | clients on different hosts with clocks within 5 ms |
| `fscheck check ... --allow P3,L` | known issues that do not fail the run |
| `fscheck validate FILE...` | is the input a well-formed history? Errors come with line numbers |
| `fscheck export RUN_DIR OUT.jsonl` | convert a testbed run to the normalized format |
| `fscheck expect regression.json` | recorded runs and the verdict each must give |
| `fscheck scenario run scenarios/*.json` | run fault scenarios on the testbed and judge them |
| `fscheck watch LOG_DIR --eps-ms 5` | keep checking live logs (a canary on a real cluster) |
| `fscheck compare --base RUN... --fix RUN... --fixes L,F` | A/B verdict for a fix: each property fixed, reduced, same, increased or regressed |
| `fscheck gen OUT.jsonl --ops 1000000 --multi-writer` | a synthetic history, for trying the checker or load-testing it |

**Exit status** (`check`, `validate`):
- 0: pass;
- 1: a property was violated;
- 2: malformed input;
- 3: undecided, because the input breaks a model assumption (a version written twice).

Over several inputs, the worst status is returned.

**Accepting a fix** (`compare`):
- **How properties are compared.** Read-level properties (P1–P3, V) as rates per read;
  run-level ones (L, F, P4) as the number of runs that violate them.
- **"Fixed".** The fixed runs show no violations of the property. For read-level properties,
  `compare` also prints the rule-of-three 95% bound on the remaining rate, 3/reads. So
  "fixed" says how much was observed; it is not a proof.
- **Exit status 1:**
  - a property named in `--fixes` was not fixed;
  - a property that held before now fails (unless it is listed in `--allow`);
  - with `--strict`, any higher rate.

**Output columns of `check`.** Counts of violating reads, by property:
- P1, P2, P3;
- L: conflicting versions;
- F;
- P4 and P4a: acknowledged writes lost with no later error;
- torn;
- phS: phantom reads;
- unk: reads of a version nobody wrote;
- doc: violations on mmap, which CephFS documents as not coherent;
- longest: the longest stale stretch; `+` means it lasted until the run ended.

## Testing a file system: scenarios

`scenarios/*.json` are acceptance tests. Each one gives a workload, a fault and the properties a
correct file system keeps under that fault:

| # | Scenario | Must hold |
|---|---|---|
| 01 | no fault, overwrite | P1, P4, V; stale windows ≤ 1 s |
| 02 | no fault, append, page cache on | P1, no misplaced blocks (zero tails allowed: a Linux issue) |
| 03 | reader partitioned < session_timeout | everything |
| 04 | reader partitioned > session_timeout | P1, P4, V; stale windows ≤ 1 s |
| 05 | active MDS killed (failover) | everything |
| 06 | an OSD killed and restarted | everything |
| 07 | reader's ceph-fuse frozen past session_timeout | P1, P4, V; stale windows ≤ 1 s |
| 08 | writer's network: delay, jitter, 5% loss | everything |
| 09 | writer evicted, partition outlasts blocklist expiry | L, F, P4 |
| 10 | writer evicted, reconnects while blocklisted | L, F, P4 |
| 11 | buffering sole writer evicted | P4 (losing unflushed data is documented) |
| 12 | as 11, with fsync | L, P4 |
| 13 | as 09, the evicted writer fsyncs | L, F, P4 |
| 14 | as 09, `client_oc=false` | L, F, P4 |
| 15 | as 11, with `client_flush_on_close` (patched ceph-fuse) | L, P4 |
| 16 | as 02, with `fuse_cache_requires_fc` (patched ceph-fuse) | P1, no zero tails; stale windows ≤ 1 s |
| 17 | as 09, the evicted writer is the kernel client | L, F, P4 |
| 18 | as 02, the writer keeps the file open | P1, no misplaced blocks; stale windows ≤ 1 s |
| 19 | as 18, with `fuse_cache_requires_fc` (patched ceph-fuse) | P1, no zero tails; stale windows ≤ 1 s |

What each image is known to fail is recorded in the files (`xfail`, `known`). The results on
`v19.2.7-all` are in `docs/results/2026-11-29/fixes.md`. The recorded runs are in
`evidence/2026-11-29/`, and CI re-judges them on every push.

```
cd checker
TB_PROJECT=... TB_NET=... CEPH_TAG=v19.2.7 \
  python3 -m fscheck scenario run scenarios/*.json --junit scenarios.xml
python3 -m fscheck scenario run scenarios/04-partition-long.json --dry-run   # show the commands
```

The runner drives `testbed/harness/run_trial.py` or `zombie.py`, then checks each run directory.

**Known bugs per image.** What a scenario should give depends on the image under test
(`CEPH_TAG`):
- `"xfail": [{"images": [...], "reason": ...}]` marks a scenario as expected to fail on those
  images. It is then reported as XFAIL and does not fail the suite.
- If it passes there instead (XPASS), the suite fails: the bug is gone, or the scenario no longer
  reproduces it, so the file must be updated.
- `"only_on"` skips a scenario on other images. It is used for options that only the patched
  ceph-fuse knows.
- `"known": [{"images": [...], "allow": ["P2", "P3"], "reason": ...}]` is narrower than xfail.
  On those images, only the listed properties may be violated; every other expectation still
  applies. The accepted counts are printed with the reason. It is used for the fc-revoke
  residual in the fault scenarios.
- `fscheck scenario judge scenarios/*.json --runs DIR` re-judges recorded runs against the
  current files, without running anything. Each run is judged for the image it recorded in
  `trial.json` (`ceph_tag`).
- The last line of the output counts passed, failed, expected failures, unexpected passes and
  skipped runs.
- In JUnit, XFAIL and skipped runs are `skipped`, and XPASS is a `failure`.

## Without our test programs: the client's own record
A ceph-fuse built with `testbed/patches/recorder` records what it served when
`client_history_file` is set. The harness turns it on with `--record-history`, one
`<client>-history.jsonl` per mount.

```
fscheck check RUN_DIR --source recorder     # judge the run from ceph-fuse's record
fscheck check RUN_DIR --source workload     # the same run, from the test programs' logs
```

A scenario file selects it with `"source": "recorder"`.
- **Format and adapter:** `fscheck/trace.py`.
- **Limits:** `docs/checker/spec.md` §5. The main one is that reads served from the kernel page
  cache never reach ceph-fuse, so only cache misses are recorded unless the page cache is off.

## Normal operation: a canary

On a real cluster, run a slow writer on one host and readers on others. Each logs to a shared
directory, with its host in the file name. Then watch the directory:

```
python3 testbed/harness/workload.py writer --dir /mnt/cephfs/.canary --log /shared/canary/writer-hostA.jsonl --interval 1
python3 testbed/harness/workload.py reader --dir /mnt/cephfs/.canary --log /shared/canary/reader-hostB.jsonl --interval 1 --paths fd,reopen
fscheck watch /shared/canary --eps-ms 5 --every 10 --window 300
```

- **Clock offsets:** `--eps-ms` must be at least the largest clock offset between the hosts (for
  example, from `chronyc tracking`). A violation is reported only if it holds for every offset
  within that bound.
- **Window:** each pass keeps all writes but only the reads of the last `--window` seconds.
  Dropping reads never creates a violation.

## Trusting the checker

`python3 -m unittest discover -s tests` (also run by `.github/workflows/checker.yml`) covers:

| Test | Shows |
|---|---|
| zone test vs exhaustive search on random histories | L is decided correctly |
| simulated linearizable histories with concurrent writers and pending writes | no false alarm on any property |
| planted stale reads, lost writes, zero reads | every planted anomaly is reported |
| raising `--eps-ms`, shifting time, dropping reads | violations never increase, and results are invariant to the time shift |
| merging independent objects | results add up (linearizability is local) |
| malformed input | rejected with line numbers |
| `test_regression.py` | same answers as the earlier `props.py` on 211 recorded runs (set `FSCHECK_RUNS`) |

## Layout

- `fscheck/model.py`: the history model and its JSON-lines format.
- `fscheck/harness.py`: reads a testbed run directory.
- `fscheck/checks.py`: the properties.
- `fscheck/linear.py`: the linearizability zone test, and the exhaustive search that tests it.
- `fscheck/gen.py`: the simulator for linearizable histories and the anomaly planter.
- `fscheck/scenario.py`: the declarative scenario runner.
- `fscheck/cli.py`: the command line.
- `regression.json`: the six known problems as expected verdicts on recorded runs.
- `scenarios/`: acceptance scenarios.
