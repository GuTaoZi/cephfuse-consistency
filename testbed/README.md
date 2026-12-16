# CephFS + ceph-fuse testbed

A small CephFS cluster in Docker for measuring ceph-fuse consistency, plus `tb`, a script that deploys and maintains it.

```
            ┌──────── 172.30.0.0/24 (cephnet) ─────────────────────────────┐
 client1 .101 ─┐                                                           │
 client2 .102 ─┼─ ceph-fuse ──► mon .10   mgr .11                          │
 client3 .103 ─┘       │        mds-a .30 (active)   mds-b .31 (standby)   │
                       └──────► osd0 .20   osd1 .21   osd2 .22  (BlueStore) │
            └──────────────────────────────────────────────────────────────┘
```

- **1 MON, 1 MGR, 3 OSDs, 2 MDS** (one active, one standby), and **3 ceph-fuse clients**. Each runs in its own container with a static IP, so any client↔MDS or client↔OSD link can be cut on its own.
- Pools are replicated **size 3 / min_size 2**. One OSD can fail without losing data or availability.
- Image: `quay.io/ceph/ceph:<CEPH_TAG>` plus tc, iptables and fuse tools. It is multi-arch (amd64 and arm64), so it runs on Apple-silicon Linux VMs.
- No cephadm. `image/entrypoint.sh` bootstraps each daemon by role on first start and reuses its data on restart.

## Setup

`bash setup.sh` prepares everything for the current user, in this order, and skips what is already done:
1. **Container runtime.** A Docker daemon you can use is taken as is. Otherwise it sets up rootless podman with a Docker-compatible API: it checks subordinate uids, `XDG_RUNTIME_DIR` and linger, fetches missing tools with nix and pins them under `.tools/` (safe from `nix-collect-garbage`), and writes `env.local.sh` (machine-local, git-ignored).
2. **Host checks** (`tb doctor`).
3. **Image** (`tb build`; the first build pulls `quay.io/ceph/ceph`, about 1.5 GB).
4. **Cluster** (`tb up`, waits for `HEALTH_OK`).
5. **Smoke test:** client1 writes a file through ceph-fuse, client2 reads it back.

On Docker hosts (e.g. Ubuntu) it uses the daemon directly. If Docker confines containers with AppArmor, `tb` runs the three clients unconfined (`compose.apparmor.yaml`), because the default profile denies the FUSE mount. If another checkout on a shared daemon already uses the cluster name or an overlapping subnet, setup picks `cephfuse-$USER` and a free /24 and saves them in `env.local.sh`.

Options: `--check` (report only, change nothing), `--no-up`, `--no-smoke`, `--podman`, `--rebuild`. Overleaf's sync drops executable bits, so run scripts as `bash setup.sh` / `bash tb`.

## Containerized tools (several users at once)

The toolbox image runs `tb` and the harness, so you need only Docker (or a Docker-compatible podman
API) on the host. Every login name gets its own cluster (`cephfuse-<user>`), its own /24 subnet (kept
in `runs/<user>/.tbnet-*`, because the mon's address is stored in its data) and its own
`runs/<user>/` folder. Two people can therefore test at the same time, even from one shared checkout.
Run everything from `testbed/`:

```bash
alias tbx='docker compose -f compose.toolbox.yaml run --rm tb'   # once per shell
tbx env                     # your project, subnet and runs folder
tbx up                      # build if needed, start your cluster, wait for HEALTH_OK
tbx trial --name t1 --fault none --duration 60 --paths reopen,stat --no-create --session-timeout 30
tbx props runs/$USER/t1-*   # P1-P4 verdicts;  also: tbx check <dir>, tbx zombie ..., tbx test
tbx status | tbx down | tbx destroy --yes
```

- **Overrides:** `TBX_CEPH_TAG=v20.2.5`, `TBX_PROJECT=...`, `TBX_NET=...`. These are deliberately not
  `TB_*`: compose reads `.env`, which names the default cluster.
- **Rootless podman:** `export DOCKER_SOCK=$XDG_RUNTIME_DIR/podman/podman.sock` and point `DOCKER_HOST`
  at it first.
- **Host-only features:** the kernel-client mode still needs `sudo modprobe ceph` on the host.
  Inside the toolbox, `tb doctor` cannot check `/dev/fuse` or kernel modules.
- **Tested 2026-11-12:**
  - on v2k (Docker), two users brought up clusters and ran trials concurrently from one checkout;
  - on valinor1 (rootless podman), a full up / trial / props / destroy cycle.

## Quick start

```bash
cd testbed
./tb doctor          # check docker, compose, /dev/fuse, netem, disk, memory
./tb up              # build if needed, start, wait until HEALTH_OK (about 1 min)
./tb status
./tb mount all       # mount CephFS on client1..3 at /mnt/cephfs
./tb exec client1 sh -c 'echo hello > /mnt/cephfs/x'
./tb exec client2 cat /mnt/cephfs/x
./tb umount all
./tb down            # stop; data is kept for the next ./tb up
```

`./tb up` and `./tb wait` finish only when all of these hold:
- `HEALTH_OK`;
- 3/3 OSDs up and in;
- one active and one standby MDS;
- every PG `active+clean`;
- all clients ready.

## Commands

| Command | What it does |
|---|---|
| `doctor` | Check host prerequisites |
| `build` | Build the image for `CEPH_TAG` |
| `up` / `wait` | Start the cluster / wait for it to be healthy |
| `status` | Containers, `ceph -s`, OSD tree, fs status |
| `down` | Stop and remove containers; keep data volumes |
| `destroy [--yes]` | Remove containers **and data** (asks you to type the project name) |
| `reset [--yes]` | Destroy, then bring up a fresh cluster |
| `restart` / `stop` / `start <svc>...` | Per-service lifecycle |
| `ips`, `info` | IP table; Ceph version, libfuse linked by ceph-fuse, kernel |
| `logs <svc> [-f]`, `sh <svc>`, `exec <svc> <cmd>` | Logs, an interactive shell, a one-off command |
| `ceph <args>` | Ceph CLI on the mon, e.g. `./tb ceph osd df` |
| `mount <client\|all> [ceph-fuse args]` / `umount <client\|all>` | Mount or unmount ceph-fuse. For example `./tb mount client2 --fuse_disable_pagecache=true` |
| `timeouts <session_timeout> [session_autoclose]` | Set the fs session timers (minimum 30 s) |
| `fault partition <svc> [scope] [drop\|reject]` | iptables partition between `<svc>` and `scope` = `all` \| `mon` \| `mgr` \| `osd` \| `mds` \| `<service>` |
| `fault netem <svc> <delay_ms> [loss_pct] [scope]` | Delay and/or loss, optionally towards one scope only |
| `fault pause <svc>` / `fault kill <svc>` / `fault stop-daemon <client>` | Freeze a container / kill it / SIGSTOP ceph-fuse only |
| `heal <svc\|all>` | Undo all faults: unpause, start, `iptables -F`, remove netem, SIGCONT |
| `trial [args]` | Run one measurement trial (`harness/run_trial.py --help`) |

Examples:

```bash
./tb fault partition client2 mds       # client2 loses the MDS, keeps OSDs and mon
./tb fault netem client3 200 5 osd     # 200 ms + 5 % loss on client3 → OSDs only
./tb fault kill osd1                   # cluster goes HEALTH_WARN (degraded), I/O continues
./tb fault kill mds-a                  # standby mds-b takes over in ~15–20 s
./tb heal all
./tb trial --name r1 --fault partition --target client2 --scope all \
           --fault-at 15 --fault-dur 45 --tail 45 --session-timeout 30 --disable-pagecache
```

## Trials and checking

```bash
bash tb trial --name f2 --fault none --duration 60 --paths reopen,stat --no-create   # one trial -> runs/<name>-<time>/
python3 harness/props.py runs/<trial> --detail    # P1-P4 verdicts, witnesses, stale windows (writes props.json)
python3 harness/check.py runs/<trial>             # per-path staleness and recovery (writes summary.json)
python3 harness/test_props.py                     # unit tests of the P1-P4 checker
```

`props.py` decides the proposal's properties from the client logs alone. P1 is monotonic reads and read-your-writes, P2 is close-to-open (reopen path), P3 is a read returning at least the newest version whose `write()` returned before it began, and P4 is fsynced data surviving in the final state. mmap staleness is counted as documented exception E3.

**Kernel-client baseline:** `--kernel-clients client3` mounts that client with the kernel client (`harness/kmount.sh`) instead of ceph-fuse. It needs a rootful runtime and the host's `ceph` module (`sudo modprobe ceph`), so it works on v2k's Docker but not with rootless podman.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `CEPH_TAG` | `v19.2.7` | Ceph release. v19.2.x and v20.2.4 link libfuse 2; v18.2.8 links libfuse 3. |
| `TB_PROJECT` | `cephfuse` | Compose project. Containers are named `<project>-<service>-1`. |
| `TB_NET` | `172.30.0` | /24 network prefix for the static IPs |
| `TB_POOL_SIZE` / `TB_POOL_MIN_SIZE` | `3` / `2` | Pool replication, applied at first bootstrap |
| `TB_OSD_BLOCK_SIZE` | 10 GiB | Sparse BlueStore file per OSD |
| `TB_OSD_MEMORY_TARGET` | 1 GiB | Per-OSD memory target. Lower it on small VMs. |
| `TB_STANDBY_REPLAY` | `false` | Standby MDS follows the journal, for faster failover |
| `TB_WAIT_TIMEOUT` | `300` | Seconds `tb wait` waits for health |

Any variable can be overridden from the shell for a single command. For example, run a second, independent cluster next to the first:

```bash
TB_PROJECT=cephtb2 TB_NET=172.31.0 ./tb up
```

## Maintenance recipes

- **Change Ceph version.** Edit `CEPH_TAG`, run `./tb build`, then `./tb reset`. Monitor and OSD data from a newer release cannot be opened by an older one, so a version switch should start fresh. To keep both, use a different `TB_PROJECT`.
- **Change pool size or network.** These apply only at first bootstrap: `./tb reset`.
- **A daemon is stuck.** Run `./tb logs <svc>`, then `./tb restart <svc>`. OSD IDs are pinned (container `osdN` = `osd.N`) and survive restarts.
- **A client mount hangs** (after eviction, say). `./tb umount <client>` force-unmounts and kills ceph-fuse; then `./tb mount <client>`.
- **Clear a blocklist entry after eviction experiments:** `./tb ceph osd blocklist clear`.
- **Debug a client:** `./tb mount client2 --debug_client=20` and read `runs/manual/client2-ceph-fuse.log`.

## Host requirements and notes

- Docker Engine with the compose plugin (or `docker-compose`), and `/dev/fuse` on the host.
- The `sch_netem` and netfilter kernel modules for faults (`./tb doctor` checks them). Python 3 for `tb wait` and the harness.
- Run `./tb` and the harness **inside the Linux VM that runs dockerd**. The harness compares host and container timestamps through the shared kernel clock.
- AppArmor: if FUSE mounts fail, uncomment `security_opt: ["apparmor:unconfined"]` for the clients in `compose.yaml`.
- Rootless podman: put the podman and `DOCKER_HOST` setup in `env.local.sh` (see `env.local.sh.example`). `tb` sources it automatically.
- Resources: about 3–4 GiB RAM, and disk grows with written data (OSD files are sparse).

## Layout

| Path | Content |
|---|---|
| `tb` | Management CLI |
| `.env` | Configuration |
| `compose.yaml` | Services, static IPs, volumes |
| `image/` | Dockerfile and role-based `entrypoint.sh` |
| `harness/` | Measurement harness: `workload.py` (writer and readers), `props.py` (P1-P4 checker) and `test_props.py`, `check.py` (per-path staleness), `run_trial.py` (one trial), `zombie.py` (blocklist-expiry experiment), `aggregate.py`, `mount.sh`, `kmount.sh` (kernel client), `umount.sh`, `tbconfig.py` (reads `.env`) |
| `runs/` | Trial output (git-ignored) |
