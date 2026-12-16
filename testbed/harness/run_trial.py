#!/usr/bin/env python3
"""Run one consistency-measurement trial against the compose testbed (runs on the host).

Run it on the same Linux kernel as the containers (the Docker VM on the laptop), so that
host and container timestamps (CLOCK_REALTIME) are directly comparable.

Example:
  python3 harness/run_trial.py --name r1-part-mds --fault partition --target client2 \
      --scope mds --fault-at 15 --fault-dur 45 --tail 40 --session-timeout 30
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import tbconfig  # noqa: E402  (reads ../.env, shared with ./tb)

PROJECT = tbconfig.PROJECT
IPS = tbconfig.SCOPES
CLIENTS = tbconfig.CLIENTS
MNT = "/mnt/cephfs"


def cname(svc):
    return "%s-%s-1" % (PROJECT, svc)


def sh(args, timeout=60, check=True, quiet=False):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if not quiet:
            print("  ! timeout: %s" % " ".join(args), file=sys.stderr)
        return None
    if check and p.returncode != 0 and not quiet:
        print("  ! %s -> rc=%d %s" % (" ".join(args), p.returncode, p.stderr.strip()[:300]), file=sys.stderr)
    return p


def dexec(svc, cmd, timeout=60, check=True, detach=False, quiet=False):
    args = ["docker", "exec"] + (["-d"] if detach else []) + [cname(svc), "bash", "-c", cmd]
    return sh(args, timeout=timeout, check=check, quiet=quiet)


def ceph(cmd, timeout=30, check=True):
    p = dexec("mon", "ceph " + cmd, timeout=timeout, check=check)
    return p.stdout if p is not None and p.returncode == 0 else None


class Events:
    def __init__(self, path):
        self.f = open(path, "a", buffering=1)
        self.n = 0

    def emit(self, ev, **kw):
        rec = dict(ev=ev, t=time.time_ns(), **kw)
        self.f.write(json.dumps(rec) + "\n")
        return rec


def active_mds():
    out = ceph("fs status cephfs --format json")
    if not out:
        return None
    try:
        for m in json.loads(out).get("mdsmap", []):
            if m.get("state") == "active":
                return m["name"]
    except ValueError:
        pass
    return None


# ------------------------------------------------------------------ faults
def netem_cmd(a, ips):
    spec = []
    if a.delay_ms:
        spec += ["delay", "%dms" % a.delay_ms] + (["%dms" % a.jitter_ms] if a.jitter_ms else [])
    if a.loss_pct:
        spec += ["loss", "%g%%" % a.loss_pct]
    spec = " ".join(spec) or "delay 0ms"
    if ips == IPS["all"]:
        return "tc qdisc add dev eth0 root netem %s" % spec
    cmds = ["tc qdisc add dev eth0 root handle 1: prio",
            "tc qdisc add dev eth0 parent 1:3 handle 30: netem %s" % spec]
    for ip in ips:
        cmds.append("tc filter add dev eth0 parent 1:0 protocol ip prio 1 u32 match ip dst %s flowid 1:3" % ip)
    return " && ".join(cmds)


def inject(a):
    """Apply the fault; return (description, heal_fn)."""
    tgt = a.target
    ips = IPS[a.scope]
    if a.fault == "partition":
        jump = "REJECT --reject-with tcp-reset" if a.partition_mode == "reject" else "DROP"
        rules = []
        for ip in ips:
            if a.partition_mode == "reject":
                rules.append("iptables -A OUTPUT -p tcp -d %s -j %s" % (ip, jump))
                rules.append("iptables -A INPUT -p tcp -s %s -j %s" % (ip, jump))
            else:
                rules.append("iptables -A OUTPUT -d %s -j DROP" % ip)
                rules.append("iptables -A INPUT -s %s -j DROP" % ip)
        dexec(tgt, " && ".join(rules))
        return lambda: dexec(tgt, "iptables -F")
    if a.fault == "netem":
        dexec(tgt, netem_cmd(a, ips))
        return lambda: dexec(tgt, "tc qdisc del dev eth0 root", check=False)
    if a.fault == "pause":
        sh(["docker", "pause", cname(tgt)])
        return lambda: sh(["docker", "unpause", cname(tgt)])
    if a.fault == "stop-daemon":
        dexec(tgt, "pkill -STOP -x ceph-fuse")
        return lambda: dexec(tgt, "pkill -CONT -x ceph-fuse")
    if a.fault == "kill":
        if tgt == "mds-active":
            name = active_mds() or "a"
            tgt = "mds-" + name
        sh(["docker", "kill", cname(tgt)])
        a.target = tgt
        return lambda: sh(["docker", "start", cname(tgt)])
    raise SystemExit("unknown fault " + a.fault)


# ------------------------------------------------------------------ trial steps
def reset(a):
    for c in CLIENTS + tbconfig.OSDS + tbconfig.MDSS:
        st = sh(["docker", "inspect", "-f", "{{.State.Status}}", cname(c)], check=False)
        if st is not None and st.stdout.strip() == "paused":
            sh(["docker", "unpause", cname(c)])
        elif st is not None and st.stdout.strip() in ("exited", "created"):
            sh(["docker", "start", cname(c)])
    for c in CLIENTS:
        dexec(c, "iptables -F; tc qdisc del dev eth0 root 2>/dev/null; bash /harness/umount.sh", check=False, timeout=60)
    ceph("osd blocklist clear", check=False)
    # wait for a healthy active MDS
    for _ in range(90):
        if active_mds():
            break
        time.sleep(2)
    # options that differ per trial
    ceph("fs set cephfs session_timeout %d" % a.session_timeout)
    ceph("fs set cephfs session_autoclose %d" % a.session_autoclose)
    if a.blocklist_expire:
        ceph("config set mon mon_osd_blocklist_default_expire %d" % a.blocklist_expire)
    else:
        ceph("config rm mon mon_osd_blocklist_default_expire", check=False)
    ceph("config set mds mds_session_blocklist_on_timeout %s" % str(a.blocklist_on_timeout).lower())
    ceph("config set mds mds_session_blocklist_on_evict %s" % str(a.blocklist_on_evict).lower())


def fuse_args(a, client):
    args = ["--debug_client=%d" % a.debug_client]
    args.append("--client_oc=%s" % ("true" if a.client_oc else "false"))
    if a.disable_pagecache:
        args.append("--fuse_disable_pagecache=true")
    if a.reconnect_stale:
        args.append("--client_reconnect_stale=true")
    if a.auto_inval_data:
        args += ["-o", "auto_inval_data"]
    if a.fuse_debug:
        args.append("--fuse_debug=true")
    args += shlex.split(a.extra_fuse_args)
    return args


def history_args(a, rdir, name):
    """ceph-fuse's own record of what it served (client_history_file, a patched build), one
    file per mount, when the run records it (--record-history)."""
    if not getattr(a, "record_history", False):
        return []
    return ["--client_history_file=%s/%s-history.jsonl" % (rdir, name),
            "--client_history_block_size=%d" % getattr(a, "history_block", 512)]


def mount_all(a, rdir):
    kernel = set(filter(None, getattr(a, "kernel_clients", "").split(",")))  # zombie.py passes its own args
    for c in CLIENTS:
        if c in kernel:  # baseline: the kernel client instead of ceph-fuse
            cmd = "bash /harness/kmount.sh %s/%s-kernel-mount.log" % (rdir, c)
        else:
            args = fuse_args(a, c) + history_args(a, rdir, c)
            cmd = "bash /harness/mount.sh %s/%s-ceph-fuse.log %s" % (rdir, c, " ".join(shlex.quote(x) for x in args))
        p = dexec(c, cmd, timeout=60)
        if p is None or p.returncode != 0:
            raise SystemExit("mount failed on %s" % c)


def poll_sessions(rdir_host, stop, interval):
    """Record MDS-side session states (open/stale/killing/...) and health over time."""
    f = open(os.path.join(rdir_host, "sessions.jsonl"), "a", buffering=1)
    while not stop.is_set():
        t = time.time_ns()
        out = ceph("tell mds.cephfs:0 session ls --format json", timeout=15, check=False)
        rec = {"t": t, "sessions": []}
        if out:
            try:
                for s in json.loads(out):
                    md = s.get("client_metadata", {})
                    rec["sessions"].append({"id": s.get("id"), "state": s.get("state"),
                                            "host": md.get("hostname"), "caps": s.get("num_caps"),
                                            "inst": s.get("inst")})
            except ValueError:
                rec["err"] = "parse"
        else:
            rec["err"] = "unreachable"
        h = ceph("health detail --format json", timeout=15, check=False)
        if h:
            try:
                rec["health"] = sorted(json.loads(h).get("checks", {}).keys())
            except ValueError:
                pass
        f.write(json.dumps(rec) + "\n")
        stop.wait(interval)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--fault", default="none", choices=["none", "partition", "netem", "pause", "stop-daemon", "kill"])
    ap.add_argument("--target", default="client2", help="client1..3, osd0..2, mds-a, mds-b, mds-active")
    ap.add_argument("--scope", default="all", choices=sorted(IPS), help="peers cut off for partition/netem")
    ap.add_argument("--partition-mode", default="drop", choices=["drop", "reject"])
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--jitter-ms", type=int, default=0)
    ap.add_argument("--loss-pct", type=float, default=0)
    ap.add_argument("--fault-at", type=float, default=15, help="seconds after workload start")
    ap.add_argument("--fault-dur", type=float, default=30)
    ap.add_argument("--tail", type=float, default=30, help="seconds after heal")
    ap.add_argument("--duration", type=float, default=None, help="total workload seconds when --fault none")
    ap.add_argument("--session-timeout", type=int, default=60)
    ap.add_argument("--session-autoclose", type=int, default=300)
    ap.add_argument("--blocklist-expire", type=int, default=0, help="mon_osd_blocklist_default_expire (0=default 1h)")
    ap.add_argument("--blocklist-on-timeout", type=lambda s: s.lower() == "true", default=True)
    ap.add_argument("--blocklist-on-evict", type=lambda s: s.lower() == "true", default=True)
    ap.add_argument("--client-oc", type=lambda s: s.lower() == "true", default=True)
    ap.add_argument("--disable-pagecache", action="store_true")
    ap.add_argument("--auto-inval-data", action="store_true", help="pass -o auto_inval_data (needs a libfuse3 build; libfuse 2.9 in the el9 image rejects it)")
    ap.add_argument("--reconnect-stale", action="store_true")
    ap.add_argument("--fuse-debug", action="store_true")
    ap.add_argument("--debug-client", type=int, default=1)
    ap.add_argument("--extra-fuse-args", default="")
    ap.add_argument("--record-history", action="store_true",
                    help="each ceph-fuse mount records what it served to <client>-history.jsonl (needs the recorder build)")
    ap.add_argument("--history-block", type=int, default=512, help="block size of the recorded digests")
    ap.add_argument("--kernel-clients", default="", help="clients that mount with the kernel client (baseline; rootful runtime + host ceph module)")
    ap.add_argument("--writer", default="client1")
    ap.add_argument("--readers", default="client2,client3")
    ap.add_argument("--writer-interval", type=float, default=0.2)
    ap.add_argument("--reader-interval", type=float, default=0.05)
    ap.add_argument("--fsync", action="store_true")
    ap.add_argument("--writer-mode", default="overwrite", choices=["overwrite", "append"],
                    help="overwrite: each version rewrites the file in place; append: each version is "
                         "appended (buffered) at the end, readers read the whole file and report the "
                         "prefix of complete versions")
    ap.add_argument("--blocks", type=int, default=None,
                    help="512-byte blocks per version (workload default: overwrite 32, append 1)")
    ap.add_argument("--writer-hold-open", action="store_true",
                    help="writer keeps the file open for the whole run (no close per version)")
    ap.add_argument("--toucher", default="", help="client that utime()s the file every --touch-interval "
                    "(setattr: MDS xlocks the filelock; tracker #82875 reproducer)")
    ap.add_argument("--touch-interval", type=float, default=0.1)
    ap.add_argument("--no-create", action="store_true")
    ap.add_argument("--paths", default="fd,reopen,mmap,stat,readdir,lookup")
    ap.add_argument("--verifier", default="client3", help="client remounted at the end to read final state")
    ap.add_argument("--poll", type=float, default=2.0)
    a = ap.parse_args()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    tname = "%s-%s" % (a.name, stamp)
    rdir_host = os.path.join(tbconfig.RUNS, tname)
    rdir = "/runs/" + tname
    os.makedirs(rdir_host)
    meta = dict(vars(a), trial=tname, ceph_tag=tbconfig.CEPH_TAG, project=PROJECT, net=tbconfig.NET,
                kernel=os.uname().release, arch=os.uname().machine)
    json.dump(meta, open(os.path.join(rdir_host, "trial.json"), "w"), indent=1)
    ev = Events(os.path.join(rdir_host, "events.jsonl"))
    print("== trial %s" % tname)

    reset(a)
    mount_all(a, rdir)
    ev.emit("mounted")
    fsdir = "%s/%s" % (MNT, tname)
    wl = "python3 /harness/workload.py"
    mode = "--mode %s%s" % (a.writer_mode, " --blocks %d" % a.blocks if a.blocks else "")
    dexec(a.writer, "%s init --dir %s --log %s/init.jsonl %s" % (wl, fsdir, rdir, mode))
    readers = [r for r in a.readers.split(",") if r]
    # let readers open their fds / mmaps and warm caches on version 0
    for r in readers:
        dexec(r, "%s reader --dir %s --log %s/reader-%s.jsonl --interval %g --paths %s %s" % (
            wl, fsdir, rdir, r, a.reader_interval, a.paths, mode), detach=True)
    time.sleep(2)
    stop = threading.Event()
    poller = threading.Thread(target=poll_sessions, args=(rdir_host, stop, a.poll), daemon=True)
    poller.start()
    ev.emit("workload_start")
    dexec(a.writer, "%s writer --dir %s --log %s/writer.jsonl --interval %g %s %s %s %s" % (
        wl, fsdir, rdir, a.writer_interval, "--fsync" if a.fsync else "",
        "" if a.no_create else "--create", mode, "--hold-open" if a.writer_hold_open else ""), detach=True)
    if a.toucher:
        dexec(a.toucher, "%s toucher --dir %s --log %s/toucher-%s.jsonl --interval %g" % (
            wl, fsdir, rdir, a.toucher, a.touch_interval), detach=True)

    if a.fault == "none":
        time.sleep(a.duration or (a.fault_at + a.fault_dur + a.tail))
    else:
        time.sleep(a.fault_at)
        t_req = time.time_ns()
        heal = inject(a)
        ev.emit("fault_start", id=1, kind=a.fault, target=a.target, scope=a.scope, t_req=t_req)
        print("  fault %s on %s (scope %s) for %gs" % (a.fault, a.target, a.scope, a.fault_dur))
        time.sleep(a.fault_dur)
        t_req = time.time_ns()
        heal()
        ev.emit("fault_end", id=1, t_req=t_req)
        print("  healed; tail %gs" % a.tail)
        time.sleep(a.tail)

    ev.emit("workload_stop")
    procs = set([a.writer] + readers + ([a.toucher] if a.toucher else []))
    for c in procs:
        dexec(c, "pkill -TERM -f /harness/workload.py", check=False, timeout=20)
    time.sleep(2)
    for c in procs:
        dexec(c, "pkill -KILL -f /harness/workload.py", check=False, timeout=20)
    stop.set()

    # final state through a fresh mount (no cached state)
    v = a.verifier
    dexec(v, "bash /harness/umount.sh", check=False)
    dexec(v, "bash /harness/mount.sh %s/%s-verify-ceph-fuse.log %s" % (rdir, v, " ".join(history_args(a, rdir, v + "-verify"))),
          check=False, timeout=90)
    p = dexec(v, "timeout 60 %s final --dir %s --log /dev/null %s" % (wl, fsdir, mode), check=False, timeout=90)
    if p is not None and p.returncode == 0 and p.stdout.strip():
        open(os.path.join(rdir_host, "final.json"), "w").write(p.stdout.strip().splitlines()[-1])
    for cmd, fn in (("osd blocklist ls", "blocklist.txt"), ("health detail", "health.txt"),
                    ("fs status cephfs", "fs_status.txt")):
        out = ceph(cmd, check=False) or ""
        open(os.path.join(rdir_host, fn), "w").write(out)
    for m in ("mds-a", "mds-b"):
        lp = sh(["docker", "logs", "--since", "%ds" % int(time.time() - meta_start(rdir_host) + 5), cname(m)],
                check=False, quiet=True)
        if lp is not None:
            open(os.path.join(rdir_host, "%s.log" % m), "w").write(lp.stdout + lp.stderr)
    subprocess.run([sys.executable, os.path.join(HERE, "check.py"), rdir_host])
    print("== results in %s" % rdir_host)


def meta_start(rdir_host):
    with open(os.path.join(rdir_host, "events.jsonl")) as f:
        return json.loads(f.readline())["t"] / 1e9


if __name__ == "__main__":
    main()
