#!/usr/bin/env python3
"""Collect frozen-build benchmark metrics from mlf-lang/mlf report.json and build artifacts.

Appends/deduplicates records by commit_sha into data/history.jsonl and
regenerates docs/data/history.json for the GitHub Pages dashboard.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024


def bytes_to_mib(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / MIB, 2)


def bytes_to_gib(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / GIB, 3)


def file_size_or_none(path: Path | None) -> int | None:
    if path is None or not path.is_file():
        return None
    return path.stat().st_size


def dir_total_bytes_or_none(path: Path | None) -> int | None:
    if path is None or not path.is_dir():
        return None
    total = 0
    for child in path.rglob("*"):
        if child.is_file() and not child.is_symlink():
            total += child.stat().st_size
    return total


def git_show_field(repo: Path, sha: str, fmt: str) -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "show", "-s", f"--format={fmt}", sha],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def stage_wall_seconds(stages: list[dict[str, Any]], suffix: str) -> float | None:
    for stage in stages:
        name = str(stage.get("name", ""))
        if name.endswith(suffix):
            val = stage.get("wall_seconds")
            return round(float(val), 4) if val is not None else None
    return None


def build_entry(
    report: dict[str, Any],
    *,
    benchmark_dir: Path | None,
    producer_dir: Path | None,
    mlf_repo: Path | None,
    trigger: str,
    run_id: str,
    run_url: str,
    commit_date: str | None = None,
    commit_message: str | None = None,
    commit_author: str | None = None,
) -> dict[str, Any]:
    if report.get("schema") != "frozen-build-report-v1":
        raise ValueError(f"Unsupported report schema: {report.get('schema')!r}")
    if not report.get("complete"):
        raise ValueError(f"Benchmark report is incomplete: error={report.get('error')!r}")

    head_sha = str(report["head_sha"])
    cold_a = report["cold_build_a_ghc"]
    cold_head = report["cold_build_head_hosted_mlf"]
    ratios = report.get("ratios") or {}
    frozen_src = report.get("frozen_source") or {}
    head_prod = report.get("head_producer") or {}
    evaluation = report.get("evaluation") or {}

    if mlf_repo is not None:
        commit_date = commit_date or git_show_field(mlf_repo, head_sha, "%cI")
        commit_message = commit_message or git_show_field(mlf_repo, head_sha, "%s")
        commit_author = commit_author or git_show_field(mlf_repo, head_sha, "%an")

    # Report-declared artifact sizes
    head_artifacts = cold_head.get("artifacts") or {}
    ghc_artifacts = cold_a.get("artifacts") or {}

    emlf_binary_bytes = (head_artifacts.get("emlf") or {}).get("bytes")
    ghc_binary_bytes = (ghc_artifacts.get("emlf") or {}).get("bytes")
    emlf_program_ll_bytes = (head_artifacts.get("program_ll") or {}).get("bytes")

    # Disk-measured artifact sizes (supplement + fallback)
    emlf_program_o_bytes = None
    emlf_cold_dir_bytes = None
    if benchmark_dir is not None and benchmark_dir.is_dir():
        cold_head_dir = benchmark_dir / "cold-b-head-hosted-mlf"
        cold_a_dir = benchmark_dir / "cold-a-ghc"
        if emlf_binary_bytes is None:
            emlf_binary_bytes = file_size_or_none(cold_head_dir / "emlf")
        if ghc_binary_bytes is None:
            ghc_binary_bytes = file_size_or_none(cold_a_dir / "emlf")
        if emlf_program_ll_bytes is None:
            emlf_program_ll_bytes = file_size_or_none(cold_head_dir / "program.ll")
        emlf_program_o_bytes = file_size_or_none(cold_head_dir / "program.o")
        emlf_cold_dir_bytes = dir_total_bytes_or_none(cold_head_dir)

    producer_emlf_binary_bytes = (
        file_size_or_none(producer_dir / "bin" / "emlf") if producer_dir is not None else None
    )

    emlf_wall_s = round(float(cold_head["wall_seconds"]), 4)
    ghc_wall_s = round(float(cold_a["wall_seconds"]), 4)
    wall_ratio = (
        round(float(ratios["head_hosted_mlf_over_ghc_wall"]), 4)
        if ratios.get("head_hosted_mlf_over_ghc_wall") is not None
        else round(emlf_wall_s / ghc_wall_s, 4)
    )

    head_stages = cold_head.get("stages") or []
    emlf_frontend_wall_s = stage_wall_seconds(head_stages, ":source-to-llvm")
    emlf_llvm_obj_wall_s = stage_wall_seconds(head_stages, ":llvm-to-object")
    emlf_link_wall_s = stage_wall_seconds(head_stages, ":native-link")

    emlf_peak_rss_bytes = int(cold_head["peak_rss_bytes"])
    emlf_frontend_peak_rss_bytes = (
        int(cold_head["emlf_peak_rss_bytes"])
        if cold_head.get("emlf_peak_rss_bytes") is not None
        else None
    )
    ghc_peak_rss_bytes = int(cold_a["peak_rss_bytes"])

    head_rts = cold_head["rts"]
    ghc_rts = cold_a["rts"]
    emlf_rts_allocated_bytes = int(head_rts["bytes_allocated"])
    ghc_rts_allocated_bytes = int(ghc_rts["bytes_allocated"])
    emlf_rts_max_live_bytes = (
        int(head_rts["max_live_bytes"]) if head_rts.get("max_live_bytes") is not None else None
    )
    ghc_rts_max_live_bytes = (
        int(ghc_rts["max_live_bytes"]) if ghc_rts.get("max_live_bytes") is not None else None
    )

    return {
        "commit_sha": head_sha,
        "commit_short": head_sha[:7],
        "commit_date": commit_date or report["timestamp_utc"],
        "commit_message": commit_message or "",
        "commit_author": commit_author or "",
        "timestamp_utc": report["timestamp_utc"],
        "trigger": trigger,
        "run_id": run_id,
        "run_url": run_url,
        "mode": report.get("mode", "trend"),
        "passed": bool(evaluation.get("passed", True)),
        "frozen_commit": frozen_src.get("commit"),
        "ghc_version": head_prod.get("ghc_version"),
        "metrics": {
            "wall_time": {
                "emlf_s": emlf_wall_s,
                "ghc_s": ghc_wall_s,
                "ratio": wall_ratio,
                "emlf_cpu_s": round(float(cold_head["cpu_seconds"]), 4),
                "ghc_cpu_s": round(float(cold_a["cpu_seconds"]), 4),
                "emlf_frontend_s": emlf_frontend_wall_s,
                "emlf_llvm_obj_s": emlf_llvm_obj_wall_s,
                "emlf_link_s": emlf_link_wall_s,
            },
            "peak_rss": {
                "emlf_bytes": emlf_peak_rss_bytes,
                "emlf_mib": bytes_to_mib(emlf_peak_rss_bytes),
                "emlf_frontend_bytes": emlf_frontend_peak_rss_bytes,
                "emlf_frontend_mib": bytes_to_mib(emlf_frontend_peak_rss_bytes),
                "ghc_bytes": ghc_peak_rss_bytes,
                "ghc_mib": bytes_to_mib(ghc_peak_rss_bytes),
            },
            "artifact_size": {
                "emlf_binary_bytes": emlf_binary_bytes,
                "emlf_binary_mib": bytes_to_mib(emlf_binary_bytes),
                "ghc_binary_bytes": ghc_binary_bytes,
                "ghc_binary_mib": bytes_to_mib(ghc_binary_bytes),
                "program_ll_bytes": emlf_program_ll_bytes,
                "program_ll_mib": bytes_to_mib(emlf_program_ll_bytes),
                "program_o_bytes": emlf_program_o_bytes,
                "program_o_mib": bytes_to_mib(emlf_program_o_bytes),
                "producer_emlf_bytes": producer_emlf_binary_bytes,
                "producer_emlf_mib": bytes_to_mib(producer_emlf_binary_bytes),
                "emlf_cold_dir_bytes": emlf_cold_dir_bytes,
                "emlf_cold_dir_mib": bytes_to_mib(emlf_cold_dir_bytes),
            },
            "rts_allocated": {
                "emlf_bytes": emlf_rts_allocated_bytes,
                "emlf_gib": bytes_to_gib(emlf_rts_allocated_bytes),
                "ghc_bytes": ghc_rts_allocated_bytes,
                "ghc_gib": bytes_to_gib(ghc_rts_allocated_bytes),
                "emlf_max_live_mib": bytes_to_mib(emlf_rts_max_live_bytes),
                "ghc_max_live_mib": bytes_to_mib(ghc_rts_max_live_bytes),
            },
        },
    }


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = raw.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON on line {line_no} of {path}: {exc}") from exc
        if isinstance(obj, dict) and obj.get("commit_sha"):
            entries.append(obj)
    return entries


def sort_key(entry: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry.get("commit_date") or entry.get("timestamp_utc") or ""),
        str(entry.get("timestamp_utc") or ""),
        str(entry.get("commit_sha") or ""),
    )


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="Path to benchmark report.json")
    parser.add_argument("--benchmark-dir", type=Path, default=None, help="Path to .mlf-build/frozen-build-benchmark")
    parser.add_argument("--producer-dir", type=Path, default=None, help="Path to .mlf-build/shared-ghc")
    parser.add_argument("--mlf-repo", type=Path, default=None, help="Path to mlf-lang/mlf git checkout")
    parser.add_argument("--perf-repo", type=Path, required=True, help="Path to mlf-lang/mlf-perf repo root")
    parser.add_argument("--trigger", default="manual", help="Trigger event name")
    parser.add_argument("--run-id", default="", help="GitHub Actions run ID")
    parser.add_argument("--run-url", default="", help="GitHub Actions run URL")
    parser.add_argument("--commit-date", default=None, help="Override commit ISO-8601 date")
    parser.add_argument("--commit-message", default=None, help="Override commit subject")
    parser.add_argument("--commit-author", default=None, help="Override commit author")
    args = parser.parse_args(argv)

    report = json.loads(args.report.read_text(encoding="utf-8"))
    new_entry = build_entry(
        report,
        benchmark_dir=args.benchmark_dir,
        producer_dir=args.producer_dir,
        mlf_repo=args.mlf_repo,
        trigger=args.trigger,
        run_id=args.run_id,
        run_url=args.run_url,
        commit_date=args.commit_date,
        commit_message=args.commit_message,
        commit_author=args.commit_author,
    )

    jsonl_path = args.perf_repo / "data" / "history.jsonl"
    json_path = args.perf_repo / "docs" / "data" / "history.json"

    existing = load_jsonl(jsonl_path)
    by_sha: dict[str, dict[str, Any]] = {str(item["commit_sha"]): item for item in existing}
    by_sha[new_entry["commit_sha"]] = new_entry
    merged = sorted(by_sha.values(), key=sort_key)

    jsonl_text = "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in merged)
    write_atomic(jsonl_path, jsonl_text)

    payload = {
        "schema": "mlf-perf-history-v1",
        "repo": "mlf-lang/mlf",
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "count": len(merged),
        "entries": merged,
    }
    write_atomic(json_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    m = new_entry["metrics"]
    print(
        f"Recorded {new_entry['commit_short']} | "
        f"wall emlf={m['wall_time']['emlf_s']}s ghc={m['wall_time']['ghc_s']}s ({m['wall_time']['ratio']}x) | "
        f"rss emlf={m['peak_rss']['emlf_mib']}MiB ghc={m['peak_rss']['ghc_mib']}MiB | "
        f"bin emlf={m['artifact_size']['emlf_binary_mib']}MiB ghc={m['artifact_size']['ghc_binary_mib']}MiB | "
        f"rts emlf={m['rts_allocated']['emlf_gib']}GiB ghc={m['rts_allocated']['ghc_gib']}GiB | "
        f"total entries={len(merged)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
