#!/usr/bin/env python3
"""Select the next mlf-lang/mlf commit to benchmark or backfill."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from collect_metrics import NCG_FLOOR_COMMIT, get_series_config


def resolve_commit_sha(mlf_repo: Path, ref: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(mlf_repo), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise ValueError(f"Could not resolve commit ref {ref!r}: {proc.stderr.strip()}")
    sha = proc.stdout.strip()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError(f"Resolved ref {ref!r} is not a full commit SHA: {sha!r}")
    return sha


def is_ancestor(mlf_repo: Path, ancestor: str, descendant: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(mlf_repo), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    raise ValueError(f"git merge-base failed for {ancestor} -> {descendant}: {proc.stderr.strip()}")


def load_history_by_sha(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    by_sha: dict[str, dict[str, Any]] = {}
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = raw.strip()
        if not text:
            continue
        obj = json.loads(text)
        if not isinstance(obj, dict) or not obj.get("commit_sha"):
            raise ValueError(f"Invalid history record on line {line_no} of {path}")
        by_sha[str(obj["commit_sha"])] = obj
    return by_sha


def load_skipped(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def list_first_parent_commits(mlf_repo: Path) -> list[str]:
    out = subprocess.check_output(
        ["git", "-C", str(mlf_repo), "rev-list", "--first-parent", "HEAD"],
        text=True,
    )
    return [line.strip() for line in out.splitlines() if line.strip()]


def find_prefix_index(commits: list[str], prefix: str) -> int | None:
    if not prefix:
        return None
    norm = prefix.lower()
    for idx, sha in enumerate(commits):
        if sha.lower().startswith(norm):
            return idx
    return None


def needs_native_backfill(
    entry: dict[str, Any],
    *,
    include_native: bool,
    idx: int,
    native_floor_idx: int,
) -> bool:
    if not include_native or idx > native_floor_idx:
        return False
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else {}
    if metrics.get("native") is not None:
        return False
    if entry.get("native_backfill_error"):
        return False
    return True


def select_target(
    *,
    event_name: str,
    input_ref: str,
    dispatch_sha: str,
    include_native: bool,
    mlf_repo: Path,
    perf_repo: Path,
    stop_commit: str,
    native_floor_commit: str,
    series: str = "llvm",
    ncg_floor_commit: str = NCG_FLOOR_COMMIT,
) -> dict[str, Any]:
    get_series_config(series)
    ref_clean = input_ref.strip()
    if series == "mlf-ncg":
        if event_name != "workflow_dispatch":
            raise ValueError(
                f"mlf-ncg target selection only supports workflow_dispatch (got {event_name!r})"
            )
        if not include_native:
            raise ValueError("mlf-ncg requires include_native=true")
        if ref_clean in ("", "auto", "backfill"):
            raise ValueError("mlf-ncg requires an explicit commit or branch ref; auto/backfill is disabled")
        resolved_sha = resolve_commit_sha(mlf_repo, ref_clean)
        floor_sha = resolve_commit_sha(mlf_repo, ncg_floor_commit)
        if not is_ancestor(mlf_repo, floor_sha, resolved_sha):
            raise ValueError(
                f"mlf-ncg target {resolved_sha} is not a descendant of floor commit {floor_sha}"
            )
        if not is_ancestor(mlf_repo, resolved_sha, "HEAD"):
            raise ValueError(f"mlf-ncg target {resolved_sha} is not an ancestor of main HEAD")
        return {
            "should_run": True,
            "target_ref": resolved_sha,
            "is_backfill": False,
            "try_native": True,
            "remaining_count": 0,
            "reason": f"explicit mlf-ncg workflow_dispatch ref={ref_clean} resolved={resolved_sha}",
        }

    if event_name == "workflow_dispatch" and ref_clean not in ("", "auto", "backfill"):
        return {
            "should_run": True,
            "target_ref": ref_clean,
            "is_backfill": False,
            "try_native": include_native,
            "remaining_count": 0,
            "reason": f"explicit workflow_dispatch ref={ref_clean}",
        }

    if event_name == "repository_dispatch":
        target = dispatch_sha.strip() or "main"
        return {
            "should_run": True,
            "target_ref": target,
            "is_backfill": False,
            "try_native": True,
            "remaining_count": 0,
            "reason": f"repository_dispatch target={target}",
        }

    history = load_history_by_sha(perf_repo / "data" / "history.jsonl")
    skipped = load_skipped(perf_repo / "data" / "backfill-skipped.json")

    all_commits = list_first_parent_commits(mlf_repo)
    stop_idx = find_prefix_index(all_commits, stop_commit)
    commits = all_commits[: stop_idx + 1] if stop_idx is not None else all_commits

    floor_idx = find_prefix_index(commits, native_floor_commit)
    native_floor_idx = floor_idx if floor_idx is not None else len(commits) - 1

    candidates: list[dict[str, Any]] = []
    for idx, sha in enumerate(commits):
        if sha in skipped:
            continue
        entry = history.get(sha)
        if entry is None:
            candidates.append(
                {
                    "sha": sha,
                    "is_backfill": idx > 0,
                    "try_native": include_native and idx <= native_floor_idx,
                    "reason": "missing from history" if idx > 0 else "latest main HEAD missing from history",
                }
            )
        elif needs_native_backfill(
            entry,
            include_native=include_native,
            idx=idx,
            native_floor_idx=native_floor_idx,
        ):
            candidates.append(
                {
                    "sha": sha,
                    "is_backfill": idx > 0,
                    "try_native": True,
                    "reason": "missing native metrics",
                }
            )

    if not candidates:
        return {
            "should_run": False,
            "target_ref": "",
            "is_backfill": False,
            "try_native": False,
            "remaining_count": 0,
            "reason": f"all {len(commits)} commits within window already recorded or skipped",
        }

    picked = candidates[0]
    return {
        "should_run": True,
        "target_ref": picked["sha"],
        "is_backfill": picked["is_backfill"],
        "try_native": picked["try_native"],
        "remaining_count": len(candidates) - 1,
        "reason": picked["reason"],
    }


def write_github_output(path: Path, values: dict[str, Any]) -> None:
    lines = [
        f"should_run={'true' if values['should_run'] else 'false'}",
        f"target_ref={values['target_ref']}",
        f"is_backfill={'true' if values['is_backfill'] else 'false'}",
        f"try_native={'true' if values['try_native'] else 'false'}",
        f"remaining_count={values['remaining_count']}",
    ]
    with path.open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--input-ref", default="")
    parser.add_argument("--dispatch-sha", default="")
    parser.add_argument("--include-native", default="true")
    parser.add_argument("--mlf-repo", type=Path, required=True)
    parser.add_argument("--perf-repo", type=Path, required=True)
    parser.add_argument(
        "--stop-commit",
        default="ac04460d0f8a280faf07d8c60c910c20adcca19d",
        help="Oldest commit prefix to backfill (inclusive)",
    )
    parser.add_argument(
        "--native-floor-commit",
        default="5030b7bd",
        help="Oldest commit prefix expected to support build_native_seed.py",
    )
    parser.add_argument(
        "--series",
        choices=("llvm", "mlf-ncg"),
        default="llvm",
        help="Target benchmark series",
    )
    parser.add_argument(
        "--ncg-floor-commit",
        default=NCG_FLOOR_COMMIT,
        help="Oldest commit eligible for mlf-ncg manual runs",
    )
    parser.add_argument("--github-output", type=Path, default=None)
    args = parser.parse_args(argv)

    include_native = str(args.include_native).strip().lower() not in ("false", "0", "no")
    result = select_target(
        event_name=args.event_name,
        input_ref=args.input_ref,
        dispatch_sha=args.dispatch_sha,
        include_native=include_native,
        mlf_repo=args.mlf_repo,
        perf_repo=args.perf_repo,
        stop_commit=args.stop_commit,
        native_floor_commit=args.native_floor_commit,
        series=args.series,
        ncg_floor_commit=args.ncg_floor_commit,
    )

    if args.github_output is not None:
        write_github_output(args.github_output, result)

    print(
        f"Target selection ({args.event_name}): should_run={result['should_run']} "
        f"target_ref={result['target_ref'] or '-'} is_backfill={result['is_backfill']} "
        f"try_native={result['try_native']} remaining={result['remaining_count']} "
        f"({result['reason']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
