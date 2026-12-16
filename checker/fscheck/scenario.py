"""Declarative test scenarios: run a workload with a fault on the testbed, then check it.

A scenario file (checker/scenarios/*.json) says what to run and what must hold:

  {
    "name": "partition-long",
    "description": "a reader is cut off for longer than session_timeout",
    "harness": "run_trial",                 # or "zombie" (eviction + blocklist expiry)
    "args": {"fault": "partition", "target": "client2", "fault-at": 15, "fault-dur": 45,
             "session-timeout": 30, "writer-mode": "overwrite", "paths": "fd,reopen"},
    "repeat": 2,
    "expect": {"holds": ["P1", "P2", "P3", "L", "P4"], "max_window_s": 1.0, "allow": []}
  }

`expect.holds` are the acceptance criteria: properties that a correct file system keeps in this
scenario. `violates` (optional) lists properties the scenario is meant to break, for scenarios
that reproduce a known bug. `max_window_s` bounds the longest stale stretch. `allow` lists
documented exceptions that do not fail the scenario.

Known bugs and image requirements depend on the image under test (CEPH_TAG, as for `tb`):

  "xfail": [{"images": ["v19.2.7"], "reason": "result 3"}]    expected to fail on these images
  "only_on": ["v19.2.7-fix*", "v19.2.7-all"]                  skipped on other images

  "known": [{"images": ["v19.2.7-all"], "allow": ["P2", "P3"], "reason": "..."}]
                                   violations of these properties are accepted on these images

Image names are shell-style patterns. A scenario that fails on an xfail image is reported as
XFAIL and does not fail the suite. One that passes there is XPASS and does fail it: the bug is
gone, or the scenario no longer reproduces it, and the file must be updated. `known` is
narrower than xfail: only the listed properties may fail, everything else is still enforced, and
the accepted violations are printed with their reason.

  python3 -m fscheck scenario judge scenarios/*.json --runs DIR [--image TAG]

re-judges recorded runs (sc-<name>-r<i>-*) against the current scenario files, for example after
an expectation changed.

  python3 -m fscheck scenario run scenarios/*.json --testbed ../testbed [--dry-run] [--junit FILE]

The testbed is driven through its own scripts; the cluster to use comes from the environment
(TB_PROJECT, TB_NET, CEPH_TAG, as for `tb`). Each run's directory is checked with fscheck.
"""
import fnmatch
import glob
import json
import os
import shlex
import subprocess
import sys
import time

from .checks import check
from .harness import load_run

HARNESS = {"run_trial": "harness/run_trial.py", "zombie": "harness/zombie.py"}
FLAGS = {"disable-pagecache", "fsync", "no-create", "reconnect-stale", "fuse-debug", "writer-hold-open", "record-history",
         "auto-inval-data"}


def load(path):
    with open(path) as f:
        sc = json.load(f)
    for k in ("name", "args", "expect"):
        if k not in sc:
            raise ValueError("%s: scenario needs %r" % (path, k))
    sc.setdefault("harness", "run_trial")
    sc.setdefault("repeat", 1)
    sc.setdefault("xfail", [])
    sc.setdefault("known", [])
    # what the run is judged from: the workload's logs, or ceph-fuse's own record (needs
    # "record-history" in args and a recorder build)
    sc.setdefault("source", "auto")
    if sc["harness"] not in HARNESS:
        raise ValueError("%s: harness must be one of %s" % (path, ", ".join(HARNESS)))
    if sc["source"] not in ("auto", "workload", "recorder"):
        raise ValueError("%s: source must be auto, workload or recorder" % path)
    if sc["source"] == "recorder" and not sc["args"].get("record-history"):
        raise ValueError("%s: source recorder needs \"record-history\": true in args" % path)
    for x in sc["xfail"]:
        if not isinstance(x, dict) or not x.get("images") or not x.get("reason"):
            raise ValueError("%s: each xfail entry needs 'images' and 'reason'" % path)
    for k in sc["known"]:
        if not isinstance(k, dict) or not k.get("images") or not k.get("allow") or not k.get("reason"):
            raise ValueError("%s: each known entry needs 'images', 'allow' and 'reason'" % path)
    return sc


def matches(tag, patterns):
    return any(fnmatch.fnmatchcase(tag, p) for p in patterns)


def known_for(sc, tag):
    """The known-issue entries that apply to this image."""
    return [k for k in sc["known"] if matches(tag, k["images"])]


def xfail_reason(sc, tag):
    """Why the scenario is expected to fail on this image, or None."""
    return next((x["reason"] for x in sc["xfail"] if matches(tag, x["images"])), None)


def command(sc, run_name):
    cmd = [sys.executable, HARNESS[sc["harness"]], "--name", run_name]
    for k, v in sc["args"].items():
        if k in FLAGS:
            if v:
                cmd.append("--" + k)
        else:
            # --key=value: a value may itself start with "-" (e.g. extra ceph-fuse options)
            cmd.append("--%s=%s" % (k, str(v).lower() if isinstance(v, bool) else v))
    return cmd


def judge(res, expect, extra_allow=()):
    """Reasons the run fails the scenario's expectations ([] = it passes)."""
    c = res["counts"]
    allow = set(expect.get("allow", [])) | set(extra_allow)
    why = ["%s violated %d times" % (p, c.get(p, 0)) for p in expect.get("holds", []) if c.get(p) and p not in allow]
    why += ["%s expected to be violated but held" % p for p in expect.get("violates", []) if not c.get(p)]
    lw = res["longest_window"]
    dur = lw["dur_s"] if lw else 0.0
    if "max_window_s" in expect and dur > expect["max_window_s"]:
        why.append("stale window %.1fs > %.1fs" % (dur, expect["max_window_s"]))
    if "min_window_s" in expect and dur < expect["min_window_s"]:
        why.append("stale window %.1fs < %.1fs" % (dur, expect["min_window_s"]))
    if res.get("verdict") == "undecided":
        why.append("undecided: %s" % res.get("why_undecided"))
    return why


def newest_run(runs_dir, prefix, since):
    cands = [d for d in glob.glob(os.path.join(runs_dir, prefix + "-*")) if os.path.isdir(d)
             and os.path.getmtime(d) >= since - 1]
    return max(cands, key=os.path.getmtime) if cands else None


def judge_run(sc, d, tag, eps_ms=0.0, write=True):
    """Check one recorded run (a run directory or a history file) against the scenario on this
    image; returns the result record and prints one line."""
    from .cli import load as load_history
    res = check(load_history(d, sc["source"]), eps_ns=eps_ms * 1e6)
    if write and os.path.isdir(d):
        with open(os.path.join(d, "fscheck.json"), "w") as f:
            json.dump(res, f, indent=1, default=str)
    known = known_for(sc, tag)
    accepted = {p for k in known for p in k["allow"]}
    why = judge(res, sc["expect"], accepted)
    xr = xfail_reason(sc, tag)
    status = ("xfail" if why else "xpass") if xr else ("fail" if why else "pass")
    seen = ["%s %d" % (p, res["counts"][p]) for p in sorted(accepted) if res["counts"].get(p)]
    run_name = os.path.basename(d.rstrip("/"))
    label = {"pass": "ok  ", "fail": "FAIL", "xfail": "xfail", "xpass": "XPASS"}[status]
    detail = "; ".join(why)
    if status == "xfail":
        detail = "expected on %s (%s): %s" % (tag, xr, detail)
    elif status == "xpass":
        detail = "expected to fail on %s (%s) but passed: update the scenario" % (tag, xr)
    if seen:
        detail += ("; " if detail else "") + "known on %s: %s (%s)" % (
            tag, ", ".join(seen), "; ".join(k["reason"] for k in known))
    print("%s %s (%s)%s" % (label, sc["name"], run_name, ": " + detail if detail else ""), flush=True)
    return {"scenario": sc["name"], "run": run_name, "status": status, "why": why, "xfail_reason": xr,
            "known": seen, "counts": res["counts"], "longest_window": res["longest_window"]}


def summarize(results, junit_path=None):
    n = {s: sum(r["status"] == s for r in results) for s in ("pass", "fail", "xfail", "xpass", "skip")}
    print("%(pass)d passed, %(fail)d failed, %(xfail)d expected failures, %(xpass)d unexpected passes, "
          "%(skip)d skipped" % n, flush=True)
    if junit_path:
        from xml.sax.saxutils import escape, quoteattr
        lines = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<testsuite name="fscheck-scenarios" tests="%d" failures="%d" skipped="%d">'
                 % (len(results), n["fail"] + n["xpass"], n["xfail"] + n["skip"])]
        for r in results:
            head = '<testcase classname=%s name=%s' % (quoteattr(r["scenario"]), quoteattr(r["run"]))
            if r["status"] == "pass":
                lines.append(head + "/>")
            elif r["status"] in ("xfail", "skip"):
                msg = ("expected failure: %s" % r["xfail_reason"]) if r["status"] == "xfail" else r["why"][0]
                lines.append(head + "><skipped message=%s/></testcase>" % quoteattr(msg))
            else:
                msg = "; ".join(r["why"]) or "unexpected pass: %s" % r.get("xfail_reason")
                lines.append(head + "><failure message=%s>%s</failure></testcase>" % (
                    quoteattr(msg), escape(json.dumps(r.get("counts", {})))))
        lines.append("</testsuite>")
        with open(junit_path, "w") as f:
            f.write("\n".join(lines) + "\n")
    return 1 if n["fail"] or n["xpass"] else 0


def skipped(sc, tag):
    if sc.get("only_on") and not matches(tag, sc["only_on"]):
        print("skip %s: needs an image matching %s" % (sc["name"], ", ".join(sc["only_on"])), flush=True)
        return {"scenario": sc["name"], "run": "-", "status": "skip",
                "why": ["needs an image matching %s, not %s" % (", ".join(sc["only_on"]), tag)]}
    return None


def run(paths, testbed, dry_run=False, junit_path=None, eps_ms=0.0):
    testbed = os.path.abspath(testbed)
    runs_dir = os.environ.get("TB_RUNS_DIR") or os.path.join(testbed, "runs")
    if not os.path.isabs(runs_dir):
        runs_dir = os.path.join(testbed, runs_dir)
    tag = os.environ.get("CEPH_TAG", "v19.2.7")
    results = []
    for p in paths:
        sc = load(p)
        sk = skipped(sc, tag)
        if sk:
            results.append(sk)
            continue
        for i in range(sc["repeat"]):
            name = "sc-%s-r%d" % (sc["name"], i + 1)
            cmd = command(sc, name)
            print("$ (cd %s && %s)" % (testbed, " ".join(shlex.quote(x) for x in cmd)), flush=True)
            if dry_run:
                continue
            t0 = time.time()
            rc = subprocess.call(cmd, cwd=testbed)
            d = newest_run(runs_dir, name, t0)
            if rc != 0 or d is None:
                # the harness failed: a testbed problem, whatever the scenario expects of the image
                results.append({"scenario": sc["name"], "run": name, "status": "fail",
                                "why": ["harness exited %d%s" % (rc, "" if d else ", no run directory")]})
                print("FAIL %s: harness exited %d" % (name, rc), flush=True)
                continue
            results.append(judge_run(sc, d, tag, eps_ms))
    if dry_run:
        return 0
    return summarize(results, junit_path)


def recorded_tag(d):
    """The image a recorded run used, if its harness wrote it down."""
    from .cli import load as load_history
    if os.path.isdir(d):
        p = os.path.join(d, "trial.json")
        if os.path.exists(p):
            with open(p) as f:
                return json.load(f).get("ceph_tag")
        return None
    return (load_history(d).meta or {}).get("ceph_tag")


def judge_recorded(paths, runs_dir, tag, junit_path=None, eps_ms=0.0):
    """Judge every recorded run of these scenarios (sc-<name>-r<i>-*, a directory or a
    .jsonl[.gz] history) with the current expectations, without running anything. Each run is
    judged for the image it recorded; `tag` is used for runs that recorded none."""
    results = []
    for p in paths:
        sc = load(p)
        found = sorted(glob.glob(os.path.join(runs_dir, "sc-%s-r*" % sc["name"])))
        found = [d for d in found if os.path.isdir(d) or d.endswith((".jsonl", ".jsonl.gz"))]
        if not found:
            print("none %s: no recorded run in %s" % (sc["name"], runs_dir), flush=True)
        for d in found:
            run_tag = recorded_tag(d) or tag
            sk = skipped(sc, run_tag)      # only_on is a property of the run's image
            results.append(sk or judge_run(sc, d, run_tag, eps_ms, write=False))
    return summarize(results, junit_path)
