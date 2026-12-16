"""The cross-run numbers of the report's Section 5, recomputed from the recorded histories.

Result 1: per reader, the share of stale reopen reads and when it locked in (11 unpatched runs, plus
          the fc-revoke run).
Result 2: per run, when the sole writer was cut off, how long close() kept acknowledging afterwards,
          and how many acknowledged versions the file lost.
Result 3: per run, when the partition healed relative to the blocklist expiry, and whether client1's
          fsynced version survived.

Usage: python3 experiments/analysis/across_runs.py
"""
import bisect, glob, gzip, json, os, statistics

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEW = os.path.join(REPO, "checker", "evidence", "2026-12-15")
FIX = os.path.join(REPO, "checker", "evidence", "2026-11-29")


def load(path):
    rows = [json.loads(l) for l in gzip.open(path, "rt")]
    origin = rows[0]["origin"]
    return rows, (lambda ns: (ns - origin) / 1e9)


def events(name):
    p = os.path.join(NEW, name + "-events.jsonl")
    return {e["ev"]: e for e in map(json.loads, open(p))} if os.path.exists(p) else {}


def name_of(path):
    return os.path.basename(path)[:-len(".jsonl.gz")]


# ---------------- Result 1
def readers(path):
    """Per reader: ages of its reopen reads (seconds since a newer version was closed; 0 if current)
    and its lock-in time (start of a stale stretch that lasts to the end of the run)."""
    rows, t = load(path)
    closes = {w["v"]: t(w["close"]) for w in rows if w["type"] == "write" and w["ok"]}
    out = {}
    for r in sorted((r for r in rows if r["type"] == "read" and r["path"] == "reopen" and r["kind"] == "ok"),
                    key=lambda r: r["inv"]):
        x, nxt = t(r["inv"]), closes.get(r["v"] + 1)
        out.setdefault(r["client"], []).append((x, x - nxt if nxt is not None and nxt < x else 0.0))
    res = []
    for client, reads in out.items():
        lock = None
        for x, age in reversed(reads):
            if age <= 0:
                break
            lock = x - age
        res.append((client, [a for _, a in reads], lock if reads[-1][1] > 5 else None))
    return res


def result1():
    print("== Result 1: stale lock-in without faults (reopen reads)")
    unpatched = sorted(glob.glob(os.path.join(NEW, "s3-f2-*.jsonl.gz")) + glob.glob(os.path.join(NEW, "e1-*.jsonl.gz")))
    ages, locks, n = [], [], 0
    for f in unpatched:
        for client, a, lock in readers(f):
            n += 1
            ages += a
            if lock is not None:
                locks.append(lock)
            stale = sum(1 for x in a if x > 0)
            print(f"  {name_of(f):36s} {client}: {stale / len(a):6.1%} stale, locked in at "
                  + (f"{lock:.1f} s" if lock is not None else "never"))
    print(f"  v19.2.7: {len(locks)} of {n} readers locked in (median {statistics.median(locks):.1f} s, last {max(locks):.1f} s); "
          f"{sum(1 for x in ages if x > 0) / len(ages):.1%} of {len(ages):,} reads stale, "
          f"{sum(1 for x in ages if x > 3) / len(ages):.1%} by more than 3 s")
    fixed = os.path.join(FIX, "sc-01-baseline-overwrite-r1-20261129-023314.jsonl.gz")
    a = [x for _, ages_, _ in readers(fixed) for x in ages_]
    print(f"  fc-revoke (one run): {sum(1 for x in a if x == 0) / len(a):.1%} of {len(a):,} reads current, oldest {max(a):.2f} s")


# ---------------- Result 2
def result2():
    print("== Result 2: acknowledged versions lost after eviction")
    for f in sorted(glob.glob(os.path.join(NEW, "s3-f4-*.jsonl.gz")) + glob.glob(os.path.join(NEW, "e2-*.jsonl.gz"))):
        rows, t = load(f)
        ev = events(name_of(f))
        cut = (ev["fault_start"]["t"] - ev["workload_start"]["t"]) / 1e9
        acks = sorted((t(w["close"]), w["v"]) for w in rows if w["type"] == "write" and w["ok"])
        final = next(r for r in rows if r["type"] == "final")["v"]
        after = [x for x, _ in acks if x > cut]
        lost = sum(1 for _, v in acks if v > final)
        window = (after[-1] - cut) if after else 0.0
        print(f"  {name_of(f):30s} cut off at {cut:5.1f} s, close() acknowledged for {window:4.1f} s more, {lost:3d} versions lost")


# ---------------- Result 3
def result3():
    print("== Result 3: does client1's fsynced version survive? (heal relative to the blocklist expiry)")
    for res in sorted(glob.glob(os.path.join(NEW, "*-result.json"))):
        name = os.path.basename(res)[:-len("-result.json")]
        r = json.load(open(res))
        rel = r.get("heal_minus_expiry_s")
        if rel is None:  # older runs: the entry expires blocklist_expire seconds after the eviction was seen
            ev = events(name)
            trial = json.load(open(os.path.join(NEW, name + "-trial.json")))
            rel = (ev["fault_end"]["t"] - ev["evicted"]["t"]) / 1e9 - trial.get("blocklist_expire", 60)
        outcome = "overwritten" if r.get("zombie_overwrite") else "kept"
        hist = glob.glob(os.path.join(NEW, name + ".jsonl.gz")) + glob.glob(os.path.join(FIX, name + ".jsonl.gz"))
        image = json.loads(gzip.open(hist[0], "rt").readline())["meta"].get("ceph_tag", "?") if hist else "v19.2.7"
        print(f"  {name:40s} {image:15s} heal {rel:+6.1f} s from expiry: {outcome} (file ends at v{r.get('v_final')})")


if __name__ == "__main__":
    result1()
    result2()
    result3()
