#!/usr/bin/env python3
"""Import complete Benchmarks Game measurements from public MLF qualification artifacts."""

import argparse
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
from statistics import geometric_mean, median
import subprocess
import time
import urllib.request
import zipfile

REPO = "mlf-lang/mlf"
ARTIFACT = "benchmark-game-macos-arm64"
WORKFLOWS = {".github/workflows/platform-release.yml", ".github/workflows/nightly-qualification.yml"}
OUTPUT = Path(__file__).resolve().parents[1] / "docs/data/benchmarks-game.json"
SCHEMA = "mlf-perf-benchmarks-game-v1"
LIMITS = {"runtime": 2, "compilation": 3}
INPUTS = {
    "binary-trees": 16, "pidigits": 10000, "n-body": 2000000, "fannkuch-redux": 10,
    "spectral-norm": 2000, "fasta": 2000000, "mandelbrot": 4096,
    "reverse-complement": 10000000, "k-nucleotide": 1000000, "regex-redux": 1000000,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def positive(value):
    require(type(value) in (int, float) and math.isfinite(value) and value > 0,
            "expected positive finite measurement")
    return value


def summarize(summary, language, dimension):
    samples = summary["samples"]
    require(len(samples) == 7, "expected seven samples")
    times, peaks = [], []
    for sample in samples:
        times.append(positive(sample["wall_seconds"]))
        stages = sample.get("stages", [sample])
        require(stages and sample["exit_code"] == 0, "missing or failed sample")
        for stage in stages:
            require(stage["exit_code"] == 0 and not any(stage.get(key) for key in
                    ("timed_out", "interrupted", "termination_signal")), "failed process")
        if dimension == "compilation":
            if language == "mlf":
                require(any(s["phase"] == "llvm" and "-O2" in s["command"] for s in stages),
                        "expected LLVM -O2 workload codegen")
            else:
                require("-O3" in sample["command"] and "clang" in Path(sample["command"][0]).name,
                        "expected Clang -O3 reference")
        # Parallel stages report per-process peaks. Adding them would invent a tree peak.
        peaks.append(max(positive(s["peak_rss_bytes"]) for s in stages))
    require(median(times) == summary["median_wall_seconds"], "inconsistent median")
    return {"wall_s": median(times), "peak_rss_bytes": median(peaks)}


def measurements(report):
    require(report["implementation"] == "MLF" and report["runs"] == 7
            and report["limits"] == LIMITS, "unsupported benchmark protocol")
    require(sorted(report["workload_selection"]) == sorted(INPUTS)
            and sorted(r["benchmark"] for r in report["benchmarks"]) == sorted(INPUTS),
            "expected the ten distinct workloads")
    checks = {(c["benchmark"], c["dimension"]): c for c in report["performance_checks"]}
    require(len(checks) == len(report["performance_checks"]) == 20, "expected 20 unique checks")
    rows = []
    for row in report["benchmarks"]:
        name = row["benchmark"]
        require(row["input"] == INPUTS[name], f"unexpected input for {name}")
        item = {"name": name, "input": row["input"]}
        for dim, limit in LIMITS.items():
            check = checks.get((name, dim))
            require(check and check["maximum_ratio"] == limit and type(check["passed"]) is bool,
                    f"missing or invalid check for {name}/{dim}")
            pair = {lang: summarize(row["languages"][lang][dim], lang, dim)
                    for lang in ("mlf", "c")}
            ratio = pair["mlf"]["wall_s"] / pair["c"]["wall_s"]
            reported = positive(check["mlf_over_c"])
            require(abs(ratio - reported) < 1e-6, f"inconsistent ratio for {name}/{dim}")
            # Keep the native verdict, including a failure that rounds to the limit.
            if check["passed"]:
                require(max(ratio, reported) <= limit, "pass above limit")
            else:
                require(ratio >= limit - 1e-6, "failure below limit")
            item[dim] = {**pair, "ratio": reported, "passed": check["passed"]}
        rows.append(item)
    passed = sum(c["passed"] for c in checks.values())
    require(report["status"] == ("passed" if passed == 20 else "failed"), "inconsistent status")
    means = {dim: round(geometric_mean(row[dim]["ratio"] for row in rows), 9) for dim in LIMITS}
    return {"passed": passed, "geomean": means, "workloads": rows}


def eligible(artifact):
    source = artifact["workflow_run"]
    return (artifact["name"] == ARTIFACT and not artifact["expired"]
            and source["head_branch"] == "main"
            and source["head_repository_id"] == source["repository_id"])


def record(artifact, run, candidate, gate, raw):
    source = artifact["workflow_run"]
    sha = source["head_sha"]
    require(eligible(artifact) and run["id"] == source["id"] and run["head_sha"] == sha
            and re.fullmatch("[0-9a-f]{40}", sha) and run["head_branch"] == "main"
            and run["head_repository"]["full_name"] == REPO and run["path"] in WORKFLOWS
            and run["event"] in ("workflow_dispatch", "schedule")
            and run["status"] == "completed", "untrusted source run")
    require(candidate["source"] == sha and candidate["platform"] == "macos-arm64",
            "candidate does not match source or platform")
    backend = candidate.get("backend", "unspecified")
    require(backend in ("mlf-ncg", "llvm", "unspecified"), "unknown candidate backend")
    report = json.loads(raw)
    mode = report.get("runtime_mode", "fresh-source-compile")
    require(mode in ("precompiled-archive", "fresh-source-compile"), "unknown runtime mode")
    metrics = measurements(report)
    # The outer release can be cancelled after the benchmark job succeeds.
    if metrics["passed"] == 20:
        require(gate["complete"] is True and gate["status"] == "passed"
                and gate["source"] == sha and gate["run"] == str(run["id"])
                and gate["limits"] == LIMITS and gate["runs"] == 7 and gate["workloads"] == 10
                and gate.get("runtime_mode", "fresh-source-compile") == mode, "missing verified pass")
    else:
        require(gate["status"] == "failed" and gate["complete"] is False, "conflicting gate")
    return {
        "artifact_id": artifact["id"], "created_at": artifact["created_at"],
        "run_id": run["id"], "workflow": Path(run["path"]).name, "commit": sha,
        "results_sha256": hashlib.sha256(raw).hexdigest(),
        "candidate_backend": backend, "runtime_mode": mode, **metrics,
    }


def fetch(path, token, span=None):
    request = urllib.request.Request(f"https://api.github.com/repos/{REPO}/actions/{path}")
    # The artifact API redirects to blob storage. Only GitHub gets the token.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    if span:
        lo, end, size = span
        request.add_header("Range", f"bytes={lo}-{end - 1}")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                if not span:
                    return json.load(response)
                require(response.status == 206 and response.headers.get("Content-Range")
                        == f"bytes {lo}-{end - 1}/{size}", "invalid artifact byte range")
                data = response.read(end - lo)
                require(len(data) == end - lo, "truncated artifact range")
                return data
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


class ArtifactReader:
    """Seekable range reader for zipfile. Each uncompressed ZIP64 archive is ~4 GB."""

    def __init__(self, artifact, token):
        self.path = f"artifacts/{artifact['id']}/zip"
        self.size = artifact["size_in_bytes"]
        self.token = token
        self.pos = self.start = 0
        self.data = b""

    def seekable(self):
        return True

    def seek(self, offset, whence=os.SEEK_SET):
        self.pos = (0, self.pos, self.size)[whence] + offset
        if self.pos < 0:
            raise OSError("invalid archive offset")
        return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        pos = self.pos
        end = self.size if n < 0 else min(self.size, pos + n)
        if pos >= end:
            return b""
        require(end - pos <= 16 * 1024**2, "oversized ZIP directory or member")
        if pos < self.start or end > self.start + len(self.data):
            # Coalesce the ZIP64 trailer and each local header with its small JSON member.
            self.start = max(0, self.size - 256) if pos >= self.size - 256 else pos
            stop = min(self.size, max(end, pos + 512 * 1024))
            self.data = fetch(self.path, self.token, (self.start, stop, self.size))
        self.pos = end
        return self.data[pos - self.start:end - self.start]


def read_artifact(stream, artifact, run):
    with zipfile.ZipFile(stream) as archive:
        def member(name):
            info = archive.getinfo("benchmark-game/" + name)
            require(info.file_size <= 2 * 1024**2, "oversized benchmark JSON")
            return archive.read(info)

        if "benchmark-game/results/results.json" not in archive.namelist():
            return None
        raw = member("results/results.json")
        if json.loads(raw).get("status") == "running":
            return None
        return record(artifact, run, json.loads(member("candidate-manifest.json")),
                      json.loads(member("gate.json")), raw)


def collect(history, token, verify_latest=False):
    require(history["schema"] == SCHEMA and history["limits"] == LIMITS, "unknown history format")
    entries = history["entries"]
    known = {entry["artifact_id"]: entry for entry in entries}
    skipped = set(history["incomplete_artifacts"])
    verify_id = entries[-1]["artifact_id"] if verify_latest and entries else None
    page = 1
    while True:
        batch = fetch(f"artifacts?name={ARTIFACT}&per_page=100&page={page}", token)["artifacts"]
        for artifact in batch:
            aid = artifact["id"]
            if not eligible(artifact) or aid in skipped or (aid in known and aid != verify_id):
                continue
            run = fetch(f"runs/{artifact['workflow_run']['id']}", token)
            if run["status"] != "completed" or run["path"] not in WORKFLOWS:
                continue
            print(f"Reading run {run['id']}, artifact {aid}", flush=True)
            entry = read_artifact(ArtifactReader(artifact, token), artifact, run)
            if aid == verify_id:
                require(entry == known[aid], "re-import did not reproduce the published result")
                print("Verified latest published measurement")
                verify_id = None
            elif entry:
                known[aid] = entry
            else:
                print(f"Skipping incomplete measurement {aid}")
                skipped.add(aid)
        if len(batch) < 100:
            break
        page += 1
    if verify_id:
        print("Latest published artifact no longer available for verification")
    history["entries"] = sorted(known.values(), key=lambda e: (e["created_at"], e["artifact_id"]))
    history["incomplete_artifacts"] = sorted(skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-latest", action="store_true", help="also recheck the last stored artifact")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    history = json.loads(args.output.read_bytes()) if args.output.exists() else {
        "schema": SCHEMA, "repo": REPO, "platform": "macos-arm64", "workload_backend": "llvm",
        "runs": 7, "limits": LIMITS, "entries": [], "incomplete_artifacts": [],
    }
    token = os.getenv("GH_TOKEN") or subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    collect(history, token, args.verify_latest)
    args.output.write_text(json.dumps(history, indent=2, allow_nan=False) + "\n")
    print(f"{len(history['entries'])} complete measurements")


if __name__ == "__main__":
    main()
