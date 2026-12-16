# History format: fscheck-history/1

A history is a JSON-lines file: one JSON object per line. Any recorder can produce it: a test
harness, a canary, a tracing shim, a storage system's own client logs. `fscheck validate FILE`
checks a file against this description. A name ending in `.gz` is read and written
gzip-compressed (`fscheck export RUN_DIR OUT.jsonl.gz`).

## Records

The first line should be a header:

```json
{"type": "history", "format": "fscheck-history/1", "name": "run-42", "mode": "overwrite",
 "initial": 0, "origin": 1794427377294427190, "meta": {"cluster": "prod-eu-1"}}
```

Header fields:
- `mode`: `overwrite` or `append` (append: a read's value is the number of complete versions in
  the prefix it returned).
- `initial`: the value of every object before its first write.
- `origin`: the time that reports measure from.
- `meta`: free-form and copied to the report.

**Write records**, one per write cycle:

```json
{"type": "write", "key": "vol1/a.dat", "client": "hostA", "v": 17,
 "inv": 1794427380000000000, "res": 1794427380002000000,
 "close": 1794427380002100000, "fsync": 1794427380004000000, "ok": true, "end": 1794427380004100000}
```

| Field | Required | Meaning |
|---|---|---|
| `key` | no (default `"f"`) | the object |
| `client` | yes | who wrote |
| `v` | yes | version number; integer, unique per `key` |
| `inv` | yes | when the cycle started, ns |
| `res` | no | when `write()` returned, ns; omitted or `"inf"` if it never returned |
| `close` | no | when `close()` returned, ns |
| `fsync` | no | when `fsync()` returned, ns |
| `ok` | no | the cycle succeeded |
| `err` | no | the error, if any |
| `end` | no | when the cycle ended, ns (used to decide which reads overlapped the write) |
| `off`, `n` | no | append mode: offset and length written |

**Read records:**

```json
{"type": "read", "key": "vol1/a.dat", "client": "hostB", "path": "reopen",
 "inv": 1794427380010000000, "res": 1794427380011000000, "v": 17, "kind": "ok"}
```

| Field | Required | Meaning |
|---|---|---|
| `key` | no | the object |
| `client` | yes | who read |
| `path` | yes | `fd` (descriptor kept open), `reopen` (opened for this read), `mmap`, or `final` |
| `inv`, `res` | yes | ns |
| `v` | no | the version returned; null if the read returned no single version |
| `kind` | no | `ok`, `short`, `torn:<a>-<b>`, `zero` or `garbage` |
| `err` | no | the read failed |
| `extra` | no | free-form; `extra.map.blocks` (`[[first, last, label], ...]`, label `ok`, `Z` or another position) gives the shape of a bad read |

**Final-state read records** use the same fields with `"type": "final"`: the value a fresh
client reads after the run, one per object.

**Eviction records** give the time a client was cut off by the system:

```json
{"type": "evict", "client": "hostA", "t": 1794427425182757516}
```

## Rules

- Times are integers or floats in nanoseconds, from any clock. Across hosts, pass the largest
  clock offset as `--eps-ms`.
- `res` must not be earlier than `inv`.
- Versions must be unique per object. With a duplicate, the verdict is *undecided*.
- Records may come in any order; the checker sorts them.
