"""The history model the checker works on (docs/checker/spec.md, docs/checker/format.md).

A history is what clients observed, nothing else. Each object (a file, identified by `key`) is
treated as a register whose written values are unique version numbers. Every operation has an
invocation time and a response time in nanoseconds; a response time of INF means the call
never returned.
"""
import gzip
import json

FORMAT = "fscheck-history/1"
INF = float("inf")

# Read paths. "final" is the read of the final contents by a fresh mount after the run.
PATHS = ("fd", "reopen", "mmap", "final")
# Paths whose incoherence CephFS documents (multi-host mmap is not coherent): checked but
# reported apart from violations.
DOCUMENTED = {"mmap": "multi-host mmap is not coherent (doc/cephfs/posix.rst)"}
# Read kinds that carry no single version.
PHANTOM_KINDS = ("zero", "garbage")
DEFAULT_KEY = "f"


def _open(path, mode="r"):
    """A history file, gzip-compressed if its name ends in .gz."""
    if path.endswith(".gz"):
        return gzip.open(path, mode + "t")
    return open(path, mode)


class HistoryError(ValueError):
    """The input is not a well-formed history. `errors` lists (line, message)."""

    def __init__(self, errors):
        self.errors = errors
        super().__init__("; ".join("line %s: %s" % e for e in errors[:5])
                         + (" (and %d more)" % (len(errors) - 5) if len(errors) > 5 else ""))


class Write:
    """One write of version v to object key: open, write(), optional fsync(), close().

    inv: when the cycle started (conservative invocation); res: when write() returned (INF if
    never); close/fsync: when those returned, or None; end: when the cycle ended, returned or not.
    """
    __slots__ = ("client", "v", "inv", "res", "close", "fsync", "ok", "err", "off", "n", "end", "key")
    FIELDS = __slots__

    def __init__(self, client, v, inv, res=INF, close=None, fsync=None, ok=False, err=None,
                 off=None, n=None, end=INF, key=DEFAULT_KEY):
        self.client, self.v, self.inv, self.res = client, v, inv, res
        self.close, self.fsync, self.ok, self.err = close, fsync, ok, err
        self.off, self.n, self.end, self.key = off, n, end, key

    def as_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}


class Read:
    """One read of object key. v is the version it returned, or None if it returned no single
    version. kind: ok | short | torn:<a>-<b> | zero | garbage. In append mode v is the number of
    complete versions in the prefix it returned."""
    __slots__ = ("client", "path", "inv", "res", "v", "kind", "err", "extra", "key")
    FIELDS = __slots__

    def __init__(self, client, path, inv, res, v=None, kind="ok", err=None, extra=None, key=DEFAULT_KEY):
        self.client, self.path, self.inv, self.res = client, path, inv, res
        self.v, self.kind, self.err, self.extra, self.key = v, kind, err, extra or {}, key

    def as_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}


class History:
    def __init__(self, writes=None, reads=None, final=None, evictions=None, initial=0, origin=0,
                 mode="overwrite", name="", meta=None):
        self.writes = writes if writes is not None else []
        self.reads = reads if reads is not None else []
        # final: key -> Read of the final state (a single Read is accepted for one object)
        if isinstance(final, Read):
            final = {final.key: final}
        self.final = final or {}
        self.evictions = evictions or {}   # client -> time it was evicted
        self.initial = initial              # value of every object before its first write
        self.origin = origin                # reference time for reports (workload start)
        self.mode = mode                    # overwrite | append
        self.name = name
        self.meta = meta or {}

    def keys(self):
        return sorted({w.key for w in self.writes} | {r.key for r in self.reads} | set(self.final))

    def for_key(self, k):
        return self.split().get(k) or History(evictions=self.evictions, initial=self.initial,
                                              origin=self.origin, mode=self.mode, name=self.name, meta=self.meta)

    def split(self):
        """One History per object, in a single pass."""
        parts = {}

        def part(k):
            if k not in parts:
                parts[k] = History(evictions=self.evictions, initial=self.initial, origin=self.origin,
                                   mode=self.mode, name=self.name, meta=self.meta)
            return parts[k]
        for w in self.writes:
            part(w.key).writes.append(w)
        for r in self.reads:
            part(r.key).reads.append(r)
        for k, r in self.final.items():
            part(k).final[k] = r
        return parts

    def final_read(self):
        """The final-state read when the history has one object (else None)."""
        return next(iter(self.final.values())) if len(self.final) == 1 else None

    def rel(self, t):
        """Seconds since origin, for reports."""
        if t is None or t == INF:
            return None
        return round((t - self.origin) / 1e9, 3)

    def validate(self):
        """Raise HistoryError if the history breaks the model's assumptions."""
        errs = []
        seen = {}
        for i, w in enumerate(self.writes):
            if not isinstance(w.v, int) or isinstance(w.v, bool):
                errs.append(("write %d" % i, "version must be an integer, got %r" % (w.v,)))
            if w.res != INF and w.res < w.inv:
                errs.append(("write %d" % i, "responds before it is invoked (v=%r)" % (w.v,)))
            k = (w.key, w.v)
            if k in seen:
                errs.append(("write %d" % i, "version %r of %r written twice: versions must be unique" % (w.v, w.key)))
            seen[k] = i
        for i, r in enumerate(self.reads):
            if r.res < r.inv:
                errs.append(("read %d" % i, "responds before it is invoked"))
            if r.path not in PATHS:
                errs.append(("read %d" % i, "unknown path %r (one of %s)" % (r.path, ", ".join(PATHS))))
        if errs:
            raise HistoryError(errs)
        return self

    # ---- normalized JSON lines format (docs/checker/format.md) -------------------------
    def dump(self, path):
        with _open(path, "w") as f:
            f.write(json.dumps({"type": "history", "format": FORMAT, "name": self.name, "mode": self.mode,
                                "initial": self.initial, "origin": self.origin, "meta": self.meta}) + "\n")
            for w in self.writes:
                f.write(json.dumps(dict(type="write", **_enc(w.as_dict()))) + "\n")
            for r in self.reads:
                f.write(json.dumps(dict(type="read", **_enc(r.as_dict()))) + "\n")
            for r in self.final.values():
                f.write(json.dumps(dict(type="final", **_enc(r.as_dict()))) + "\n")
            for c, t in self.evictions.items():
                f.write(json.dumps({"type": "evict", "client": c, "t": t}) + "\n")

    @classmethod
    def load(cls, path):
        """Load a normalized history; malformed records raise HistoryError with line numbers."""
        h = cls()
        errs = []
        with _open(path) as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    d = _dec(json.loads(line))
                    t = d.pop("type")
                    if t == "history":
                        fmt = d.get("format", FORMAT)
                        if fmt != FORMAT:
                            errs.append((n, "unsupported format %r (this checker reads %s)" % (fmt, FORMAT)))
                        h.name, h.mode = d.get("name", ""), d.get("mode", "overwrite")
                        h.initial, h.origin, h.meta = d.get("initial", 0), d.get("origin", 0), d.get("meta") or {}
                    elif t in ("write", "read", "final"):
                        o = Write(**d) if t == "write" else Read(**d)
                        if not isinstance(o.inv, (int, float)) or not isinstance(o.res, (int, float)):
                            errs.append((n, "inv and res must be numbers (ns)"))
                            continue
                        if o.res != INF and o.res < o.inv:
                            errs.append((n, "responds before it is invoked"))
                        if t == "write":
                            h.writes.append(o)
                        elif t == "read":
                            h.reads.append(o)
                        else:
                            h.final[o.key] = o
                    elif t == "evict":
                        h.evictions[d["client"]] = d["t"]
                    else:
                        errs.append((n, "unknown record type %r" % t))
                except (ValueError, KeyError, TypeError) as e:
                    errs.append((n, "%s: %s" % (type(e).__name__, e)))
        if errs:
            raise HistoryError(errs)
        h.reads.sort(key=lambda r: r.inv)
        return h.validate()


def _enc(d):
    return {k: ("inf" if v == INF else v) for k, v in d.items() if v is not None and v != {}}


def _dec(d):
    return {k: (INF if v == "inf" else v) for k, v in d.items()}
