# mlf-perf

The [dashboard](https://mlf-lang.github.io/mlf-perf/) tracks the time to compile and link
[Frozen MLF](https://github.com/mlf-lang/mlf/issues/231) on one logical CPU on
`ubuntu-24.04`. Each point is one trend run on the pinned `12661950` workload
(108 modules, 10 crates) with a fresh target cache. Use the legend to toggle lines.

## Build routes

| Producer | Direct fused plan | Production split with native linking |
| --- | --- | --- |
| Hosted MLF | `crate-plan-v1` (historical B) | `production-split-hosted-v1` |
| Native MLF | `crate-plan-native-v1` | `production-split-native-v1` (historical C) |

GHC 9.14.1 `-O2 -j1` (historical A) provides the reference for each MLF/GHC wall
ratio. Values below 1 mean MLF finished sooner. Producer preparation is excluded.
The dashboard also compares split/fused for each producer and native/hosted for each
route in the same round. The historical `metrics.native.ratio_over_hosted_wall`
compares C with B and mixes routes. It stays in the data for existing readers and
is excluded from the matched comparisons.

[JSON Lines](data/history.jsonl) and the [Pages data](docs/data/history.json) retain
their existing fields for A/B/C, including binary sizes, hosted RTS allocation
and native split GC allocation lower bounds. New `metrics.matrix` entries
add endpoint IDs, producer hashes, execution order, per-stage times, CPU,
process and sampled process-tree peak RSS, wall times and ratios. Gaps stay
empty when a route was unavailable. Follow the Actions link for the original
run and its complete report. Repeated qualification runs and main-versus-candidate
comparisons stay in the source benchmark artifacts.

## Collection

- On a successful main push benchmark, `mlf-lang/mlf` dispatches `mlf-main-push`
  with a compact report, SHA and source run ID. The workflow reads the event
  file, verifies the SHA against main history and checks the source workflow,
  push, branch and SHA against the Actions run before recording all five results.
  Only SHA-only dispatches build locally. A duplicate does not publish again.
  To recover a failed deployment, run the existing Pages workflow on main.
- The hourly job at minute 37 UTC fills missing main commits and walks first-parent
  history down to `ac04460d`. It uses `run --mode trend --full-matrix` on commits
  that support it. Older commits keep their existing A/B and optional C coverage,
  with C attempted back to `5030b7bd`. See [skipped commits](data/backfill-skipped.json).
- Manual dispatch accepts `mlf_ref` or `auto`. Turn off `include_native` to run
  A/B only. A smaller rerun cannot erase an existing matrix for the same SHA.
  Matrix failures retain the report artifact and fail the job. Only legacy
  backfills can retry with A/B alone.

## Local checks

Run these from the repository root. Both use fixtures and leave tracked data unchanged.

```sh
python3 -B -m unittest discover -s scripts -v
node scripts/test_dashboard.js
```
