#!/usr/bin/env python3
"""H3: can an evicted ceph-fuse client's buffered writes land after its blocklist entry expires?

  1. client2 writes buffered versions v=1,2,... (no fsync, sole user of the file -> holds Fb).
  2. client2 is partitioned; it keeps acking writes locally until its caps lease runs out.
  3. Once the MDS has evicted+blocklisted client2, its writer process is killed (dirty data
     stays in ceph-fuse's ObjectCacher / Objecter), and client1 writes v=1000000 with fsync.
  4. --mode expire: wait until the blocklist entry has expired, then heal.
     --mode control: heal while client2 is still blocklisted.
     --heal-after S: heal S seconds after the eviction, whether or not the entry has expired
     (records the heal time relative to the entry's expiry, to sweep across it).
  5. After --settle seconds, read the file through a freshly mounted client3.
     v_final < 1000000  ==> a zombie write overwrote client1's fsynced data (lost durable update).
"""
import argparse
import datetime
import json
import os
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_trial as rt  # noqa: E402

DURABLE_V = 1000000


def blocklisted(ip):
    out = rt.ceph("osd blocklist ls", check=False) or ""
    return any(line.startswith(ip + ":") for line in out.splitlines())


def blocklist_expiry_ns(ip):
    """When the blocklist entry of ip expires (ns since the epoch), or None if there is none."""
    out = rt.ceph("osd blocklist ls", check=False) or ""
    for line in out.splitlines():
        if line.startswith(ip + ":"):
            stamp = line.split()[1]
            return int(datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp() * 1e9)
    return None


def wait_until(pred, timeout, step=2.0):
    t_end = time.time() + timeout
    while time.time() < t_end:
        if pred():
            return True
        time.sleep(step)
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="zombie")
    ap.add_argument("--mode", choices=["expire", "control"], default="expire")
    ap.add_argument("--session-timeout", type=int, default=30)
    ap.add_argument("--session-autoclose", type=int, default=30)
    ap.add_argument("--blocklist-expire", type=int, default=60)
    ap.add_argument("--fault-at", type=float, default=15)
    ap.add_argument("--settle", type=float, default=60)
    ap.add_argument("--debug-client", type=int, default=10)
    ap.add_argument("--client-oc", type=lambda v: v.lower() == "true", default=True)
    ap.add_argument("--fsync", action="store_true", help="client2 fsyncs every write")
    ap.add_argument("--kernel-clients", default="", help="clients mounted with the kernel client (e.g. client2 = kernel zombie writer)")
    ap.add_argument("--record-history", action="store_true",
                    help="each ceph-fuse mount records what it served to <client>-history.jsonl (needs the recorder build)")
    ap.add_argument("--history-block", type=int, default=512)
    ap.add_argument("--heal-after", type=float, default=None,
                    help="heal this many seconds after the eviction (overrides the wait of --mode)")
    ap.add_argument("--durable-version", type=int, default=DURABLE_V,
                    help="the version client1 writes with fsync (must exceed every version client2 writes)")
    x = ap.parse_args()

    a = types.SimpleNamespace(
        session_timeout=x.session_timeout, session_autoclose=x.session_autoclose,
        blocklist_expire=x.blocklist_expire, blocklist_on_timeout=True, blocklist_on_evict=True,
        client_oc=x.client_oc, disable_pagecache=False, reconnect_stale=False, auto_inval_data=False,
        fuse_debug=False, debug_client=x.debug_client, extra_fuse_args="", kernel_clients=x.kernel_clients,
        record_history=x.record_history, history_block=x.history_block)
    tname = "%s-%s%s%s%s%s-%s" % (x.name, x.mode, "" if x.client_oc else "-nooc", "-fsync" if x.fsync else "",
                                  "-k" + x.kernel_clients.replace(",", "+") if x.kernel_clients else "",
                                  ("" if x.heal_after is None else "-h%g" % x.heal_after)
                                  + ("" if x.durable_version == DURABLE_V else "-dv%d" % x.durable_version),
                                  time.strftime("%Y%m%d-%H%M%S"))
    rdir_host = os.path.join(rt.tbconfig.RUNS, tname)
    rdir = "/runs/" + tname
    os.makedirs(rdir_host)
    json.dump(dict(vars(x), trial=tname, ceph_tag=rt.tbconfig.CEPH_TAG, kernel=os.uname().release),
              open(os.path.join(rdir_host, "trial.json"), "w"), indent=1)
    ev = rt.Events(os.path.join(rdir_host, "events.jsonl"))
    ip2 = rt.tbconfig.ip("client2")
    fsdir = "%s/%s" % (rt.MNT, tname)
    wl = "python3 /harness/workload.py"
    print("== %s" % tname)

    rt.reset(a)
    rt.mount_all(a, rdir)
    rt.dexec("client2", "%s init --dir %s --log %s/init.jsonl" % (wl, fsdir, rdir))
    ev.emit("workload_start")
    rt.dexec("client2", "%s writer --dir %s --log %s/writer.jsonl --interval 0.2 %s" % (wl, fsdir, rdir, "--fsync" if x.fsync else ""), detach=True)
    time.sleep(x.fault_at)

    net = "%s.0/24" % rt.tbconfig.NET
    rt.dexec("client2", "iptables -A OUTPUT -d %s -j DROP && iptables -A INPUT -s %s -j DROP" % (net, net))
    ev.emit("fault_start", id=1, kind="partition", target="client2")
    print("  partitioned client2")
    # eviction comes after session_autoclose (300 s by default), so wait at least that long
    if not wait_until(lambda: blocklisted(ip2), max(240, x.session_autoclose + 180)):
        print("  ! client2 was never blocklisted; aborting")
        return
    ev.emit("evicted")
    t_evicted = time.time()
    expiry = blocklist_expiry_ns(ip2)
    print("  client2 evicted + blocklisted after %.0fs" % ((time.time_ns() - ev_time(rdir_host, "fault_start")) / 1e9))
    rt.dexec("client2", "pkill -KILL -f /harness/workload.py", check=False)

    p = rt.dexec("client1", "%s writer --dir %s --log %s/writer-client1.jsonl --fsync --count 1 --start-version %d" % (
        wl, fsdir, rdir, x.durable_version - 1), timeout=120)
    ev.emit("durable_write", ok=(p is not None and p.returncode == 0))
    print("  client1 wrote v=%d with fsync" % x.durable_version)

    if x.heal_after is not None:
        time.sleep(max(0.0, t_evicted + x.heal_after - time.time()))
    elif x.mode == "expire":
        if not wait_until(lambda: not blocklisted(ip2), x.blocklist_expire + 180):
            print("  ! blocklist entry did not expire in time")
        ev.emit("blocklist_expired")
        print("  blocklist entry for client2 expired")
    still = blocklisted(ip2)
    rt.dexec("client2", "iptables -F")
    t_heal = time.time_ns()
    ev.emit("fault_end", id=1, blocklisted=still,
            heal_minus_expiry_s=None if expiry is None else round((t_heal - expiry) / 1e9, 2))
    print("  healed; settling %gs" % x.settle)
    time.sleep(x.settle)

    rt.dexec("client3", "bash /harness/umount.sh", check=False)
    rt.dexec("client3", "bash /harness/mount.sh %s/client3-verify-ceph-fuse.log %s"
             % (rdir, " ".join(rt.history_args(a, rdir, "client3-verify"))), check=False, timeout=90)
    out = rt.dexec("client3", "timeout 60 %s final --dir %s --log /dev/null" % (wl, fsdir), check=False, timeout=90)
    final = json.loads(out.stdout.strip().splitlines()[-1]) if out is not None and out.stdout.strip() else {}
    json.dump(final, open(os.path.join(rdir_host, "final.json"), "w"))
    w2 = [json.loads(l) for l in open(os.path.join(rdir_host, "writer.jsonl")) if '"op":"write"' in l]
    acked = [r["v"] for r in w2 if r.get("ok")]
    res = {"mode": x.mode, "v_final": final.get("v"), "kind": final.get("kind"),
           "client2_last_acked": max(acked) if acked else None,
           "zombie_overwrite": final.get("v") is not None and final.get("v") < x.durable_version, "durable_version": x.durable_version,
           "heal_after": x.heal_after, "blocklisted_at_heal": still,
           "heal_minus_expiry_s": None if expiry is None else round((t_heal - expiry) / 1e9, 2),
           "blocklist_after": rt.ceph("osd blocklist ls", check=False)}
    json.dump(res, open(os.path.join(rdir_host, "result.json"), "w"), indent=1)
    print("  RESULT mode=%s v_final=%s (durable=%d, client2 last acked=%s) zombie_overwrite=%s" % (
        x.mode, res["v_final"], x.durable_version, res["client2_last_acked"], res["zombie_overwrite"]))
    rt.ceph("config rm mon mon_osd_blocklist_default_expire", check=False)


def ev_time(rdir_host, name):
    for line in open(os.path.join(rdir_host, "events.jsonl")):
        e = json.loads(line)
        if e["ev"] == name:
            return e["t"]
    return time.time_ns()


if __name__ == "__main__":
    main()
