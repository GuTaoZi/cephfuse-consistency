"""fscheck: check client histories against the properties in docs/checker/spec.md.

  python3 -m fscheck check RUN_DIR [RUN_DIR ...]        one line per run, writes RUN_DIR/fscheck.json
  python3 -m fscheck check RUN_DIR --detail             plus witnesses and stale windows
  python3 -m fscheck check HISTORY.jsonl                a history in the normalized format
  python3 -m fscheck export RUN_DIR OUT.jsonl           convert a run to the normalized format
  python3 -m fscheck expect MANIFEST.json               regression: runs and the verdicts they must give
  python3 -m fscheck watch LOG_DIR --eps-ms 5           keep checking live logs (a canary on a real cluster)
  python3 -m fscheck scenario judge scenarios/*.json --runs DIR --image TAG
                                                        re-judge recorded scenario runs
  python3 -m fscheck compare --base R1 R2 --fix R3 R4 --fixes L,F
                                                        A/B: did a fix remove these violations, and break nothing?

  python3 -m fscheck validate FILE_OR_DIR ...            is the input a well-formed history?
  python3 -m fscheck gen OUT.jsonl --ops 100000         a synthetic history (for trials of the checker)

Exit status (check, validate): 0 pass, 1 a property was violated, 2 malformed input,
3 undecided (the input breaks a model assumption, e.g. a version written twice). The worst
status over all inputs is returned. expect: 0 if every run met its expectations, else 1.
compare: 0 if every --fixes property went from violated to holding and none regressed, else 1.
"""
import argparse
import json
import os
import sys

from .checks import check
from .harness import load_run
from .model import History

COLS = ("P1", "P2", "P3", "L", "F", "P4", "P4-ack", "torn", "phantom", "unknown-version")
SHORT = {"phantom": "phS", "unknown-version": "unk", "P4-ack": "P4a"}


SOURCES = ("auto", "workload", "recorder")


def load(path, source="auto"):
    """A history file, or a run directory read from the workload's logs or from the Ceph
    client's own record (*-history.jsonl, see fscheck/trace.py). "auto": the workload's logs
    when the directory has them, else the client's record."""
    if os.path.isfile(path):
        return History.load(path)
    from .trace import load_traces, trace_files
    has_workload = any(f.startswith("writer") and f.endswith(".jsonl") for f in os.listdir(path))
    if source == "recorder" or (source == "auto" and not has_workload and trace_files(path)):
        return load_traces(path)
    return load_run(path)


def fmt_row(res):
    c = res["counts"]
    lw = res["longest_window"]
    cells = ["%-34s" % res["trial"][:34], "%6d" % res["reads"]]
    cells += ["%5d" % c.get(k, 0) for k in COLS]
    cells.append("%5d" % sum(res["documented"].values()))
    cells.append("%9s" % (("%.1fs%s" % (lw["dur_s"], "+" if lw["censored"] else "")) if lw else "-"))
    return " ".join(cells)


def header():
    return " ".join(["%-34s" % "run", "%6s" % "reads"] + ["%5s" % SHORT.get(k, k) for k in COLS]
                    + ["%5s" % "doc", "%9s" % "longest"])


EXIT = {"pass": 0, "fail": 1, "input": 2, "undecided": 3}
JUNIT_PROPS = ("P1", "P2", "P3", "L", "F", "P4", "P4-ack", "torn", "phantom", "unknown-version")


def junit(results, path):
    """Write a JUnit XML report: one test suite per run, one test case per property."""
    from xml.sax.saxutils import escape, quoteattr
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<testsuites>"]
    for res in results:
        if "error" in res:
            out.append('<testsuite name=%s tests="1" failures="0" errors="1"><testcase name="load">'
                       '<error message=%s/></testcase></testsuite>' % (quoteattr(res["trial"]), quoteattr(res["error"])))
            continue
        cases = []
        fails = 0
        for p in JUNIT_PROPS:
            n = res["counts"].get(p, 0)
            if p == "F" and not res["F"].get("applies"):
                cases.append('<testcase name="F" classname=%s><skipped message="no eviction in this run"/></testcase>'
                             % quoteattr(res["trial"]))
                continue
            if n and p not in res.get("allowed", []):
                fails += 1
                wit = res["witnesses"].get(p) or res.get(p, {}).get("witnesses") or []
                cases.append('<testcase name=%s classname=%s><failure message=%s>%s</failure></testcase>' % (
                    quoteattr(p), quoteattr(res["trial"]), quoteattr("%d violation(s)" % n),
                    escape(json.dumps(wit[:3], default=str))))
            else:
                cases.append('<testcase name=%s classname=%s/>' % (quoteattr(p), quoteattr(res["trial"])))
        out.append('<testsuite name=%s tests="%d" failures="%d">' % (quoteattr(res["trial"]), len(cases), fails))
        out += cases
        out.append("</testsuite>")
    out.append("</testsuites>")
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")


def cmd_check(a):
    from .model import HistoryError
    if not a.quiet:
        print(header())
    worst = 0
    results = []
    for p in a.paths:
        try:
            h = load(p, a.source)
        except (HistoryError, OSError, ValueError) as e:
            print("%-34s INPUT ERROR: %s" % (os.path.basename(p.rstrip("/"))[:34], e), file=sys.stderr)
            results.append({"trial": os.path.basename(p.rstrip("/")), "error": str(e), "verdict": "input"})
            worst = max(worst, EXIT["input"])
            continue
        res = check(h, eps_ns=a.eps_ms * 1e6, max_witnesses=a.witnesses)
        res["allowed"] = sorted(set(res["violated"]) & set(a.allow))
        if res["verdict"] == "fail" and not set(res["violated"]) - set(a.allow):
            res["verdict"] = "pass"          # every violation is on the allow list
        results.append(res)
        if os.path.isdir(p) and not a.no_write:
            with open(os.path.join(p, "fscheck.json"), "w") as f:
                json.dump(res, f, indent=1, default=str)
        if not a.quiet:
            print(fmt_row(res))
        worst = max(worst, EXIT[res["verdict"]])
        if a.detail:
            for k, ws in res["witnesses"].items():
                print("    %-16s %s" % (k, json.dumps(ws[0], default=str)))
            for k in ("L", "F"):
                for w in res[k].get("witnesses", [])[:1]:
                    print("    %-16s %s" % (k, json.dumps(w, default=str)))
            p4 = res["P4"]
            if p4.get("lost_acked"):
                print("    lost acknowledged writes: %(lost_acked)d %(lost_range)s, error seen after: %(error_seen_after)s" % p4)
            for w in res["windows"][:5]:
                print("    window %-8s %-7s start %7.1fs  %6.1fs%s" % (
                    w["client"], w["path"], w["start"], w["dur_s"], " (censored)" if w["censored"] else ""))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(results, f, indent=1, default=str)
    if a.junit:
        junit(results, a.junit)
    return worst


def cmd_export(a):
    load(a.run, a.source).dump(a.out)
    return 0


def cmd_validate(a):
    from .model import HistoryError
    worst = 0
    for p in a.paths:
        try:
            h = load(p).validate()
            print("ok      %s: %d objects, %d writes, %d reads" % (p, len(h.keys()), len(h.writes), len(h.reads)))
        except (HistoryError, OSError, ValueError) as e:
            worst = EXIT["input"]
            print("INVALID %s" % p)
            for line, msg in getattr(e, "errors", [("-", str(e))]):
                print("        line %s: %s" % (line, msg))
    return worst


def cmd_gen(a):
    from . import gen
    h = gen.linearizable(seed=a.seed, objects=a.objects, clients=a.clients, ops=a.ops,
                         single_writer=not a.multi_writer, pending_frac=a.pending)
    planted = gen.inject(h, seed=a.seed, stale=a.stale, phantom=a.phantom, lost=a.lost)
    h.dump(a.out)
    print("wrote %s: %d writes, %d reads, planted %s" % (a.out, len(h.writes), len(h.reads), planted))
    return 0


def cmd_expect(a):
    """Check a regression manifest (see checker/regression.json for the format)."""
    import glob
    with open(a.manifest) as f:
        man = json.load(f)
    here = os.path.dirname(os.path.abspath(a.manifest))
    bases = [b for b in os.environ.get("FSCHECK_RUNS", "").split(":") if b]
    bases += [os.path.normpath(os.path.join(here, b)) for b in man.get("bases", [])]
    fails = checked = 0
    missing = []
    for e in man["cases"]:
        paths = sorted({p for b in bases for p in glob.glob(os.path.join(b, e["runs"]))
                        if os.path.isdir(p) or p.endswith((".jsonl", ".jsonl.gz"))})
        if not paths:
            missing.append(e["runs"])
            continue
        for p in paths:
            h = load(p)
            if e.get("clients"):
                h.reads = [r for r in h.reads if r.client in e["clients"]]
            res = check(h, eps_ns=a.eps_ms * 1e6)
            c, lw = res["counts"], res["longest_window"]
            dur = lw["dur_s"] if lw else 0.0
            why = []
            why += ["%s not violated" % q for q in e.get("violates", []) if not c.get(q)]
            why += ["%s violated %d times" % (q, c[q]) for q in e.get("holds", []) if c.get(q)]
            if "max_window_s" in e and dur > e["max_window_s"]:
                why.append("stale window %.1fs > %.1fs" % (dur, e["max_window_s"]))
            if "min_window_s" in e and dur < e["min_window_s"]:
                why.append("stale window %.1fs < %.1fs" % (dur, e["min_window_s"]))
            checked += 1
            fails += bool(why)
            print("%s %-22s %-38s %s" % ("ok  " if not why else "FAIL", e["case"][:22], res["trial"][:38], "; ".join(why)))
    for m in missing:
        print("SKIP %s (no such run on this machine)" % m)
    print("%d runs checked, %d failed, %d case patterns not found" % (checked, fails, len(missing)))
    return 1 if fails else 0


def cmd_watch(a):
    """Re-check a directory of live workload logs and print each new violation once.

    Every pass keeps all writes but only reads from the last --window seconds: dropping reads
    from a linearizable history keeps it linearizable, so the window never invents a violation.
    """
    import time
    seen = set()
    while True:
        h = load_run(a.dir)
        now = max([r.res for r in h.reads] + [0])
        h.reads = [r for r in h.reads if r.inv >= now - a.window * 1e9]
        h.final = {}
        res = check(h, eps_ns=a.eps_ms * 1e6, max_witnesses=50)
        new = []
        for prop, ws in res["witnesses"].items():
            for w in ws:
                key = (prop, json.dumps(w, sort_keys=True, default=str))
                if key not in seen:
                    seen.add(key)
                    new.append((prop, w))
        for k in ("L", "F"):
            for w in res[k].get("witnesses", []):
                key = (k, json.dumps(w, sort_keys=True, default=str))
                if key not in seen:
                    seen.add(key)
                    new.append((k, w))
        stamp = time.strftime("%H:%M:%S")
        if new:
            for prop, w in new:
                print("%s VIOLATION %-14s %s" % (stamp, prop, json.dumps(w, default=str)), flush=True)
        elif a.verbose:
            print("%s ok: %d reads in the last %ds, %d writes" % (stamp, len(h.reads), a.window, len(h.writes)), flush=True)
        if a.once:
            return 1 if res["violated"] else 0
        time.sleep(a.every)


RUN_LEVEL = ("L", "F", "P4", "P4-ack", "lost-acked")     # judged per run; the other counts are per read


def compare(base, fix, eps_ns=0.0, source="auto"):
    """A/B verdict per property for runs before a fix (base) and after it (fix).

    Read-level properties are compared as rates per read. When the fixed runs show none, the
    95% upper bound on their rate is 3/reads (the rule of three), so "fixed" is a statement
    about how many reads were observed, not a proof. Run-level properties count runs.
    """
    def side(paths):
        s = {"runs": 0, "reads": 0, "count": {}, "runs_violating": {}, "window_s": 0.0, "trials": []}
        for p in paths:
            res = check(load(p, source), eps_ns=eps_ns, max_witnesses=0)
            s["runs"] += 1
            s["reads"] += res["reads"]
            s["trials"].append(res["trial"])
            for k, n in res["counts"].items():
                if n:
                    s["count"][k] = s["count"].get(k, 0) + n
                    s["runs_violating"][k] = s["runs_violating"].get(k, 0) + 1
            lw = res["longest_window"]
            s["window_s"] = max(s["window_s"], lw["dur_s"] if lw else 0.0)
        return s

    b, f = side(base), side(fix)
    rows = []
    for k in sorted(set(b["count"]) | set(f["count"])):
        if k in RUN_LEVEL:
            bv, fv = b["runs_violating"].get(k, 0), f["runs_violating"].get(k, 0)
            row = {"property": k, "unit": "runs", "base": [bv, b["runs"]], "fix": [fv, f["runs"]]}
        else:
            bv, fv = b["count"].get(k, 0), f["count"].get(k, 0)
            row = {"property": k, "unit": "reads", "base": [bv, b["reads"]], "fix": [fv, f["reads"]]}
            if fv == 0 and f["reads"]:
                row["fix_rate_upper95"] = 3.0 / f["reads"]
        rate = lambda v: v[0] / v[1] if v[1] else 0.0
        if bv and not fv:
            row["status"] = "fixed"
        elif fv and not bv:
            row["status"] = "regressed"
        elif rate(row["fix"]) < rate(row["base"]):
            row["status"] = "reduced"
        elif rate(row["fix"]) > rate(row["base"]):
            row["status"] = "increased"
        else:
            row["status"] = "same"
        rows.append(row)
    return {"base": b, "fix": f, "properties": rows}


def cmd_compare(a):
    rep = compare(a.base, a.fix, eps_ns=a.eps_ms * 1e6, source=a.source)
    b, f = rep["base"], rep["fix"]
    print("base: %d runs, %d reads, longest stale window %.1fs" % (b["runs"], b["reads"], b["window_s"]))
    print("fix:  %d runs, %d reads, longest stale window %.1fs" % (f["runs"], f["reads"], f["window_s"]))
    pct = lambda v: "%d/%d" % tuple(v) + (" (%.2f%%)" % (100.0 * v[0] / v[1]) if v[1] else "")
    print("%-18s %-24s %-24s %s" % ("property", "base", "fix", "status"))
    for r in rep["properties"]:
        note = " (95%% bound < %.3f%%)" % (100 * r["fix_rate_upper95"]) if "fix_rate_upper95" in r else ""
        print("%-18s %-24s %-24s %s%s" % (r["property"], pct(r["base"]) + " " + r["unit"],
                                           pct(r["fix"]) + " " + r["unit"], r["status"], note))
    # a property that never failed before and fails now is a regression; a higher rate of one
    # that already failed may be noise between runs, and fails only with --strict
    worse = ("regressed", "increased") if a.strict else ("regressed",)
    bad = [r["property"] for r in rep["properties"] if r["status"] in worse and r["property"] not in a.allow]
    st = {r["property"]: r["status"] for r in rep["properties"]}
    unfixed = [p for p in a.fixes if st.get(p) != "fixed"]
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(rep, fh, indent=1)
    for p in unfixed:
        print("NOT FIXED: %s (%s)" % (p, st.get(p, "never violated in the base runs")))
    for p in bad:
        print("REGRESSION: %s" % p)
    return 1 if bad or unfixed else 0


def cmd_scenario(a):
    from . import scenario
    if a.action == "list":
        for p in a.files:
            sc = scenario.load(p)
            print("%-24s x%d  %s" % (sc["name"], sc["repeat"], sc.get("description", "")))
        return 0
    if a.action == "judge":
        if not a.runs:
            raise SystemExit("scenario judge needs --runs DIR")
        return scenario.judge_recorded(a.files, a.runs, a.image or os.environ.get("CEPH_TAG", "v19.2.7"),
                                       junit_path=a.junit, eps_ms=a.eps_ms)
    return scenario.run(a.files, a.testbed, dry_run=a.dry_run, junit_path=a.junit, eps_ms=a.eps_ms)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fscheck", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("paths", nargs="+")
    c.add_argument("--source", choices=SOURCES, default="auto",
                   help="what a run directory is read from: the workload's logs or the Ceph client's own record")
    c.add_argument("--detail", action="store_true")
    c.add_argument("--eps-ms", type=float, default=0.0, help="clock allowance between clients")
    c.add_argument("--witnesses", type=int, default=3)
    c.add_argument("--json", metavar="FILE", help="write the full reports of all runs as JSON")
    c.add_argument("--junit", metavar="FILE", help="write a JUnit XML report (one test case per property)")
    c.add_argument("--allow", default="", type=lambda s: [x for x in s.split(",") if x],
                   help="comma-separated properties whose violations do not fail the run (known issues)")
    c.add_argument("--no-write", action="store_true", help="do not write fscheck.json into run directories")
    c.add_argument("--quiet", action="store_true", help="no table; use the exit status and reports")
    c.set_defaults(fn=cmd_check)
    v = sub.add_parser("validate", help="check that inputs are well-formed histories")
    v.add_argument("paths", nargs="+")
    v.set_defaults(fn=cmd_validate)
    g = sub.add_parser("gen", help="write a synthetic history (linearizable, plus planted anomalies)")
    g.add_argument("out")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--objects", type=int, default=1)
    g.add_argument("--clients", type=int, default=4)
    g.add_argument("--ops", type=int, default=10000)
    g.add_argument("--multi-writer", action="store_true")
    g.add_argument("--pending", type=float, default=0.0, help="fraction of writes that never return")
    g.add_argument("--stale", type=int, default=0)
    g.add_argument("--phantom", type=int, default=0)
    g.add_argument("--lost", type=int, default=0)
    g.set_defaults(fn=cmd_gen)
    s = sub.add_parser("scenario", help="run declarative fault scenarios on the testbed and check them")
    s.add_argument("action", choices=["run", "list", "judge"],
                   help="run: run on the testbed and judge; judge: re-judge recorded runs; list")
    s.add_argument("files", nargs="+")
    s.add_argument("--testbed", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "testbed"))
    s.add_argument("--dry-run", action="store_true", help="print the commands only")
    s.add_argument("--junit", metavar="FILE")
    s.add_argument("--eps-ms", type=float, default=0.0)
    s.add_argument("--runs", metavar="DIR", help="judge: where the recorded runs are")
    s.add_argument("--image", metavar="TAG", help="judge: the image the runs used (default $CEPH_TAG)")
    s.set_defaults(fn=cmd_scenario)
    cp = sub.add_parser("compare", help="A/B: property violations before and after a fix")
    cp.add_argument("--base", nargs="+", required=True, metavar="RUN", help="runs without the fix")
    cp.add_argument("--fix", nargs="+", required=True, metavar="RUN", help="runs with the fix")
    cp.add_argument("--fixes", default="", type=lambda s: [x for x in s.split(",") if x],
                    help="comma-separated properties the fix must take from violated to holding")
    cp.add_argument("--allow", default="", type=lambda s: [x for x in s.split(",") if x],
                    help="properties whose regression is accepted")
    cp.add_argument("--strict", action="store_true", help="a higher violation rate also fails")
    cp.add_argument("--eps-ms", type=float, default=0.0)
    cp.add_argument("--source", choices=SOURCES, default="auto")
    cp.add_argument("--json", metavar="FILE")
    cp.set_defaults(fn=cmd_compare)
    e = sub.add_parser("export")
    e.add_argument("run")
    e.add_argument("out")
    e.add_argument("--source", choices=SOURCES, default="auto")
    e.set_defaults(fn=cmd_export)
    x = sub.add_parser("expect")
    x.add_argument("manifest")
    x.add_argument("--eps-ms", type=float, default=0.0)
    x.set_defaults(fn=cmd_expect)
    wa = sub.add_parser("watch", help="continuously check a directory of live workload logs")
    wa.add_argument("dir")
    wa.add_argument("--every", type=float, default=10.0, help="seconds between passes")
    wa.add_argument("--window", type=float, default=300.0, help="seconds of reads to check per pass")
    wa.add_argument("--eps-ms", type=float, default=0.0, help="clock allowance between hosts")
    wa.add_argument("--once", action="store_true")
    wa.add_argument("--verbose", action="store_true")
    wa.set_defaults(fn=cmd_watch)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
