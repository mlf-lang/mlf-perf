# mlf-perf

Continuous performance tracking for [`mlf-lang/mlf`](https://github.com/mlf-lang/mlf) `mlf build frozen mlf` cold-build benchmarks on `ubuntu-24.04`.

- **Dashboard**: <https://mlf-lang.github.io/mlf-perf/>
- **Source benchmark**: `mlf-lang/mlf` (`tools/performance/frozen-build/benchmark.py --mode trend`)
- **History data**: [`data/history.jsonl`](data/history.jsonl) / [`docs/data/history.json`](docs/data/history.json)

## Tracked Metrics

1. **Cold Build Wall Time**: `emlf` total wall time vs `ghc -O2` wall time and `emlf / ghc` ratio (plus stage breakdown: `source-to-llvm`, `llvm-to-object`, `native-link`).
2. **Peak RSS (MiB)**: Kernel wait4 peak RSS for `emlf` vs `ghc -O2` (plus `emlf` frontend peak RSS).
3. **Artifact / Binary Size (MiB)**: Compiled `emlf` binary size vs `ghc -O2` binary size, `program.ll` LLVM IR size, and disk-measured `program.o` / producer `emlf` binary sizes.
4. **GHC RTS Allocated (GiB)**: Deterministic GHC RTS total allocated bytes (`emlf` vs `ghc -O2`).

## Triggers

- **Scheduled**: Daily at `03:00 UTC` against `mlf-lang/mlf` `main`.
- **Repository Dispatch**: `event_type: mlf-main-push` with `client_payload.sha` from `mlf-lang/mlf`.
- **Manual Dispatch**: `workflow_dispatch` with optional `mlf_ref` (branch, tag, or commit SHA).
