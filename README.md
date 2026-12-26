# mlf-perf

The [dashboard](https://mlf-lang.github.io/mlf-perf/) tracks the time to compile and link
[Frozen MLF](https://github.com/mlf-lang/mlf/issues/231) on one logical CPU on
`ubuntu-24.04`. Each point is one trend run on the pinned `12661950` workload
(108 modules, 10 crates) with a fresh target cache. Use the legend to toggle lines.

## Benchmarks Game

[MLF / C on macOS arm64](https://mlf-lang.github.io/mlf-perf/#benchmarks-game) is a
separate suite. Select a run by timestamp and commit, or click a point in the
history chart. The history selector switches between geometric means and each
of the ten workloads. The detail table lists MLF first, then C.

- The MLF compiler itself may be built with `mlf-ncg`. The measured workloads
  use LLVM `-O2` for MLF and Clang `-O3` for C. Earlier candidate manifests
  omit the compiler build backend. Lines break when that field or the runtime
  preparation mode changes.
- Each ratio is the MLF median wall time divided by the C median over seven
  samples at the default input. Below 1× means MLF was faster. Each workload
  must meet the 2× runtime and 3× compilation limits. The 20 native verdicts
  determine the count independently of rounding and geometric means.
- Peak RSS is the median of seven sample peaks in MiB. Each sample uses the
  largest process peak across its stages. Parallel process peaks can occur at
  different times, so their sum would overstate simultaneous memory usage.

[Collect Benchmarks Game](.github/workflows/benchmarks-game.yml) checks every
three hours for completed `platform-release.yml` and `nightly-qualification.yml`
runs on `mlf-lang/mlf` main. It uses Ubuntu and the repository token. It does
not trigger upstream builds. The collector reads the ZIP directory and three
JSON files by HTTP range from `benchmark-game-macos-arm64` artifacts.
It checks the candidate, native gate and report against the source run, and
records the SHA-256 of the original `results.json` in the
[Pages history](docs/data/benchmarks-game.json).

Complete measurements with failed performance checks are retained. An outer
release can fail or be cancelled after the benchmark finishes. A 20/20 result
requires a matching successful benchmark gate. Missing results and interrupted
placeholders are recorded by artifact ID only. Repeated runs of a commit stay
distinct. Re-importing an artifact is idempotent, and existing measurements
survive artifact expiry. Only changed history is committed and deployed.

Run the workflow manually to also recheck the latest stored report while its
artifact is available. Locally, use `python3 scripts/collect_game.py --verify-latest`
with `gh` signed in or `GH_TOKEN` set. Use `--output PATH` to target a separate
history file.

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

## Series isolation (`llvm` vs `mlf-ncg`)

The repository keeps historical LLVM trends and direct-native `mlf-ncg` trends strictly
isolated across events, validation, storage, and dashboard views (two independent views
in v1; no cross-host wall overlay):

| Series | Event action | Source workflow | JSONL | Pages JSON | Schema |
| --- | --- | --- | --- | --- | --- |
| `llvm` (default) | `mlf-main-push` | `.github/workflows/frozen-build-benchmark.yml` | `data/history.jsonl` | `docs/data/history.json` | `mlf-perf-history-v1` |
| `mlf-ncg` | `mlf-main-push-ncg` | `.github/workflows/frozen-build-benchmark-ncg.yml` | `data/history-ncg.jsonl` | `docs/data/history-ncg.json` | `mlf-perf-history-ncg-v1` |

- `mlf-main-push` stays LLVM-only and rejects any explicit non-LLVM axis, external NCG
  tool metadata, `source-to-object` stage, or split `objects` artifact. Legacy axis-less
  LLVM reports and LLVM fused `program_o` artifacts remain accepted.
- `mlf-main-push-ncg` requires a full `client_payload` containing `sha`, `run_id`, and
  a compact `report` (SHA-only dispatches are rejected). Auto-backfill and `--record-skip`
  are disabled for `mlf-ncg` in v1 (no `backfill-skipped-ncg.json` file is created).
- Manual `workflow_dispatch` accepts `backend: llvm | mlf-ncg`. When `backend=mlf-ncg`,
  `mlf_ref` must be an explicit commit or branch ref satisfying
  `4532101ed9df62e2b172a64098992edb3a3a33d2 <= target <= main` (checked via git
  ancestry), `include_native` must be `true`, fallback harness overlays and retries are
  forbidden, and `benchmark.py` runs with
  `--mode trend --full-matrix --seed-backend mlf-ncg --output-backend mlf-ncg`.
- The hourly `:37 UTC` schedule tracks and backfills `llvm` only. Both series share the
  single `mlf-perf-benchmark` write queue.

### `mlf-main-push-ncg` compact payload contract

- **Sender vs receiver envelope**: `mlf-lang/mlf`'s `dispatch.py` sends a GitHub
  `repository_dispatch` body with `"event_type": "mlf-main-push-ncg"` and
  `"client_payload": { "sha", "run_id", "report" }`. The receiver workflow reads
  `$GITHUB_EVENT_PATH`, where GitHub exposes `"action": "mlf-main-push-ncg"`.
- **Byte budget**: serialized compact JSON must stay strictly under `65535` bytes;
  senders should validate real argv/seed/trace/artifact provenance before compaction
  and retain artifact SHA-256 digests (`dispatch.py` `take(..., 'bytes count sha256')`).
- **Required fields**: authoritative `frozen_source` and `split_projection` matching
  `harness/tools/performance/frozen-build/config.json`, `host`
  (`linux` / `x86_64` / `linux-affinity` / non-negative `cpu_pinned`),
  `head_producer.output_backend`, `native_producer.{seed_backend,output_backend}`,
  `cold_build_a_ghc`, `cold_build_head_hosted_mlf`, `cold_build_head_native_mlf`
  matching the cohort lanes, structured `stages` objects (`{ "name", "wall_seconds", "cpu_seconds" }`),
  exact `order`, RTS/GC stats, distinct `producer_sha256`, shared `runtime_sha256`,
  `reused_groups: 0`, `fresh_groups > 0`, `program_o` (no `program_ll`) on fused lanes,
  and `objects` with `count == frozen_source.crate_count` (`10`, no `llvm`) on split lanes.
- **Canonical tested fixture** (shared contract for future `mlf` PR-3c tests):
  [`scripts/fixtures/mlf-main-push-ncg-sample.json`](scripts/fixtures/mlf-main-push-ncg-sample.json)
- **Local import ancestry boundary**: persisting `--report --series mlf-ncg` requires
  `--mlf-repo` and verifies `4532101ed9df62e2b172a64098992edb3a3a33d2 <= expected <= --main-ref`
  (the workflow captures `main_sha` before checking out the target commit).

## Local checks

Run these from the repository root. Both use fixtures and leave tracked data unchanged.

```sh
python3 -B -m unittest discover -s scripts -v
node scripts/test_dashboard.js
```
