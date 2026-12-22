#!/usr/bin/env python3
"""Collect frozen-build benchmark metrics from mlf-lang/mlf report.json and build artifacts.

Supports legacy A/B/C and four-lane MLF trend reports, deduplicates records
by commit_sha in data/history.jsonl, manages data/backfill-skipped.json, and regenerates
docs/data/history.json for the GitHub Pages dashboard.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
from pathlib import Path
import subprocess
from typing import Any

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024
CONFIG = Path(__file__).resolve().parents[1] / "harness/tools/performance/frozen-build/config.json"
SOURCE_RUN = "https://github.com/mlf-lang/mlf/actions/runs/"
NCG_FLOOR_COMMIT = "4532101ed9df62e2b172a64098992edb3a3a33d2"
TREND_ORDER = ["ghc", "head.hosted_fused", "head.native_split", "head.hosted_split", "head.native_fused"]
FUSED_STAGES_LLVM = ["source-to-llvm", "llvm-to-object", "native-link"]
FUSED_STAGES_NCG = ["source-to-object", "native-link"]
FUSED_STAGES = FUSED_STAGES_LLVM
STAGES = {
    "ghc": ["ghc-o2-cold"],
    "hosted_fused": FUSED_STAGES_LLVM,
    "native_fused": FUSED_STAGES_LLVM,
    "hosted_split": ["hosted-cold-build"],
    "native_split": ["native-cold-build"],
}
SERIES_CONFIG: dict[str, dict[str, Any]] = {
    "llvm": {
        "series": "llvm",
        "event_type": "mlf-main-push",
        "source_workflow": ".github/workflows/frozen-build-benchmark.yml",
        "jsonl_rel": Path("data/history.jsonl"),
        "skipped_rel": Path("data/backfill-skipped.json"),
        "pages_rel": Path("docs/data/history.json"),
        "schema": "mlf-perf-history-v1",
        "allow_skip": True,
        "fused_stages": FUSED_STAGES_LLVM,
    },
    "mlf-ncg": {
        "series": "mlf-ncg",
        "event_type": "mlf-main-push-ncg",
        "source_workflow": ".github/workflows/frozen-build-benchmark-ncg.yml",
        "jsonl_rel": Path("data/history-ncg.jsonl"),
        "skipped_rel": None,
        "pages_rel": Path("docs/data/history-ncg.json"),
        "schema": "mlf-perf-history-ncg-v1",
        "allow_skip": False,
        "fused_stages": FUSED_STAGES_NCG,
    },
}
SEMANTIC_BACKEND_KEYS = ("backend", "seed_backend", "output_backend")
EXPLICIT_AXIS_KEYS = ("output_backend", "seed_backend", "ncg", "seed_ncg", "backend")
SPLIT_PROJECTION_DIGEST_FIELDS = (
    "source_manifest_sha256",
    "unmodified_manifest_sha256",
    "manifest_sha256",
    "manifests_sha256",
    "workload_sha256",
)
ENDPOINTS = {
    "hosted_fused": "crate-plan-v1",
    "hosted_split": "production-split-hosted-v1",
    "native_fused": "crate-plan-native-v1",
    "native_split": "production-split-native-v1",
}
PAIRS = {
    "hosted_split_over_fused": ("hosted_split", "hosted_fused"),
    "native_split_over_fused": ("native_split", "native_fused"),
    "fused_native_over_hosted": ("native_fused", "hosted_fused"),
    "split_native_over_hosted": ("native_split", "hosted_split"),
}


def get_series_config(series: str) -> dict[str, Any]:
    cfg = SERIES_CONFIG.get(series)
    if cfg is None:
        raise ValueError(f"Unsupported benchmark series: {series!r}")
    return cfg


def stages_for(series: str) -> dict[str, list[str]]:
    fused = get_series_config(series)["fused_stages"]
    return {
        "ghc": ["ghc-o2-cold"],
        "hosted_fused": fused,
        "native_fused": fused,
        "hosted_split": ["hosted-cold-build"],
        "native_split": ["native-cold-build"],
    }


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{64}", value))


def _artifact_positive(artifacts: Any, key: str, *, need_count: bool = False) -> bool:
    if not isinstance(artifacts, dict):
        return False
    art = artifacts.get(key)
    if not isinstance(art, dict):
        return False
    size = art.get("bytes")
    if type(size) is not int or size <= 0:
        return False
    if need_count:
        count = art.get("count")
        if type(count) is not int or count <= 0:
            return False
    return True


def _stage_suffixes(run: dict[str, Any], *, fused: bool) -> list[str]:
    stages = run.get("stages")
    if not isinstance(stages, list):
        return []
    out: list[str] = []
    for stage in stages:
        if not isinstance(stage, dict) or not isinstance(stage.get("name"), str):
            return []
        name = stage["name"]
        out.append(name.rsplit(":", 1)[-1] if fused else name)
    return out


def _valid_split_projection(proj: Any) -> bool:
    if not isinstance(proj, dict):
        return False
    if proj.get("schema") != "frozen-split-projection-v2" or proj.get("profile") != "compact-gc":
        return False
    return all(_is_sha256(proj.get(field)) for field in SPLIT_PROJECTION_DIGEST_FIELDS)


def _check_common_host(host: Any, *, require_explicit_linux: bool) -> None:
    if not isinstance(host, dict):
        raise ValueError("Invalid or missing host metadata")
    if "cpu_model" in host:
        raise ValueError("Host metadata contains disallowed cpu_model field")
    platform = host.get("platform")
    if isinstance(platform, str) and any(tag in platform.lower() for tag in ("darwin", "macos")):
        raise ValueError("Only Linux host reports are accepted")
    if require_explicit_linux:
        if host.get("os") != "linux" or host.get("machine") != "x86_64" or host.get("scheduling") != "linux-affinity":
            raise ValueError("mlf-ncg requires explicit Linux x86_64 linux-affinity host metadata")
        cpu = host.get("cpu_pinned")
        if type(cpu) is not int or cpu < 0:
            raise ValueError("mlf-ncg requires non-negative integer host.cpu_pinned")
    else:
        if "os" in host and host["os"] != "linux":
            raise ValueError("Only Linux host.os is accepted")
        if "scheduling" in host and host["scheduling"] != "linux-affinity":
            raise ValueError("Only linux-affinity host.scheduling is accepted")
        if "machine" in host and host["machine"] != "x86_64":
            raise ValueError("Only x86_64 host.machine is accepted")


def validate_series_report(
    report: dict[str, Any],
    series: str,
    *,
    from_dispatch: bool = False,
    config: dict[str, Any] | None = None,
) -> None:
    """Validate structured backend, stage, artifact, and host semantics for a series."""
    get_series_config(series)
    if config is None:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if report.get("backend_matrix_requested") or "backend_matrix" in report:
        raise ValueError("Backend matrix reports are not accepted for trend series")

    head_prod = report.get("head_producer")
    native_prod = report.get("native_producer")
    cold_a = report.get("cold_build_a_ghc")
    cold_head = report.get("cold_build_head_hosted_mlf")
    cold_native = report.get("cold_build_head_native_mlf")
    if not isinstance(head_prod, dict) or not isinstance(cold_head, dict):
        raise ValueError("Missing head_producer or cold_build_head_hosted_mlf")
    if native_prod is not None and not isinstance(native_prod, dict):
        raise ValueError("Invalid native_producer metadata")
    if cold_native is not None and not isinstance(cold_native, dict):
        raise ValueError("Invalid cold_build_head_native_mlf metadata")

    matrix = report.get("matrix")
    has_matrix = "matrix" in report
    cohort_ghc = None
    if has_matrix:
        if (not isinstance(matrix, dict)
                or not isinstance(matrix.get("rounds"), list)
                or len(matrix["rounds"]) != 1
                or not isinstance(matrix["rounds"][0], dict)
                or not isinstance(matrix["rounds"][0].get("head"), dict)):
            raise ValueError("Invalid matrix structure")
        cohort_ghc = matrix["rounds"][0].get("ghc")
        head_lanes = matrix["rounds"][0]["head"]
    else:
        head_lanes = {}

    if "host" in report or has_matrix or series == "mlf-ncg":
        _check_common_host(report.get("host"), require_explicit_linux=(series == "mlf-ncg"))

    containers: list[tuple[str, dict[str, Any]]] = [
        ("report", report),
        ("head_producer", head_prod),
        ("cold_build_head_hosted_mlf", cold_head),
    ]
    if isinstance(cold_a, dict):
        containers.append(("cold_build_a_ghc", cold_a))
    if isinstance(native_prod, dict):
        containers.append(("native_producer", native_prod))
    if isinstance(cold_native, dict):
        containers.append(("cold_build_head_native_mlf", cold_native))
    if isinstance(cohort_ghc, dict):
        containers.append(("matrix.ghc", cohort_ghc))
    for lane_key, lane_run in head_lanes.items():
        if isinstance(lane_run, dict):
            containers.append((f"matrix.head.{lane_key}", lane_run))

    # Universal check: every semantic backend/tool field present anywhere must match series.
    for label, obj in containers:
        if obj.get("ncg") is not None or obj.get("seed_ncg") is not None:
            raise ValueError(f"{series} series rejects external NCG tool metadata on {label}")
        for key in SEMANTIC_BACKEND_KEYS:
            if key in obj and obj[key] != series:
                raise ValueError(f"{series} series rejects {label}.{key}={obj[key]!r}")

    if series == "llvm":
        if "cross_seed_llvm" in report:
            raise ValueError("llvm series rejects cross_seed_llvm metadata")
        if "pinned_codegen" in report:
            raise ValueError("llvm series rejects pinned_codegen metadata")
        explicit = any(any(k in obj for k in EXPLICIT_AXIS_KEYS) for _, obj in containers)
        if explicit and has_matrix:
            if head_prod.get("output_backend") != "llvm":
                raise ValueError("LLVM matrix series requires head_producer.output_backend == 'llvm'")
            if (not isinstance(native_prod, dict)
                    or native_prod.get("seed_backend") != "llvm"
                    or native_prod.get("output_backend") != "llvm"):
                raise ValueError("LLVM matrix series requires native_producer seed/output backend == 'llvm'")
            if cold_head.get("output_backend") != "llvm":
                raise ValueError("LLVM matrix series requires cold_build_head_hosted_mlf.output_backend == 'llvm'")
            if cold_native is not None and cold_native.get("output_backend") != "llvm":
                raise ValueError("LLVM matrix series requires cold_build_head_native_mlf.output_backend == 'llvm'")
            for lane_key, lane_run in head_lanes.items():
                if not isinstance(lane_run, dict):
                    raise ValueError(f"Invalid matrix lane metadata for {lane_key}")
                if lane_run.get("status") == "passed" and lane_run.get("output_backend") != "llvm":
                    raise ValueError(f"LLVM matrix series requires {lane_key}.output_backend == 'llvm'")
        elif explicit:
            # Non-matrix benchmark.py A+B / A+B+C writes output_backend on runs, not head_producer.
            if cold_head.get("output_backend") != "llvm":
                raise ValueError("Modern LLVM A+B run requires cold_build_head_hosted_mlf.output_backend == 'llvm'")
            if cold_native is not None:
                if (not isinstance(native_prod, dict)
                        or native_prod.get("seed_backend") != "llvm"
                        or native_prod.get("output_backend") != "llvm"
                        or cold_native.get("output_backend") != "llvm"):
                    raise ValueError("Modern LLVM A+B+C run requires native producer and split output_backend == 'llvm'")

        def check_llvm_fused(label: str, run: dict[str, Any]) -> None:
            if run.get("stages") is not None:
                if _stage_suffixes(run, fused=True) != FUSED_STAGES_LLVM:
                    raise ValueError(f"LLVM series rejects non-LLVM fused stages on {label}")
            artifacts = run.get("artifacts") if isinstance(run.get("artifacts"), dict) else {}
            if "objects" in artifacts:
                raise ValueError(f"LLVM series rejects split objects artifact on {label}")
            # Note: LLVM fused runs legitimately contain program_o alongside program_ll.
            if explicit and not _artifact_positive(artifacts, "program_ll"):
                raise ValueError(f"Modern LLVM fused run {label} requires positive program_ll artifact")

        def check_llvm_split(label: str, run: dict[str, Any]) -> None:
            artifacts = run.get("artifacts") if isinstance(run.get("artifacts"), dict) else {}
            if "objects" in artifacts:
                raise ValueError(f"LLVM series rejects objects artifact on split lane {label}")
            if explicit and not _artifact_positive(artifacts, "llvm", need_count=True):
                raise ValueError(f"Modern LLVM split run {label} requires positive llvm artifact")

        check_llvm_fused("cold_build_head_hosted_mlf", cold_head)
        if cold_native is not None:
            check_llvm_split("cold_build_head_native_mlf", cold_native)
        for lane_key, lane_run in head_lanes.items():
            if not isinstance(lane_run, dict) or lane_run.get("status") != "passed":
                continue
            if lane_key.endswith("_fused"):
                check_llvm_fused(lane_key, lane_run)
            elif lane_key.endswith("_split"):
                check_llvm_split(lane_key, lane_run)
        return

    # series == "mlf-ncg"
    expected_proj = config.get("split_projection")
    if not _valid_split_projection(expected_proj):
        raise ValueError("Missing or invalid authoritative split_projection in config.json")
    expected_crates = config["frozen_source"]["crate_count"]
    if type(expected_crates) is not int or expected_crates <= 0:
        raise ValueError("Invalid authoritative frozen_source.crate_count in config.json")

    if not has_matrix:
        raise ValueError("mlf-ncg series requires a full frozen-matrix-v1 report")
    if not isinstance(native_prod, dict):
        raise ValueError("mlf-ncg series requires native_producer metadata")
    if head_prod.get("output_backend") != "mlf-ncg":
        raise ValueError("mlf-ncg series requires head_producer.output_backend == 'mlf-ncg'")
    if native_prod.get("seed_backend") != "mlf-ncg" or native_prod.get("output_backend") != "mlf-ncg":
        raise ValueError("mlf-ncg series requires native_producer seed/output backend == 'mlf-ncg'")

    if head_lanes.keys() != ENDPOINTS.keys():
        raise ValueError("mlf-ncg series requires all four matrix lanes")
    for lane_key in ENDPOINTS:
        lane_run = head_lanes[lane_key]
        if not isinstance(lane_run, dict):
            raise ValueError(f"Invalid matrix lane metadata for {lane_key}")
        if lane_run.get("status") != "passed" or lane_run.get("passed") is not True:
            raise ValueError(f"mlf-ncg series requires all four lanes to pass ({lane_key})")
        if lane_run.get("output_backend") != "mlf-ncg":
            raise ValueError(f"mlf-ncg series requires {lane_key}.output_backend == 'mlf-ncg'")
        artifacts = lane_run.get("artifacts") if isinstance(lane_run.get("artifacts"), dict) else {}
        if lane_key.endswith("_fused"):
            if _stage_suffixes(lane_run, fused=True) != FUSED_STAGES_NCG:
                raise ValueError(f"mlf-ncg series requires {FUSED_STAGES_NCG} stages on {lane_key}")
            if (not _artifact_positive(artifacts, "emlf")
                    or not _artifact_positive(artifacts, "program_o")
                    or "program_ll" in artifacts
                    or "llvm" in artifacts
                    or "objects" in artifacts):
                raise ValueError(f"mlf-ncg fused lane {lane_key} requires emlf + program_o without LLVM IR")
        else:
            expected_stage = ["hosted-cold-build" if lane_key == "hosted_split" else "native-cold-build"]
            if _stage_suffixes(lane_run, fused=False) != expected_stage:
                raise ValueError(f"mlf-ncg series requires {expected_stage} stage on {lane_key}")
            if (not _artifact_positive(artifacts, "emlf")
                    or not _artifact_positive(artifacts, "objects", need_count=True)
                    or artifacts["objects"]["count"] != expected_crates
                    or "llvm" in artifacts
                    or "program_ll" in artifacts):
                raise ValueError(
                    f"mlf-ncg split lane {lane_key} requires emlf + objects (count={expected_crates}) without LLVM IR"
                )

    if from_dispatch:
        if report.get("split_projection") != expected_proj:
            raise ValueError("mlf-ncg dispatch split_projection does not match authoritative frozen config")
        for split_key in ("hosted_split", "native_split"):
            lane_proj = head_lanes[split_key].get("split_projection")
            if lane_proj is not None and lane_proj != expected_proj:
                raise ValueError(f"mlf-ncg split_projection mismatch on {split_key}")
    else:
        if "split_projection" in report and report["split_projection"] != expected_proj:
            raise ValueError("mlf-ncg top-level split_projection does not match authoritative frozen config")
        for split_key in ("hosted_split", "native_split"):
            if head_lanes[split_key].get("split_projection") != expected_proj:
                raise ValueError(f"mlf-ncg local report {split_key}.split_projection does not match authoritative frozen config")

    if "cross_seed_llvm" in report:
        _validate_cross_seed_llvm(
            report["cross_seed_llvm"],
            expected_crates=expected_crates,
            expected_proj=expected_proj,
            from_dispatch=from_dispatch,
        )
    if "pinned_codegen" in report:
        _validate_pinned_codegen(report["pinned_codegen"])


def _validate_cross_seed_llvm(
    cross: Any,
    *,
    expected_crates: int,
    expected_proj: dict[str, Any],
    from_dispatch: bool,
) -> None:
    if not isinstance(cross, dict):
        raise ValueError("Invalid cross_seed_llvm metadata")
    if cross.get("seed_backend") != "llvm" or cross.get("output_backend") != "mlf-ncg":
        raise ValueError("cross_seed_llvm requires seed_backend=='llvm' and output_backend=='mlf-ncg'")
    if cross.get("ncg") is not None or cross.get("seed_ncg") is not None:
        raise ValueError("cross_seed_llvm rejects external NCG tool metadata")
    prod = cross.get("native_producer")
    if not isinstance(prod, dict):
        raise ValueError("cross_seed_llvm requires native_producer metadata")
    if prod.get("seed_backend") != "llvm" or prod.get("output_backend") != "mlf-ncg":
        raise ValueError("cross_seed_llvm.native_producer requires seed_backend=='llvm' and output_backend=='mlf-ncg'")
    if prod.get("ncg") is not None or prod.get("seed_ncg") is not None:
        raise ValueError("cross_seed_llvm.native_producer rejects external NCG tool metadata")
    lanes = cross.get("lanes")
    if not isinstance(lanes, dict) or set(lanes.keys()) != {"native_fused", "native_split"}:
        raise ValueError("cross_seed_llvm requires exactly native_fused and native_split lanes")
    for lane_key in ("native_fused", "native_split"):
        lane_run = lanes[lane_key]
        if not isinstance(lane_run, dict):
            raise ValueError(f"Invalid cross_seed_llvm lane metadata for {lane_key}")
        if lane_run.get("ncg") is not None or lane_run.get("seed_ncg") is not None:
            raise ValueError(f"cross_seed_llvm.{lane_key} rejects external NCG tool metadata")
        if lane_run.get("status") != "passed" or lane_run.get("passed") is not True:
            raise ValueError(f"cross_seed_llvm requires {lane_key} to pass")
        if lane_run.get("output_backend") != "mlf-ncg":
            raise ValueError(f"cross_seed_llvm.{lane_key} requires output_backend=='mlf-ncg'")
        artifacts = lane_run.get("artifacts") if isinstance(lane_run.get("artifacts"), dict) else {}
        if lane_key == "native_fused":
            if _stage_suffixes(lane_run, fused=True) != FUSED_STAGES_NCG:
                raise ValueError(f"cross_seed_llvm.native_fused requires {FUSED_STAGES_NCG} stages")
            if (not _artifact_positive(artifacts, "emlf")
                    or not _artifact_positive(artifacts, "program_o")
                    or "program_ll" in artifacts
                    or "llvm" in artifacts
                    or "objects" in artifacts):
                raise ValueError("cross_seed_llvm.native_fused requires emlf + program_o without LLVM IR")
        else:
            if _stage_suffixes(lane_run, fused=False) != ["native-cold-build"]:
                raise ValueError("cross_seed_llvm.native_split requires ['native-cold-build'] stage")
            if (not _artifact_positive(artifacts, "emlf")
                    or not _artifact_positive(artifacts, "objects", need_count=True)
                    or artifacts["objects"]["count"] != expected_crates
                    or "llvm" in artifacts
                    or "program_ll" in artifacts):
                raise ValueError(
                    f"cross_seed_llvm.native_split requires emlf + objects (count={expected_crates}) without LLVM IR"
                )
            lane_proj = lane_run.get("split_projection")
            if (from_dispatch and lane_proj is not None and lane_proj != expected_proj) or (
                not from_dispatch and lane_proj != expected_proj
            ):
                raise ValueError("cross_seed_llvm.native_split split_projection does not match authoritative frozen config")


def _build_cross_seed_llvm_metrics(
    report: dict[str, Any],
    *,
    ghc_wall_s: float,
    ncg_matrix: dict[str, Any],
) -> dict[str, Any] | None:
    cross = report.get("cross_seed_llvm")
    if not isinstance(cross, dict):
        return None
    lanes_out: dict[str, Any] = {}
    for lane_key in ("native_fused", "native_split"):
        run = cross["lanes"][lane_key]
        artifacts = run.get("artifacts") or {}
        wall = float(run["wall_seconds"])
        gc_raw = run.get("gc")
        gc_out = None
        if isinstance(gc_raw, dict):
            obs = gc_raw.get("observed_allocated_bytes_at_collections")
            gc_out = {
                "observed_allocated_gib": bytes_to_gib(int(obs)) if obs is not None else None,
                "complete_collection_seconds": safe_round(gc_raw.get("complete_collection_seconds")),
                "world_stopped_seconds": safe_round(gc_raw.get("world_stopped_seconds")),
                "peak_heap_mib": bytes_to_mib(int(gc_raw["peak_heap_bytes"])) if gc_raw.get("peak_heap_bytes") is not None else None,
                "collection_count": gc_raw.get("collection_count"),
            }
        lanes_out[lane_key] = {
            "endpoint": run.get("endpoint"),
            "producer_sha256": run.get("producer_sha256"),
            "wall_s": safe_round(wall),
            "cpu_s": safe_round(run.get("cpu_seconds")),
            "ratio_over_ghc_wall": round(wall / ghc_wall_s, 6) if ghc_wall_s > 0 else None,
            "peak_rss_mib": bytes_to_mib(run.get("peak_rss_bytes")),
            "sampled_process_tree_peak_rss_mib": bytes_to_mib(run.get("sampled_process_tree_peak_rss_bytes")),
            "binary_mib": bytes_to_mib((artifacts.get("emlf") or {}).get("bytes")),
            "program_o_mib": bytes_to_mib((artifacts.get("program_o") or {}).get("bytes")),
            "objects_mib": bytes_to_mib((artifacts.get("objects") or {}).get("bytes")),
            "gc": gc_out,
        }
    ncg_fused = ncg_matrix["lanes"]["native_fused"]["wall_s"]
    ncg_split = ncg_matrix["lanes"]["native_split"]["wall_s"]
    llvm_fused = lanes_out["native_fused"]["wall_s"]
    llvm_split = lanes_out["native_split"]["wall_s"]
    return {
        "seed_backend": "llvm",
        "output_backend": "mlf-ncg",
        "setup_wall_s": safe_round((cross.get("native_producer") or {}).get("setup_wall_seconds")),
        "lanes": lanes_out,
        "ratios": {
            "fused_ncg_seed_over_llvm_seed": round(ncg_fused / llvm_fused, 6) if ncg_fused and llvm_fused else None,
            "split_ncg_seed_over_llvm_seed": round(ncg_split / llvm_split, 6) if ncg_split and llvm_split else None,
        },
    }


PINNED_CODEGEN_SEEDS = ("ghc_seed", "llvm_seed", "ncg_seed")


def _validate_pinned_codegen(pinned: Any) -> None:
    if not isinstance(pinned, dict):
        raise ValueError("Invalid pinned_codegen metadata")
    if pinned.get("schema") != "pinned-codegen-v1":
        raise ValueError(f"Unsupported pinned_codegen schema: {pinned.get('schema')!r}")
    pin_commit = pinned.get("pin_commit")
    if not isinstance(pin_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", pin_commit):
        raise ValueError("pinned_codegen requires a 40-char hex pin_commit")
    if pinned.get("output_backend") != "mlf-ncg":
        raise ValueError("pinned_codegen requires output_backend=='mlf-ncg'")
    if pinned.get("ncg") is not None or pinned.get("seed_ncg") is not None:
        raise ValueError("pinned_codegen rejects external NCG tool metadata")
    lanes = pinned.get("lanes")
    if not isinstance(lanes, dict) or set(lanes.keys()) != set(PINNED_CODEGEN_SEEDS):
        raise ValueError("pinned_codegen requires exactly ghc_seed, llvm_seed, and ncg_seed lanes")
    for seed_key in PINNED_CODEGEN_SEEDS:
        lane_run = lanes[seed_key]
        if not isinstance(lane_run, dict):
            raise ValueError(f"Invalid pinned_codegen lane metadata for {seed_key}")
        if lane_run.get("ncg") is not None or lane_run.get("seed_ncg") is not None:
            raise ValueError(f"pinned_codegen.{seed_key} rejects external NCG tool metadata")
        if lane_run.get("status") != "passed" or lane_run.get("passed") is not True:
            raise ValueError(f"pinned_codegen requires {seed_key} to pass")
        if lane_run.get("commit_sha") != pin_commit:
            raise ValueError(f"pinned_codegen.{seed_key} commit_sha must match pin_commit")
        if lane_run.get("output_backend") != "mlf-ncg":
            raise ValueError(f"pinned_codegen.{seed_key} requires output_backend=='mlf-ncg'")
        if _stage_suffixes(lane_run, fused=True) != FUSED_STAGES_NCG:
            raise ValueError(f"pinned_codegen.{seed_key} requires {FUSED_STAGES_NCG} stages")
        artifacts = lane_run.get("artifacts") if isinstance(lane_run.get("artifacts"), dict) else {}
        if (not _artifact_positive(artifacts, "emlf")
                or not _artifact_positive(artifacts, "program_o")
                or "program_ll" in artifacts
                or "llvm" in artifacts
                or "objects" in artifacts):
            raise ValueError(f"pinned_codegen.{seed_key} requires emlf + program_o without LLVM IR")
        wall = lane_run.get("wall_seconds")
        if isinstance(wall, bool) or not isinstance(wall, (int, float)) or float(wall) <= 0:
            raise ValueError(f"pinned_codegen.{seed_key} requires positive wall_seconds")


def _build_pinned_codegen_metrics(report: dict[str, Any]) -> dict[str, Any] | None:
    pinned = report.get("pinned_codegen")
    if not isinstance(pinned, dict):
        return None
    lanes_out: dict[str, Any] = {}
    for seed_key in PINNED_CODEGEN_SEEDS:
        run = pinned["lanes"][seed_key]
        artifacts = run.get("artifacts") or {}
        wall = float(run["wall_seconds"])
        gc_raw = run.get("gc")
        gc_out = None
        if isinstance(gc_raw, dict):
            obs = gc_raw.get("observed_allocated_bytes_at_collections")
            gc_out = {
                "observed_allocated_gib": bytes_to_gib(int(obs)) if obs is not None else None,
                "complete_collection_seconds": safe_round(gc_raw.get("complete_collection_seconds")),
                "world_stopped_seconds": safe_round(gc_raw.get("world_stopped_seconds")),
                "peak_heap_mib": bytes_to_mib(int(gc_raw["peak_heap_bytes"])) if gc_raw.get("peak_heap_bytes") is not None else None,
                "collection_count": gc_raw.get("collection_count"),
            }
        lanes_out[seed_key] = {
            "endpoint": run.get("endpoint"),
            "producer_sha256": run.get("producer_sha256"),
            "wall_s": safe_round(wall),
            "cpu_s": safe_round(run.get("cpu_seconds")),
            "peak_rss_mib": bytes_to_mib(run.get("peak_rss_bytes")),
            "sampled_process_tree_peak_rss_mib": bytes_to_mib(run.get("sampled_process_tree_peak_rss_bytes")),
            "binary_mib": bytes_to_mib((artifacts.get("emlf") or {}).get("bytes")),
            "program_o_mib": bytes_to_mib((artifacts.get("program_o") or {}).get("bytes")),
            "gc": gc_out,
        }
    w_ghc = lanes_out["ghc_seed"]["wall_s"]
    w_llvm = lanes_out["llvm_seed"]["wall_s"]
    w_ncg = lanes_out["ncg_seed"]["wall_s"]
    setup = pinned.get("setup_wall_seconds") if isinstance(pinned.get("setup_wall_seconds"), dict) else {}
    return {
        "schema": pinned["schema"],
        "pin_commit": pinned["pin_commit"],
        "pin_commit_short": pinned["pin_commit"][:7],
        "pin_source_tree_sha256": pinned.get("pin_source_tree_sha256"),
        "pin_runtime_tree_sha256": pinned.get("pin_runtime_tree_sha256"),
        "compiler_runtime_tree_sha256": pinned.get("compiler_runtime_tree_sha256"),
        "output_backend": "mlf-ncg",
        "setup_wall_s": {k: safe_round(setup.get(k)) for k in PINNED_CODEGEN_SEEDS},
        "lanes": lanes_out,
        "ratios": {
            "ncg_over_llvm_wall": round(w_ncg / w_llvm, 6) if w_ncg and w_llvm else None,
            "ncg_over_ghc_wall": round(w_ncg / w_ghc, 6) if w_ncg and w_ghc else None,
            "llvm_over_ghc_wall": round(w_llvm / w_ghc, 6) if w_llvm and w_ghc else None,
        },
    }


def bytes_to_mib(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / MIB, 2)


def bytes_to_gib(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / GIB, 3)


def safe_round(value: float | int | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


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


def build_native_metrics(
    report: dict[str, Any],
    *,
    ghc_wall_s: float,
    hosted_wall_s: float,
    benchmark_dir: Path | None,
    series: str = "llvm",
) -> dict[str, Any] | None:
    cold_native = report.get("cold_build_head_native_mlf")
    if not isinstance(cold_native, dict):
        return None

    ratios = report.get("ratios") or {}
    native_prod = report.get("native_producer") or {}
    artifacts = cold_native.get("artifacts") or {}
    emlf_art = artifacts.get("emlf") or {}
    llvm_art = artifacts.get("llvm") or {}
    objects_art = artifacts.get("objects") or {}
    gc_raw = cold_native.get("gc") or {}

    native_wall_s = round(float(cold_native["wall_seconds"]), 4)
    ratio_over_ghc = (
        round(float(ratios["head_native_mlf_over_ghc_wall"]), 4)
        if ratios.get("head_native_mlf_over_ghc_wall") is not None
        else (round(native_wall_s / ghc_wall_s, 4) if ghc_wall_s > 0 else None)
    )
    ratio_over_hosted = round(native_wall_s / hosted_wall_s, 4) if hosted_wall_s > 0 else None

    native_bin_bytes = emlf_art.get("bytes")
    native_cold_dir_bytes = cold_native.get("cold_dir_bytes")
    if benchmark_dir is not None and benchmark_dir.is_dir():
        cold_c_dir = benchmark_dir / "cold-c-head-native-mlf"
        if native_bin_bytes is None:
            native_bin_bytes = file_size_or_none(cold_c_dir / "products" / "bin" / "emlf")
        if series == "llvm" or cold_c_dir.is_dir():
            native_cold_dir_bytes = dir_total_bytes_or_none(cold_c_dir)

    llvm_bytes = None if series == "mlf-ncg" else llvm_art.get("bytes")
    llvm_count = None if series == "mlf-ncg" else llvm_art.get("count")
    peak_rss_bytes = int(cold_native["peak_rss_bytes"])
    sampled_rss_bytes = cold_native.get("sampled_process_tree_peak_rss_bytes")
    obs_alloc_bytes = gc_raw.get("observed_allocated_bytes_at_collections")
    peak_heap_bytes = gc_raw.get("peak_heap_bytes")

    result = {
        "passed": bool(cold_native.get("passed", True)),
        "wall_s": native_wall_s,
        "cpu_s": round(float(cold_native["cpu_seconds"]), 4),
        "user_s": safe_round(cold_native.get("user_seconds")),
        "system_s": safe_round(cold_native.get("system_seconds")),
        "ratio_over_ghc_wall": ratio_over_ghc,
        "ratio_over_hosted_wall": ratio_over_hosted,
        "setup_wall_s": safe_round(native_prod.get("setup_wall_seconds")),
        "peak_rss_bytes": peak_rss_bytes,
        "peak_rss_mib": bytes_to_mib(peak_rss_bytes),
        "sampled_process_tree_peak_rss_mib": bytes_to_mib(
            int(sampled_rss_bytes) if sampled_rss_bytes is not None else None
        ),
        "binary_bytes": native_bin_bytes,
        "binary_mib": bytes_to_mib(native_bin_bytes),
        "llvm_bytes": llvm_bytes,
        "llvm_mib": bytes_to_mib(llvm_bytes),
        "llvm_file_count": llvm_count,
        "cold_dir_bytes": native_cold_dir_bytes,
        "cold_dir_mib": bytes_to_mib(native_cold_dir_bytes),
        "gc": {
            "measurement": gc_raw.get("measurement"),
            "allocation_is_lower_bound": bool(gc_raw.get("allocation_is_lower_bound", True)),
            "observed_allocated_bytes": int(obs_alloc_bytes) if obs_alloc_bytes is not None else None,
            "observed_allocated_gib": bytes_to_gib(
                int(obs_alloc_bytes) if obs_alloc_bytes is not None else None
            ),
            "collection_count": gc_raw.get("collection_count"),
            "complete_collection_seconds": safe_round(gc_raw.get("complete_collection_seconds")),
            "world_stopped_seconds": safe_round(gc_raw.get("world_stopped_seconds")),
            "peak_heap_mib": bytes_to_mib(
                int(peak_heap_bytes) if peak_heap_bytes is not None else None
            ),
            "stream_count": gc_raw.get("stream_count"),
            "compiler_stream_count": gc_raw.get("compiler_stream_count"),
            "manager_stream_count": gc_raw.get("manager_stream_count"),
        },
    }
    if series == "mlf-ncg":
        objects_bytes = objects_art.get("bytes")
        result["objects_bytes"] = objects_bytes
        result["objects_mib"] = bytes_to_mib(objects_bytes)
        result["objects_file_count"] = objects_art.get("count")
    return result


def check_recorded_stats(report: dict[str, Any], *, series: str = "llvm") -> None:
    """Check optional A/B/C observations before rounding or coercing to int."""
    def check(obj, fields):
        for field in fields.split():
            value = (obj or {}).get(field)
            if value is None:
                continue
            types = (int, float) if field.endswith("_seconds") else (int,)
            if type(value) not in types or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid benchmark statistic: {field}")

    ghc = report["cold_build_a_ghc"]
    hosted = report["cold_build_head_hosted_mlf"]
    native = report.get("cold_build_head_native_mlf") or {}
    check(report.get("head_producer"), "emlf_bytes")
    check(report.get("native_producer"), "setup_wall_seconds")
    for run in (ghc, hosted):
        check(run.get("rts"), "bytes_allocated max_live_bytes")
    native_arts = ("emlf", "objects") if series == "mlf-ncg" else ("emlf", "llvm")
    for run, names in ((ghc, ("emlf",)), (hosted, ("emlf", "program_ll", "program_o")), (native, native_arts)):
        for name in names:
            check((run.get("artifacts") or {}).get(name), "bytes count" if name in ("llvm", "objects") else "bytes")
    if series == "mlf-ncg" and "matrix" in report:
        head = report["matrix"]["rounds"][0]["head"]
        for lane_key, run in head.items():
            names = ("emlf", "program_o") if lane_key.endswith("_fused") else ("emlf", "objects")
            for name in names:
                check((run.get("artifacts") or {}).get(name), "bytes count" if name == "objects" else "bytes")
    check(hosted, "cold_dir_bytes emlf_peak_rss_bytes")
    check(native, "cold_dir_bytes user_seconds system_seconds")
    check(native.get("gc"), "observed_allocated_bytes_at_collections collection_count peak_heap_bytes "
          "complete_collection_seconds world_stopped_seconds stream_count compiler_stream_count manager_stream_count")


def check_measurements(run: dict[str, Any], cpu: int, key: str, *, series: str = "llvm") -> None:
    def positive(x):
        return type(x) in (int, float) and math.isfinite(x) and x > 0

    stages = run.get("stages") or []
    names = [s["name"] for s in stages]
    if key.endswith("_fused"):
        names = [name.rsplit(":", 1)[-1] for name in names]
    if names != stages_for(series)[key]:
        raise ValueError(f"Unexpected build stages for {key}")
    if (run.get("passed") is not True or run.get("status") != "passed"
            or type(run.get("jobs")) is not int or run["jobs"] != 1
            or type(run.get("cpu_pinned")) is not int or run["cpu_pinned"] != cpu
            or not positive(run.get("wall_seconds")) or not positive(run.get("cpu_seconds"))
            or any(type(run.get(k)) is not int or run[k] <= 0
                   for k in ("peak_rss_bytes", "sampled_process_tree_peak_rss_bytes"))
            or any(type(s.get("wall_seconds")) not in (int, float) or s["wall_seconds"] < 0 for s in stages)
            or round(sum(s["wall_seconds"] for s in stages), 6) != run["wall_seconds"]):
        raise ValueError("Invalid matrix measurements")


def build_matrix_metrics(report: dict[str, Any], *, series: str = "llvm") -> dict[str, Any]:
    """Keep one matched round intact. Never source missing legs from other runs."""
    matrix = report["matrix"]
    if (matrix.get("schema") != "frozen-matrix-v1"
            or type(matrix.get("repeats")) is not int or matrix["repeats"] != 1
            or len(matrix["rounds"]) != 1):
        raise ValueError("Expected one frozen-matrix-v1 trend round")
    cohort = matrix["rounds"][0]
    ghc, head = cohort["ghc"], cohort["head"]
    if ("base" in cohort or cohort.get("order") != TREND_ORDER or ghc != report["cold_build_a_ghc"]
            or head.get("hosted_fused") != report["cold_build_head_hosted_mlf"]
            or head.get("native_split") != report["cold_build_head_native_mlf"]):
        raise ValueError("Matrix cohort disagrees with trend report")
    cpu = report["host"]["cpu_pinned"]
    if type(cpu) is not int or cpu < 0 or ghc.get("reused_modules", 0) != 0:
        raise ValueError("Invalid matrix GHC reference")
    check_measurements(ghc, cpu, "ghc", series=series)

    lanes = {}
    producers = {}
    times = {}
    runtime = head["hosted_fused"].get("runtime_sha256")
    if not re.fullmatch("[a-f0-9]{64}", runtime or ""):
        raise ValueError("Missing or invalid runtime digest")
    for key, endpoint in ENDPOINTS.items():
        run = head.get(key, {"status": "missing", "endpoint": endpoint})
        status = run["status"]
        if run.get("endpoint") != endpoint:
            raise ValueError(f"Unexpected endpoint for {key}")
        lane = lanes[key] = {"status": status, "endpoint": endpoint}
        if status != "passed":
            if series == "mlf-ncg" or key in ("hosted_fused", "native_split") or status not in (
                "failed", "timeout", "unsupported", "missing"
            ):
                raise ValueError(f"Unexpected status for {key}: {status}")
            lane["error"] = str(run.get("error") or "")[:300]
            continue
        check_measurements(run, cpu, key, series=series)
        if (run.get("commit_sha") != report["head_sha"] or run.get("runtime_sha256") != runtime
                or type(run.get("reused_groups")) is not int or run["reused_groups"] != 0
                or type(run.get("fresh_groups")) is not int or run["fresh_groups"] <= 0):
            raise ValueError(f"Unmatched or invalid matrix lane: {key}")
        producer = key.split("_")[0]
        digest = run["producer_sha256"]
        if (not re.fullmatch("[a-f0-9]{64}", digest)
                or producers.setdefault(producer, digest) != digest):
            raise ValueError(f"Producer mismatch for {key}")
        wall = times[key] = run["wall_seconds"]
        lane.update(
            producer_sha256=digest,
            wall_s=safe_round(wall),
            ratio_over_ghc_wall=round(wall / ghc["wall_seconds"], 6),
            cpu_s=safe_round(run["cpu_seconds"]),
            peak_rss_mib=bytes_to_mib(run["peak_rss_bytes"]),
            sampled_process_tree_peak_rss_mib=bytes_to_mib(run["sampled_process_tree_peak_rss_bytes"]),
            stages=[{"name": s["name"], "wall_s": safe_round(s["wall_seconds"])}
                    for s in run["stages"]],
        )
    if producers["native"] == producers["hosted"]:
        raise ValueError("Native and hosted producers must be distinct")
    result = {
        "order": cohort["order"],
        "cpu_pinned": cpu,
        "runtime_sha256": runtime,
        "ghc_sampled_process_tree_peak_rss_mib": bytes_to_mib(ghc.get("sampled_process_tree_peak_rss_bytes")),
        "workload_tree_sha256": report["frozen_source"]["workload_tree_sha256"],
        "lanes": lanes,
        "ratios": {
            key: round(times[a] / times[b], 6) if a in times and b in times else None
            for key, (a, b) in PAIRS.items()
        },
    }
    if series == "mlf-ncg":
        result["backend"] = "mlf-ncg"
        result["seed_backend"] = "mlf-ncg"
        result["output_backend"] = "mlf-ncg"
    return result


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
    native_backfill_error: str = "",
    series: str = "llvm",
    from_dispatch: bool = False,
) -> dict[str, Any]:
    get_series_config(series)
    if report.get("schema") != "frozen-build-report-v1":
        raise ValueError(f"Unsupported report schema: {report.get('schema')!r}")
    if report.get("complete") is not True:
        raise ValueError(f"Benchmark report is incomplete: error={report.get('error')!r}")
    if series == "mlf-ncg" and native_backfill_error:
        raise ValueError("mlf-ncg series does not support native_backfill_error")

    head_sha = str(report["head_sha"])
    cold_a = report["cold_build_a_ghc"]
    cold_head = report["cold_build_head_hosted_mlf"]
    ratios = report.get("ratios") or {}
    frozen_src = report.get("frozen_source") or {}
    head_prod = report.get("head_producer") or {}
    evaluation = report.get("evaluation") or {}

    # The checked-in fallback harness pins the historical dashboard workload.
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if (report.get("mode") != "trend" or report.get("base_sha") or report.get("error")
            or evaluation.get("passed") is not True
            or head_prod.get("ghc_version") != config["environment"]["ghc_version"]
            or any(frozen_src.get(k) != v for k, v in config["frozen_source"].items())):
        raise ValueError("Expected a passing trend for the pinned Frozen MLF workload")

    validate_series_report(report, series, from_dispatch=from_dispatch, config=config)
    check_recorded_stats(report, series=series)
    matrix = build_matrix_metrics(report, series=series) if "matrix" in report else None
    if mlf_repo is not None:
        commit_date = commit_date or git_show_field(mlf_repo, head_sha, "%cI")
        commit_message = commit_message or git_show_field(mlf_repo, head_sha, "%s")
        commit_author = commit_author or git_show_field(mlf_repo, head_sha, "%an")

    head_artifacts = cold_head.get("artifacts") or {}
    ghc_artifacts = cold_a.get("artifacts") or {}

    emlf_binary_bytes = (head_artifacts.get("emlf") or {}).get("bytes")
    ghc_binary_bytes = (ghc_artifacts.get("emlf") or {}).get("bytes")
    emlf_program_ll_bytes = None if series == "mlf-ncg" else (head_artifacts.get("program_ll") or {}).get("bytes")

    emlf_program_o_bytes = (head_artifacts.get("program_o") or {}).get("bytes")
    emlf_cold_dir_bytes = cold_head.get("cold_dir_bytes")
    if benchmark_dir is not None and benchmark_dir.is_dir():
        cold_head_dir = benchmark_dir / "cold-b-head-hosted-mlf"
        cold_a_dir = benchmark_dir / "cold-a-ghc"
        if emlf_binary_bytes is None:
            emlf_binary_bytes = file_size_or_none(cold_head_dir / "emlf")
        if ghc_binary_bytes is None:
            ghc_binary_bytes = file_size_or_none(cold_a_dir / "emlf")
        if series == "llvm" and emlf_program_ll_bytes is None:
            emlf_program_ll_bytes = file_size_or_none(cold_head_dir / "program.ll")
        if series == "llvm":
            emlf_program_o_bytes = file_size_or_none(cold_head_dir / "program.o")
            emlf_cold_dir_bytes = dir_total_bytes_or_none(cold_head_dir)
        else:
            if emlf_program_o_bytes is None:
                emlf_program_o_bytes = file_size_or_none(cold_head_dir / "program.o")
            if cold_head_dir.is_dir():
                emlf_cold_dir_bytes = dir_total_bytes_or_none(cold_head_dir)

    producer_emlf_binary_bytes = (
        file_size_or_none(producer_dir / "bin" / "emlf") if producer_dir is not None else head_prod.get("emlf_bytes")
    )

    emlf_wall_s = round(float(cold_head["wall_seconds"]), 4)
    ghc_wall_s = round(float(cold_a["wall_seconds"]), 4)
    wall_ratio = (
        round(float(ratios["head_hosted_mlf_over_ghc_wall"]), 4)
        if ratios.get("head_hosted_mlf_over_ghc_wall") is not None
        else round(emlf_wall_s / ghc_wall_s, 4)
    )

    head_stages = cold_head.get("stages") or []
    if series == "mlf-ncg":
        emlf_frontend_wall_s = None
        emlf_llvm_obj_wall_s = None
        emlf_ncg_obj_wall_s = stage_wall_seconds(head_stages, ":source-to-object")
    else:
        emlf_frontend_wall_s = stage_wall_seconds(head_stages, ":source-to-llvm")
        emlf_llvm_obj_wall_s = stage_wall_seconds(head_stages, ":llvm-to-object")
        emlf_ncg_obj_wall_s = None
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

    native_metrics = build_native_metrics(
        report,
        ghc_wall_s=ghc_wall_s,
        hosted_wall_s=emlf_wall_s,
        benchmark_dir=benchmark_dir,
        series=series,
    )

    wall_time: dict[str, Any] = {
        "emlf_s": emlf_wall_s,
        "ghc_s": ghc_wall_s,
        "ratio": wall_ratio,
        "emlf_cpu_s": round(float(cold_head["cpu_seconds"]), 4),
        "ghc_cpu_s": round(float(cold_a["cpu_seconds"]), 4),
        "emlf_frontend_s": emlf_frontend_wall_s,
        "emlf_llvm_obj_s": emlf_llvm_obj_wall_s,
        "emlf_link_s": emlf_link_wall_s,
    }
    if series == "mlf-ncg":
        wall_time["emlf_ncg_obj_s"] = emlf_ncg_obj_wall_s

    entry: dict[str, Any] = {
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
            "wall_time": wall_time,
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
            "native": native_metrics,
        },
    }
    if series == "mlf-ncg":
        entry["backend"] = "mlf-ncg"
        entry["seed_backend"] = "mlf-ncg"
        entry["output_backend"] = "mlf-ncg"
    if matrix:
        entry["metrics"]["matrix"] = matrix
        entry["metrics"]["wall_time"]["ratio"] = matrix["lanes"]["hosted_fused"]["ratio_over_ghc_wall"]
        entry["metrics"]["native"]["ratio_over_ghc_wall"] = matrix["lanes"]["native_split"]["ratio_over_ghc_wall"]
        if series == "mlf-ncg":
            cross_metrics = _build_cross_seed_llvm_metrics(report, ghc_wall_s=ghc_wall_s, ncg_matrix=matrix)
            if cross_metrics is not None:
                entry["metrics"]["cross_seed_llvm"] = cross_metrics
            pinned_metrics = _build_pinned_codegen_metrics(report)
            if pinned_metrics is not None:
                entry["metrics"]["pinned_codegen"] = pinned_metrics
    if native_backfill_error:
        entry["native_backfill_error"] = native_backfill_error
    return entry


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
        if not isinstance(obj, dict) or not obj.get("commit_sha"):
            raise ValueError(f"Invalid history entry on line {line_no}")
        entries.append(obj)
    return entries


def load_skipped(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def sort_key(entry: dict[str, Any]) -> tuple[dt.datetime, dt.datetime, str]:
    """Compare absolute instants without changing either timestamp in the record."""
    def instant(value):
        # fromisoformat alone normalizes malformed offsets such as +08:60.
        if not isinstance(value, str) or not re.search(r"(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)$", value):
            raise ValueError(f"Missing or invalid history timestamp for {entry['commit_sha']}")
        return parse_time(value)

    measured = instant(entry.get("timestamp_utc"))
    date = entry.get("commit_date")
    committed = measured if date in (None, "") else instant(date)
    return committed, measured, entry["commit_sha"]


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def sync_history_json(
    perf_repo: Path,
    merged: list[dict[str, Any]],
    skipped_count: int,
    *,
    series: str = "llvm",
) -> None:
    cfg = get_series_config(series)
    json_path = perf_repo / cfg["pages_rel"]
    if series == "llvm":
        payload: dict[str, Any] = {
            "schema": cfg["schema"],
            "repo": "mlf-lang/mlf",
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "count": len(merged),
            "skipped_count": skipped_count,
            "entries": merged,
        }
    else:
        payload = {
            "schema": cfg["schema"],
            "repo": "mlf-lang/mlf",
            "backend": series,
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "count": len(merged),
            "entries": merged,
        }
    write_atomic(json_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def record_skip(args: argparse.Namespace) -> int:
    cfg = get_series_config(args.series)
    if not cfg["allow_skip"]:
        raise ValueError(f"Backfill skip recording is not supported for {args.series} series")
    if not re.fullmatch("[0-9a-f]{40}", args.skip_sha):
        raise ValueError("--skip-sha must be a full commit SHA")
    existing = sorted(load_jsonl(args.perf_repo / cfg["jsonl_rel"]), key=sort_key)
    if any(item["commit_sha"] == args.skip_sha and item["metrics"].get("matrix") for item in existing):
        return 0
    skipped_path = args.perf_repo / cfg["skipped_rel"]
    skipped = load_skipped(skipped_path)
    skipped[args.skip_sha] = {
        "reason": args.skip_reason or "historical build failed",
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "trigger": args.trigger,
        "run_url": args.run_url,
    }
    write_atomic(skipped_path, json.dumps(skipped, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    sync_history_json(args.perf_repo, existing, len(skipped), series=args.series)
    print(f"Recorded backfill skip for {args.skip_sha[:7]}: {skipped[args.skip_sha]['reason']}")
    return 0


def parse_time(value):
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Expected an absolute measurement timestamp")
    return stamp


def measured_at(entry):
    return parse_time(entry["timestamp_utc"])


def check_run_time(report, run):
    start = parse_time(run.get("run_started_at") or run["created_at"])
    # Actions exposes whole seconds. A dispatch may arrive before its job completes.
    end = (parse_time(run["updated_at"]) + dt.timedelta(seconds=1)
           if run["status"] == "completed" else dt.datetime.now(dt.timezone.utc))
    if not start <= measured_at(report) < end:
        raise ValueError("Measurement is outside the source run")


def keep_previous(previous, entry):
    old, new = previous["metrics"], entry["metrics"]
    if (old.get("matrix") and not new.get("matrix")) or (old.get("native") and not new.get("native")):
        return True
    # Source runs (including recovered artifacts) take priority over local reruns.
    if old.get("matrix") and previous["run_url"].startswith(SOURCE_RUN):
        if not entry["run_url"].startswith(SOURCE_RUN):
            return True
        if previous["run_id"] == entry["run_id"]:
            if old != new or measured_at(previous) != measured_at(entry):
                raise ValueError("Conflicting results for the same source run")
            return True
        return int(entry["run_id"]) < int(previous["run_id"]) or measured_at(entry) <= measured_at(previous)
    if old.get("matrix") and not entry["run_url"].startswith(SOURCE_RUN):
        return measured_at(entry) <= measured_at(previous)
    return previous == entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dispatch-event", type=Path, help="GitHub event containing a compact main trend")
    source.add_argument("--report", type=Path, default=None, help="Path to benchmark report.json")
    parser.add_argument("--source-run", type=Path, help="Source Actions run metadata from the MLF API")
    parser.add_argument("--expected-sha", help="Resolved checkout or recovered artifact SHA")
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
    parser.add_argument("--native-backfill-error", default="", help="Optional error note if native backfill failed")
    parser.add_argument("--series", choices=("llvm", "mlf-ncg"), default="llvm", help="Target benchmark series")
    parser.add_argument("--dispatch-action", default=None, help="Expected repository_dispatch action from GitHub event")
    parser.add_argument("--ncg-floor-commit", default=NCG_FLOOR_COMMIT, help="Oldest commit eligible for mlf-ncg series")
    parser.add_argument("--main-ref", default="refs/heads/main", help="Main branch ref or commit SHA used as ancestry upper bound for local mlf-ncg imports")
    source.add_argument("--record-skip", action="store_true", help="Record a skipped historical commit")
    parser.add_argument("--skip-sha", default="", help="Commit SHA to mark skipped")
    parser.add_argument("--skip-reason", default="", help="Reason the historical commit was skipped")
    args = parser.parse_args(argv)

    cfg = get_series_config(args.series)
    if args.record_skip:
        return record_skip(args)

    from_dispatch = bool(args.dispatch_event)
    if args.dispatch_event:
        if (not args.mlf_repo or not args.source_run or args.expected_sha is not None
                or args.benchmark_dir or args.producer_dir or args.native_backfill_error):
            raise ValueError("Dispatch requires main checkout and source metadata only")
        event = json.loads(args.dispatch_event.read_text(encoding="utf-8"))
        if not isinstance(event, dict) or event.get("action") != cfg["event_type"]:
            raise ValueError(
                f"Dispatch event action {event.get('action') if isinstance(event, dict) else None!r} "
                f"does not match series {args.series!r} (expected {cfg['event_type']!r})"
            )
        if args.dispatch_action is not None and args.dispatch_action != cfg["event_type"]:
            raise ValueError(
                f"--dispatch-action {args.dispatch_action!r} does not match expected {cfg['event_type']!r}"
            )
        payload = event.get("client_payload")
        if not isinstance(payload, dict) or "report" not in payload or not isinstance(payload["report"], dict):
            raise ValueError("Dispatch event requires a full client_payload.report object")
        if "sha" not in payload or "run_id" not in payload:
            raise ValueError("Dispatch event requires client_payload.sha and client_payload.run_id")
        run = json.loads(args.source_run.read_text(encoding="utf-8"))
        report = payload["report"]
        sha, args.run_id = str(payload["sha"]), str(payload["run_id"])
        if (not re.fullmatch("[a-f0-9]{40}", sha) or report.get("head_sha") != sha
                or not re.fullmatch("[1-9][0-9]*", args.run_id) or "matrix" not in report
                or str(run["id"]) != args.run_id or run["head_sha"] != sha
                or run.get("path") != cfg["source_workflow"]
                or run["event"] != "push" or run["head_branch"] != "main"
                or (run["status"], run["conclusion"]) not in (("in_progress", None), ("completed", "success"))):
            raise ValueError("Invalid main dispatch provenance")
        check_run_time(report, run)
        subprocess.run(["git", "-C", str(args.mlf_repo), "merge-base", "--is-ancestor", sha, "HEAD"],
                       check=True)
        if args.series == "mlf-ncg":
            subprocess.run(
                ["git", "-C", str(args.mlf_repo), "merge-base", "--is-ancestor", args.ncg_floor_commit, sha],
                check=True,
            )
        args.run_url = SOURCE_RUN + args.run_id
    else:
        if args.dispatch_action is not None:
            raise ValueError("--dispatch-action is only valid with --dispatch-event")
        report = json.loads(args.report.read_text(encoding="utf-8"))
        expected = args.expected_sha
        if expected is None and args.mlf_repo:
            expected = git_show_field(args.mlf_repo, "HEAD", "%H")
        if args.source_run or not re.fullmatch("[a-f0-9]{40}", expected or "") or report["head_sha"] != expected:
            raise ValueError("Report does not match the selected commit")
        if args.series == "mlf-ncg":
            if args.mlf_repo is None:
                raise ValueError("Persisting an mlf-ncg report requires --mlf-repo for git ancestry verification")
            subprocess.run(
                ["git", "-C", str(args.mlf_repo), "merge-base", "--is-ancestor", args.ncg_floor_commit, expected],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(args.mlf_repo), "merge-base", "--is-ancestor", expected, args.main_ref],
                check=True,
            )
    if "matrix" in report:
        matrix = report.get("matrix")
        if (not isinstance(matrix, dict)
                or not isinstance(matrix.get("rounds"), list)
                or len(matrix["rounds"]) != 1
                or not isinstance(matrix["rounds"][0], dict)
                or not isinstance(matrix["rounds"][0].get("head"), dict)):
            raise ValueError("Invalid matrix structure")
        head = matrix["rounds"][0]["head"]
        if head.keys() != ENDPOINTS.keys() or any(not isinstance(leg, dict) or leg.get("status") != "passed" for leg in head.values()):
            raise ValueError("Successful matrix trends require all four routes")
    measured_at(report)
    json.dumps(report, allow_nan=False)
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
        native_backfill_error=args.native_backfill_error,
        series=args.series,
        from_dispatch=from_dispatch,
    )

    jsonl_path = args.perf_repo / cfg["jsonl_rel"]
    skipped_path = (args.perf_repo / cfg["skipped_rel"]) if cfg["skipped_rel"] is not None else None

    existing = load_jsonl(jsonl_path)
    by_sha: dict[str, dict[str, Any]] = {str(item["commit_sha"]): item for item in existing}
    if len(by_sha) != len(existing):
        raise ValueError("Duplicate commit in history")
    previous = by_sha.get(new_entry["commit_sha"])
    if previous and keep_previous(previous, new_entry):
        print("Keeping existing benchmark")
        return 0
    by_sha[new_entry["commit_sha"]] = new_entry
    merged = sorted(by_sha.values(), key=sort_key)

    jsonl_text = "".join(json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
                         for item in merged)
    skipped_count = 0
    if skipped_path is not None:
        skipped = load_skipped(skipped_path)
        if new_entry["commit_sha"] in skipped:
            del skipped[new_entry["commit_sha"]]
            write_atomic(skipped_path, json.dumps(skipped, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        skipped_count = len(skipped)

    write_atomic(jsonl_path, jsonl_text)
    sync_history_json(args.perf_repo, merged, skipped_count, series=args.series)

    m = new_entry["metrics"]
    nat = m.get("native")
    nat_str = (
        f" | native wall={nat['wall_s']}s ({nat['ratio_over_ghc_wall']}x ghc) "
        f"rss={nat['peak_rss_mib']}MiB bin={nat['binary_mib']}MiB "
        f"native_gc>={nat['gc']['observed_allocated_gib']}GiB"
        if nat
        else ""
    )
    print(
        f"Recorded [{args.series}] {new_entry['commit_short']} | "
        f"wall emlf={m['wall_time']['emlf_s']}s ghc={m['wall_time']['ghc_s']}s ({m['wall_time']['ratio']}x) | "
        f"rss emlf={m['peak_rss']['emlf_mib']}MiB ghc={m['peak_rss']['ghc_mib']}MiB | "
        f"bin emlf={m['artifact_size']['emlf_binary_mib']}MiB ghc={m['artifact_size']['ghc_binary_mib']}MiB | "
        f"rts emlf={m['rts_allocated']['emlf_gib']}GiB ghc={m['rts_allocated']['ghc_gib']}GiB"
        f"{nat_str} | total entries={len(merged)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
