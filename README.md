# mlf-perf

Continuous performance tracking for [`mlf-lang/mlf`](https://github.com/mlf-lang/mlf) `mlf build frozen mlf` cold-build benchmarks on `ubuntu-24.04`.

- **Dashboard**: <https://mlf-lang.github.io/mlf-perf/>
- **Source benchmark**: `mlf-lang/mlf` (`tools/performance/frozen-build/benchmark.py --mode trend --include-native`)
- **History data**: [`data/history.jsonl`](data/history.jsonl) / [`docs/data/history.json`](docs/data/history.json)

## Tracked Lanes & Metrics

1. **Cold Build A (`ghc -O2`) vs Cold Build B (Hosted `emlf`)**:
   - Cold-build wall time (`s`) and `Hosted / ghc` ratio (plus stage breakdown: `source-to-llvm`, `llvm-to-object`, `native-link`).
   - Kernel `wait4` peak RSS (`MiB`).
   - Compiled binary & intermediate artifact sizes (`emlf`, `ghc`, `program.ll`, `program.o`, producer `emlf`).
   - Deterministic GHC RTS total allocated bytes (`GiB`).
2. **Cold Build C (`Native MLF` via `--include-native`, production split)**:
   - Cold-build wall time (`s`), CPU time, setup wall time, `Native / ghc` and `Native / Hosted` ratios.
   - Kernel `wait4` peak RSS (`MiB`).
   - Native `emlf` binary size & distinct crate LLVM IR size (`MiB`).
   - BDWGC `GC_PRINT_STATS` observed allocations at collection boundaries (lower bound, `GiB`), complete GC time, and world-stopped time.

## Triggers & Hourly Historical Backfill

- **Scheduled (`37 * * * *`)**: Runs hourly. Prioritizes unrecorded `mlf` `main` HEAD; once `main` is recorded, walks `--first-parent` history back to `ac04460d` (`crate-build-v1`) to backfill missing commits or upgrade A+B-only entries with Native C (back to `5030b7bd`), recording unbuildable historical commits in [`data/backfill-skipped.json`](data/backfill-skipped.json).
- **Repository Dispatch**: `event_type: mlf-main-push` with `client_payload.sha` from `mlf-lang/mlf`.
- **Manual Dispatch**: `workflow_dispatch` with `mlf_ref` (branch, tag, SHA, or `"auto"` for next backfill target) and `include_native` toggle.
