#!/usr/bin/env python3
"""Build the replay page's data from demo/scenarios/*.json.

    python3 demo/build.py

Each run named in a scenario is checked with fscheck, and demo/data/<scenario>.js gets what the
page draws: every write, every read with fscheck's verdict on it, the harness events, the
readers' stat() calls and the checker's report. The page marks a read stale exactly when fscheck
reports it under P2 or P3; nothing in the page decides staleness on its own.
"""
import bisect
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "checker"))
from fscheck.checks import check  # noqa: E402
from fscheck.cli import fmt_row, header, load  # noqa: E402
from fscheck.model import INF  # noqa: E402

ALL = 10 ** 9     # keep every witness, so every stale read is listed


def secs(h, t):
    return None if t is None or t == INF else round((t - h.origin) / 1e9, 4)


def build_run(spec):
    path = os.path.normpath(os.path.join(HERE, spec["history"]))
    h = load(path)
    res = check(h, max_witnesses=ALL)
    assert len(res["witnesses"].get("P3", [])) == res["counts"]["P3"], "witnesses were truncated"

    stale = {}                              # (client, path, t) -> the version it should have seen
    for prop in ("P2", "P3"):
        for w in res["witnesses"].get(prop, []):
            stale.setdefault((w["client"], w["path"], w["t"]), w["superseded_by"])

    writes = []
    for w in sorted(h.writes, key=lambda w: w.inv):
        acked = w.close if w.close is not None else w.res
        writes.append([w.v, secs(h, w.inv), secs(h, acked) if w.ok else None, w.client])

    paths = spec.get("paths", ["reopen"])
    readers = {}
    for r in sorted(h.reads, key=lambda r: r.inv):
        if r.path not in paths:
            continue
        need = stale.get((r.client, r.path, h.rel(r.inv)))
        readers.setdefault(r.client, []).append(
            [secs(h, r.inv), secs(h, r.res), r.v, 0 if need is None else 1, need])
    for c, reads in readers.items():
        flagged = sum(x[3] for x in reads)
        expect = max(res["per_path"].get("%s/%s" % (c, p), {}).get("n_P3", 0) for p in paths)
        assert flagged >= expect, "%s: %d reads flagged, fscheck counts %d" % (c, flagged, expect)

    extra = {}
    if spec.get("extra"):
        with open(os.path.join(HERE, spec["extra"])) as f:
            extra = json.load(f)

    return {
        "id": spec["id"], "label": spec["label"], "note": spec["note"], "bug": spec.get("bug", False),
        "flow": spec.get("flow", {}), "flow_source": spec.get("flow_source", ""),
        "anchors": anchors(writes, readers),
        "writes": writes, "readers": readers,
        "stat": extra.get("stat", {}), "events": extra.get("events", []), "trial": extra.get("trial", {}),
        "end": max([x[1] for rs in readers.values() for x in rs if x[1] is not None] +
                   [w[2] for w in writes if w[2] is not None]),
        "report": {
            "verdict": res["verdict"], "violated": res["violated"],
            "counts": {"P1": res["counts"]["P1"], "P2": res["counts"]["P2"], "P3": res["counts"]["P3"],
                       "L": res["L"]["conflicts"], "lost-acked": res["P4"].get("lost_acked", 0)},
            "reads": res["reads"], "per_path": res["per_path"],
            "windows": [w for w in res["windows"] if w["path"] in paths],
            "final": res["P4"].get("final"),
            "command": "python3 -m fscheck check " + os.path.relpath(path, os.path.join(REPO, "checker")),
            "output": [header(), fmt_row(res)],
        },
    }


def anchors(writes, readers):
    """Where the timeline's rows sit, on the first reader to go stale: the writer's open() and
    close() of the version it got stuck on (stuck_open, stuck_close), the read that filled its
    cache with that version (fill, fill_res), the writer's open() and close() of the version that
    superseded it (need_open = revoke, need_close), and the first stale read (first_stale)."""
    firsts = sorted((next((x for x in rs if x[3]), None), c) for c, rs in readers.items())
    firsts = [(x, c) for x, c in firsts if x is not None]
    if not firsts:
        return {}
    first, c = min(firsts)
    stuck, need = first[2], first[4]
    fill = next(x for x in readers[c] if x[2] == stuck)
    a = {"client": c, "stuck": stuck, "need": need, "fill": fill[0], "fill_res": fill[1],
         "first_stale": first[0], "final": max(w[0] for w in writes if w[2] is not None)}
    by_v = {w[0]: w for w in writes}
    for name, v in (("stuck", stuck), ("need", need)):
        if v in by_v:
            a[name + "_open"], a[name + "_close"] = by_v[v][1], by_v[v][2]
    if "need_open" in a:
        a["revoke"] = a["need_open"]
    else:                                   # no write of that version: take the next one to start
        starts = [w[1] for w in writes]
        a["revoke"] = starts[min(bisect.bisect(starts, fill[0]), len(starts) - 1)]
    return a


def main():
    out = os.path.join(HERE, "data")
    os.makedirs(out, exist_ok=True)
    for p in sorted(glob.glob(os.path.join(HERE, "scenarios", "*.json"))):
        with open(p) as f:
            sc = json.load(f)
        sc["runs"] = [build_run(r) for r in sc["runs"]]
        target = os.path.join(out, sc["id"] + ".js")
        with open(target, "w") as f:
            f.write("// Generated by demo/build.py from demo/scenarios/%s.json. Do not edit.\n" % sc["id"])
            f.write("window.REPLAY = window.REPLAY || {};\n")
            f.write("window.REPLAY[%s] = %s;\n" % (json.dumps(sc["id"]), json.dumps(sc, separators=(",", ":"))))
        for r in sc["runs"]:
            a = r["anchors"]
            print("%s/%s: %d writes, %s; verdict %s %s; anchors %s" % (
                sc["id"], r["id"], len(r["writes"]),
                ", ".join("%s %d reads (%d stale)" % (c, len(rs), sum(x[3] for x in rs)) for c, rs in r["readers"].items()),
                r["report"]["verdict"], ",".join(r["report"]["violated"]), a))
        print("wrote", os.path.relpath(target, REPO), "(%d KB)" % (os.path.getsize(target) // 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
