# Experiments: from recorded runs to the report

Everything here works on the recorded histories in `checker/evidence/`; no cluster is needed.

| Script | Produces |
|---|---|
| `figures/plot_results.py [OUT_DIR]` | Figures 3, 5 and 6 of the report (`result1.pdf`, `result2.pdf`, `result3.pdf`): one run each of Results 1–3, Ceph v19.2.7 against the fix. Needs matplotlib; uses LaTeX for the text when installed. |
| `analysis/across_runs.py` | The cross-run numbers of Section 5: how many readers lock in and when, the share of stale reads (Result 1); how long `close()` keeps acknowledging after the cut and how much is lost (Result 2); and whether fsynced data survives, by when the partition heals relative to the blocklist expiry (Result 3). |

The verdicts behind Table 2 come from fscheck itself:

```bash
cd checker
python3 -m fscheck expect evidence/2026-11-29/manifest.json              # unpatched runs show each bug, patched runs do not
python3 -m fscheck scenario judge scenarios/*.json --runs evidence/2026-11-29
python3 -m fscheck compare --base evidence/2026-11-29/zombie-expire-2026111*.jsonl.gz \
                           --fix evidence/2026-11-29/sc-09-*.jsonl.gz --fixes L,F,P4   # Result 3: "fixed"
```

## Where the recorded runs come from

- `checker/evidence/2026-11-29/`: the fix verification (scenarios 01–19 on the release, per-fix and
  all-fixes images); `manifest.json` names what each run must show.
- `checker/evidence/2026-12-15/`: unpatched v19.2.7 runs on our second host:
  - `s3-f2-*`, `e1-*`: Result 1 without faults (11 runs, 22 readers);
  - `s3-f4-*`, `e2-*`: Result 2 with the writer cut off at 15–50 s;
  - `zombie-*`, `e3-sweep-*`: Result 3, healing from 59 s before to 42 s after the blocklist expiry
    (`*-result.json` and `*-events.jsonl` hold the timing);
  - `r3-expire-dv1000-*`: Result 3 with client1 writing version 1000, unpatched and with the fence
    (Figure 6).

New runs come from `testbed/tb trial` and `testbed/harness/zombie.py` (see the main README) and
are converted with `python3 -m fscheck export RUN_DIR OUT.jsonl`.
