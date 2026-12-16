# Bug replay for the talk

`index.html` replays a recorded testbed run of result 1. The largest panel is the swimlane
timeline of the bug (writer, MDS lock, the reader's ceph-fuse, its kernel), one row per step, with
the step at the current moment lit. Next to it: the cluster, whose arrows light up as messages go
by; the versions over time; and what the clients saw. Every stale mark is a read that fscheck
reports under P2 or P3 for that run's history; the page decides nothing on its own.

Open `demo/index.html` in a browser. It needs no server, no cluster and no network (offline, the
fonts fall back to Calibri or Arial). `index.html#result1.unpatched.t3604` opens paused at
3.604 s, for a still on a slide; `index.html#result1.unpatched.walk` starts the walkthrough.

## Presenting (about 60 s)

| Key | Does |
|---|---|
| `Space` | play or pause (from the end, starts again) |
| `→` `←` | next or previous step of the timeline, paused there |
| `Shift`+`→` `←` | one second forward or back |
| `B` | walk through the bug: each step held 4 s, then 0.6 s of the run up to the next; `←` `→` move one step and pause there, `Space` goes on, `B` again stops it |
| `1` to `3` | speed 0.1x, 0.5x, 1x (drag the slider to move faster) |
| `R` / `E` | restart / jump to the end |

A suggested run-through:
1. Press `R`. At 1x the writer cycles every 0.2 s; each open() lights the arrows to the MDS and
   the readers (revoke Fc), each version change lights an OSD-to-reader arrow (a cache miss).
2. Press `B`. The bug's steps are milliseconds apart (the time column shows each gap: +0.9 ms,
   +3.6 ms, ... +1.0 ms; 210 ms in all), so the walkthrough holds each one: v17's open() puts the
   lock in MIX (3.399 s); the reader's read misses the kernel cache and ceph-fuse reads the OSDs
   directly (3.400 s); close() gives Fc back with ceph-fuse's own cache empty (3.403 s); the kernel
   keeps v17 (3.406 s); v18's open() revokes Fc and ceph-fuse acknowledges without invalidating
   (3.604 s, red); the next read is answered from the page cache (3.609 s). Or step by hand with
   `→`, without the walkthrough.
3. Press `E`. The chart shows both readers flat at v17 while the writer reaches v293, and the log
   ends with the `fscheck check` command and its output.
4. Click "Patched build" for scenario 01 with fc-revoke: stale windows stay under 0.21 s.

## What is data and what is explanation

- **From the run:** every write and when its `open()` started and `close()` returned, every read
  and the version it returned, fscheck's verdict on each read and its report. The timeline's rows
  and the arrows' timing come from these calls. The page follows client2, the first reader to go
  stale; client3 goes stale at the same moment.
- **"Newest version written"** is the newest version whose `close()` had returned. The run did
  not poll the OSDs.
- **The lock states and cap messages** (MIX, SYNC, EXCL; revoke, acknowledge, no invalidate) come
  from the debug-logged trial `q4-d20-20261111-215341`. There a reader got stuck exactly when its
  first read after the last invalidation was a direct OSD read (29 of 29 readers). The replayed
  run was not debug-logged; the page says so under the timeline.
- **client2's two caches** follow from the same rule: each revoke empties the ObjectCacher and
  drops the kernel's pages, and the next read refills both. The read that cached v17 went from the
  OSDs straight to the kernel, so the ObjectCacher is empty from then on, and from the next revoke
  the kernel keeps its pages. (A read inside the writer's open window is not enough on its own:
  client2 made one at 0.124 s and did not get stuck.)
- **The patched run** is scenario 01 on `v19.2.7-all` (from `checker/evidence/2026-11-29/`). It
  is a separate trial, so its timing is not the unpatched run's; its timeline is not timed.

## Files

| Path | What |
|---|---|
| `index.html` | the page |
| `scenarios/*.json` | per scenario: title, runs, and each run's timeline (lanes, rows, the anchor each row sits at) |
| `runs/` | copies of raw runs (`testbed/runs/` is not in git), made by `import_run.py` |
| `build.py` | checks each run with fscheck and writes `data/<scenario>.js` |
| `data/` | generated; do not edit |

To rebuild after changing a scenario or the checker:

```
python3 demo/build.py
```

To add a run from the testbed:

```
python3 demo/import_run.py testbed/runs/<trial> <name>    # writes runs/<name>.jsonl.gz and .extra.json
```

Then name `runs/<name>.jsonl.gz` in a scenario and rebuild. Row anchors are computed from the
data, on the first reader to go stale: `stuck_open` and `stuck_close` (the writer's open() and
close() of the version it got stuck on), `fill` and `fill_res` (the read that cached it),
`revoke` and `need_close` (the open() and close() of the version that superseded it) and
`first_stale` (the first read fscheck reports). A cell starting with `!` is drawn as the bug;
`{stuck}`, `{need}`, `{final}` and `{client}` are filled in from the anchors.
