# Measuring client-observable consistency of ceph-fuse

> **Report:** [`CS7610_Final_Report.pdf`](CS7610_Final_Report.pdf), in the root of this repository.
>
> **Code repository:** <https://github.com/GuTaoZi/cephfuse-consistency>. If you received these
> files as an upload rather than through GitHub, they are the same as that repository's `main` branch.

Code, patches and recorded data for the CS7610 (Foundations of Distributed Systems) final project
report *Measuring Client-Observable Consistency of Distributed Userspace File Systems* (Sooyoung Lim
and Site Fan, Northeastern University, Fall 2026). Every result in the report can be traced to a
command, scenario, patch or recorded run here; see [Reproducing the report](#reproducing-the-report).

CephFS documents strong cache coherency across clients, but its FUSE client, ceph-fuse, sits behind
the kernel's page cache, which answers read hits without any capability check. We turn CephFS's
promise into four client-observable guarantees (P1 session guarantees, P2 close-to-open, P3
freshness, P4 durability, plus linearizability L, fencing F and value integrity V) and decide them
with **fscheck**, a black-box checker that works from client histories alone. A containerized CephFS
testbed injects partitions, delay, client freezes, daemon kills and evictions timed against Ceph's
own timers.

## Findings

| # | Violation | Breaks | Ceph v19.2.7 | With our fix | Fix |
|---|---|---|---|---|---|
| 1 | Stale lock-in, without faults | P2, P3, L | 96.6% of reads stale | 3.4% | [`fc-revoke`](testbed/patches/fc-revoke/) |
| 2 | Silent loss of acknowledged writes after eviction | L, P4 | 15/15 runs | 0/3 | [`close-writeback`](testbed/patches/close-writeback/) |
| 3 | Overwrite of fsynced data after blocklist expiry | L, F, P4 | 11/11 runs | 0/10 | [`fence`](testbed/patches/fence/) (OSD + ceph-fuse) |
| 4 | Stale reads in partitions longer than `session_timeout` | P3 | 21–24 s windows | ≤ 1 s | [`stale-lease`](testbed/patches/stale-lease/) |
| 5 | Misplaced block after a retried short read | V | 0.9% of reads | 0% | [`read-retry`](testbed/patches/read-retry/) |
| 6 | Zeros at the end of a growing file (Linux FUSE race) | V | 1.9–3.8% | 0.1% | side effect of `fc-revoke` |
| 7 | Old data from a suspended ceph-fuse | P3 | 12.6 s window | — | none possible in ceph-fuse |

Violations 2 and 3 also occur with the Linux kernel client. None of the patches has been submitted
upstream.

## Repository layout

```
CS7610_Final_Report.pdf  the report
checker/                 fscheck: the checker (Python 3.9+, standard library only)
  fscheck/               decision procedures, scenario runner, testbed adapter, recorder reader
  tests/                 unit, soundness, completeness and metamorphic tests
  scenarios/             19 declarative fault scenarios with expected verdicts per image
  evidence/2026-11-29/   48 recorded histories behind the fix verdicts, with a manifest
  evidence/2026-12-15/   the timing and distribution runs (Results 1-3) used in the report
testbed/                 CephFS cluster in containers and the experiment harness
  tb                     deploy, fault-inject and run trials (./tb help)
  harness/               workload, trial driver (run_trial.py), Result 3 driver (zombie.py)
  patches/               five fixes, the recorder and the consistency monitor, each with a README
experiments/             scripts that turn the recorded runs into the report's figures and numbers
docs/checker/            fscheck's specification and input format
demo/                    the interactive walkthrough of Result 1 used in the talk
```

## Quick start

Re-judge the recorded evidence; no cluster is needed:

```bash
cd checker
python3 -m unittest discover -s tests                               # checker tests
python3 -m fscheck expect evidence/2026-11-29/manifest.json         # each unpatched run shows its bug, each patched run does not
python3 -m fscheck scenario judge scenarios/*.json --runs evidence/2026-11-29
python3 -m fscheck check evidence/2026-11-29/sc-01-baseline-overwrite-r1-20261129-023314.jsonl.gz --detail
```

Run experiments on a testbed (Linux host with Docker or rootless podman, `/dev/fuse`, about 16 GB
of memory; see [testbed/README.md](testbed/README.md)):

```bash
cd testbed
bash setup.sh                       # container runtime, image, cluster, smoke test
bash tb trial --name r1 --fault none --duration 60 --writer client1 --readers client2,client3 --paths reopen,stat
cd ../checker
python3 -m fscheck check ../testbed/runs/r1-*/ --detail                    # verdicts, witnesses, stale windows
python3 -m fscheck scenario run scenarios/*.json --testbed ../testbed      # all 19 scenarios
```

## Reproducing the report

| Report | Unpatched run | With the fix | Recorded data (`checker/evidence/`) |
|---|---|---|---|
| Result 1 (Fig. 3, 4) | `tb trial --fault none --duration 60 --writer client1 --readers client2,client3 --paths reopen,stat` | scenario `01` on an image with `fc-revoke` | `2026-12-15/s3-f2-*`, `e1-*`; `2026-11-29/sc-01-*` |
| Result 2 (Fig. 5) | scenario `11`, or `tb trial --fault partition --target client2 --fault-at 15 --fault-dur 75 --tail 20 --session-timeout 30 --session-autoclose 45 --writer client2 --readers "" --no-create` (vary `--fault-at` for the timing series) | scenario `15` (`client_flush_on_close`) | `2026-12-15/s3-f4-*`, `e2-*`; `2026-11-29/sc-11-*`, `sc-15-*` |
| Result 3 (Fig. 6) | `python3 harness/zombie.py --mode expire` (`--heal-after S` sweeps the heal across the blocklist expiry; `--durable-version 1000` as in Fig. 6) | scenarios `09`, `13`, `14` on the `fence` image | `2026-12-15/zombie-*`, `e3-sweep-*`, `r3-expire-dv1000-*`; `2026-11-29/sc-09/13/14-*` |
| Violations 4–7 | scenarios `04`, `02`, `16`/`18`, `07` | `stale-lease`, `read-retry`, `fc-revoke` | `2026-11-29/` |
| Table 3 (validation) | `checker/tests`, `fscheck gen` | — | — |

Figures 3, 5 and 6 and the cross-run numbers of Section 5 come from the recorded data; see
[experiments/README.md](experiments/README.md). Patched images are built from the per-patch
READMEs in [testbed/patches/](testbed/patches/).

## License

Our code (fscheck, the testbed and harness, the experiment scripts and the demo) is released under
the [MIT License](LICENSE). The patches in `testbed/patches/` modify Ceph and are licensed under
Ceph's terms (LGPL-2.1-or-later).

## Citation

See [CITATION.cff](CITATION.cff).
