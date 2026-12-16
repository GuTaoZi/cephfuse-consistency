"""Figures for Results 1-3: one recorded run each, Ceph v19.2.7 (left) against the fix (right).

Each panel plots versions over time. Dashed lines mark when the writer is cut off and when it
reconnects; a dotted line joins what the file holds at the end to where that version came from.
Usage: python3 experiments/figures/plot_results.py [OUT_DIR]   (writes result1.pdf, result2.pdf, result3.pdf)
Needs matplotlib; uses LaTeX for the text when it is installed.
"""
import bisect, gzip, json, os, shutil, sys
import matplotlib
matplotlib.use("pdf")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.legend_handler import HandlerTuple

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/"
E = ROOT + "checker/evidence/2026-11-29/"
E2 = ROOT + "checker/evidence/2026-12-15/"
OUT = sys.argv[1] if len(sys.argv) > 1 else "."
R3_UNPATCHED, R3_FENCE = "r3-expire-dv1000-20261215-145809", "r3-expire-dv1000-20261215-195823"
os.makedirs(OUT, exist_ok=True)

plt.rcParams.update({
    "text.usetex": shutil.which("latex") is not None,
    "text.latex.preamble": r"\usepackage[type1=true]{libertine}\usepackage[libertine]{newtxmath}",
    "font.family": "serif", "font.size": 7, "axes.labelsize": 7, "axes.titlesize": 7,
    "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5,
    "axes.linewidth": 0.5, "xtick.major.width": 0.5, "ytick.major.width": 0.5,
    "xtick.major.size": 2, "ytick.major.size": 2,
})
INK, RED, BLUE = "0.4", "#c0272d", "#2a6cb0"
CUT = dict(color="0.55", lw=0.7, ls=(0, (4, 2.5)), zorder=1)     # writer cut off / reconnects
EVICT = dict(color="0.15", lw=0.7, ls=(0, (1, 1.5)), zorder=1)   # client2 evicted
W_IN, H_IN = 3.33, 1.1                                          # one column


def load(f):
    L = [json.loads(l) for l in gzip.open(f, "rt")]
    o = L[0]["origin"]
    return L, (lambda ns: (ns - o) / 1e9)


def events(name, t0_ns):
    ev = {e["ev"]: e["t"] for e in map(json.loads, open(E2 + name + "-events.jsonl"))}
    return {k: (v - t0_ns) / 1e9 for k, v in ev.items()}


def acked(L, t, client=None):
    return sorted((t(w["close"]), w["v"]) for w in L if w["type"] == "write" and w["ok"]
                  and (client is None or w["client"] == client))


def steps(pts, start=(0.0, 0)):
    xs, ys = [start[0]], [start[1]]
    for x, v in pts:
        xs += [x, x]; ys += [ys[-1], v]
    return xs, ys


def final_of(L, t):
    f = next(r for r in L if r["type"] == "final")
    return t(f["inv"]), f["v"]


def file_at_end(ax, frm, x, y, good):
    """The version a fresh mount reads at the end, joined to where that version came from."""
    col = BLUE if good else RED
    ax.plot([frm[0], x], [frm[1], y], color=col, lw=0.8, ls=(0, (1, 1.2)), zorder=2)
    ax.scatter([x], [y], marker="o" if good else "X", s=18 if good else 22, color=col, lw=0, zorder=6,
               clip_on=False)


def frame(fix):
    fig, (a, b) = plt.subplots(1, 2, figsize=(W_IN, H_IN), sharey=True, gridspec_kw=dict(wspace=0.1))
    a.set_title("Ceph v19.2.7", pad=3)
    b.set_title("with " + fix, pad=3)
    a.set_ylabel("version")
    for ax in (a, b):
        ax.set_xlabel("time (s)")
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    return fig, a, b


def legend(fig, handles, labels, ncol):
    fig.legend(handles=handles, labels=labels, loc="lower center", ncol=ncol, frameon=False,
               bbox_to_anchor=(0.5, 0.97), handlelength=1.6, handletextpad=0.4, columnspacing=0.9, labelspacing=0.25,
               handler_map={tuple: HandlerTuple(ndivide=None, pad=0.5)})


def save(fig, name):
    fig.savefig(os.path.join(OUT, name), bbox_inches="tight", pad_inches=0.02)
    print("wrote", name)


ACK = Line2D([], [], color=INK, lw=0.9)
END = (Line2D([], [], color=BLUE, marker="o", ms=3.4, lw=0.8, ls=(0, (1, 1.2))),
       Line2D([], [], color=RED, marker="X", ms=3.8, lw=0.8, ls=(0, (1, 1.2))))
CUTL = Line2D([], [], **{k: v for k, v in CUT.items() if k != "zorder"})

# ---------------- Result 1: no fault; versions returned by reopen reads of both readers
fig, *axes = frame("fc-revoke")
for ax, f in zip(axes, [E2 + "s3-f2-reopen-20261111-143541.jsonl.gz",
                        E + "sc-01-baseline-overwrite-r1-20261129-023314.jsonl.gz"]):
    L, t = load(f)
    W = acked(L, t)
    ct = [x for x, _ in W]
    ax.plot(*steps(W), color=INK, lw=0.9, zorder=2)
    fresh, stale = [], []
    for rd in L:
        if rd["type"] == "read" and rd["path"] == "reopen" and rd["kind"] == "ok":
            i = bisect.bisect_left(ct, t(rd["inv"]))
            (stale if i and rd["v"] < W[i - 1][1] else fresh).append((t(rd["inv"]), rd["v"]))
    for pts, col in ((fresh, BLUE), (stale, RED)):
        ax.scatter([x for x, _ in pts], [v for _, v in pts], s=1.0, color=col, lw=0, zorder=3)
    ax.set_xlim(0, 61); ax.set_ylim(0, 310); ax.set_xticks([0, 20, 40, 60]); ax.set_yticks([0, 150, 300])
axes[0].text(59, 34, "readers stay on v17", color=RED, ha="right", va="bottom")
legend(fig, [ACK, Line2D([], [], color=BLUE, marker="o", ls="", ms=2.4),
             Line2D([], [], color=RED, marker="o", ls="", ms=2.4)],
       ["version acknowledged to the writer", "read", "stale read"], 3)
save(fig, "result1.pdf")

# ---------------- Result 2: the sole writer is cut off, evicted, and reconnects
fig, *axes = frame("close-writeback")
for ax, (f, cut, heal) in zip(axes, [(E + "s3-f4-evict-20261111-144842.jsonl.gz", 15.2, 90.34),
                                     (E + "sc-15-evict-sole-writer-closewb-r1-20261129-022437.jsonl.gz", 15.0, 90.0)]):
    L, t = load(f)
    W = acked(L, t)
    fx, fv = final_of(L, t)
    kept = [(x, v) for x, v in W if v <= fv]
    lost = [(x, v) for x, v in W if v > fv]
    for x in (cut, heal):
        ax.axvline(x, **CUT)
    ax.plot(*steps(kept), color=INK, lw=0.9, zorder=3)
    if lost:
        ax.plot(*steps(lost, start=kept[-1]), color=RED, lw=1.2, zorder=3)
        x0 = fx + 5
        ax.plot([x0, x0], [fv, lost[-1][1]], color=RED, lw=0.6, zorder=3, clip_on=False)
        for y in (fv, lost[-1][1]):
            ax.plot([x0 - 1.5, x0 + 1.5], [y, y], color=RED, lw=0.6, clip_on=False)
        ax.text(x0 - 3, (fv + lost[-1][1]) / 2, f"{len(lost)} lost", color=RED, ha="right", va="center", zorder=4,
                bbox=dict(facecolor="white", edgecolor="none", pad=0.6))
    file_at_end(ax, kept[-1], fx, fv, not lost)
    ax.set_xlim(0, 118); ax.set_ylim(0, 160); ax.set_xticks([0, 50, 100]); ax.set_yticks([0, 75, 150])
legend(fig, [ACK, Line2D([], [], color=RED, lw=1.2), END, CUTL],
       ["acknowledged version", "acknowledged, then lost", "file at the end", "cut off / reconnect"], 2)
save(fig, "result2.pdf")

# ---------------- Result 3: client2 cut off with writes queued, evicted, reconnects after expiry
fig, *axes = frame("the fence")
for ax, name in zip(axes, [R3_UNPATCHED, R3_FENCE]):
    L, t = load(E2 + name + ".jsonl.gz")
    ev = events(name, L[0]["origin"])
    cut, heal, evicted = ev["fault_start"], ev["fault_end"], ev["evicted"]
    W = acked(L, t, "client2")
    fx, fv = final_of(L, t)
    big = next(w for w in L if w["type"] == "write" and w["client"] == "client1")
    bx, bv = t(big["fsync"]), big["v"]
    pre = [(x, v) for x, v in W if x <= cut]
    queued = [(x, v) for x, v in W if x > cut]
    good = fv == bv
    for x in (cut, heal):
        ax.axvline(x, **CUT)
    ax.axvline(evicted, **EVICT)
    ax.plot(*steps(pre), color=INK, lw=0.9, zorder=3)
    ax.plot(*steps(queued, start=pre[-1]), color=INK if good else RED, lw=0.9 if good else 1.2, zorder=3)
    ax.scatter([bx], [bv], marker="*", s=30, color=BLUE, lw=0, zorder=5)
    file_at_end(ax, (bx, bv) if good else W[-1], fx, fv, good)
    ax.set_xlim(0, 118); ax.set_ylim(0, 1080); ax.set_xticks([0, 50, 100]); ax.set_yticks([0, 500, 1000])
legend(fig, [Line2D([], [], color=INK, lw=0.9), Line2D([], [], color=RED, lw=1.2),
             Line2D([], [], color=BLUE, marker="*", ls="", ms=4.5), END, CUTL,
             Line2D([], [], **{k: v for k, v in EVICT.items() if k != "zorder"})],
       ["client2's version", "queued writes", "client1's fsync",
        "file at the end", "cut off / reconnect", "client2 evicted"], 3)
save(fig, "result3.pdf")
