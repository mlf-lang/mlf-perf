"""Offline checks of the qualification protocol and incremental ZIP reader."""

import io
import json
import unittest
from unittest.mock import patch
import zipfile

import collect_game as game


def summary(dim, lang):
    samples = []
    for index in range(7):
        sample = {"wall_seconds": 1 if lang == "c" else 2,
                  "exit_code": 0, "peak_rss_bytes": 100 + index}
        if dim == "compilation":
            if lang == "c":
                sample["command"] = ["clang", "-O3"]
            else:
                sample["stages"] = [
                    {"phase": "frontend", "exit_code": 0, "peak_rss_bytes": 500},
                    {"phase": "llvm", "command": ["clang", "-O2"],
                     "exit_code": 0, "peak_rss_bytes": 600 + index},
                ]
        samples.append(sample)
    return {"samples": samples, "median_wall_seconds": samples[0]["wall_seconds"]}


class GameTest(unittest.TestCase):
    def setUp(self):
        self.report = {
            "implementation": "MLF", "status": "passed", "limits": dict(game.LIMITS), "runs": 7,
            "runtime_mode": "precompiled-archive", "workload_selection": list(game.INPUTS),
            "benchmarks": [
                {"benchmark": name, "input": size, "languages": {
                    lang: {dim: summary(dim, lang) for dim in game.LIMITS} for lang in ("mlf", "c")
                }} for name, size in game.INPUTS.items()
            ],
            "performance_checks": [
                {"benchmark": name, "dimension": dim, "maximum_ratio": limit,
                 "mlf_over_c": 2, "passed": True}
                for name in game.INPUTS for dim, limit in game.LIMITS.items()
            ],
        }
        sha = "a" * 40
        source = {"id": 8, "head_sha": sha, "head_branch": "main",
                  "repository_id": 42, "head_repository_id": 42}
        self.artifact = {"id": 9, "name": game.ARTIFACT, "expired": False,
                         "created_at": "2026-12-26T00:00:00Z", "workflow_run": source}
        self.run = {**source, "path": ".github/workflows/platform-release.yml",
                    "event": "workflow_dispatch", "head_repository": {"full_name": game.REPO},
                    "status": "completed", "conclusion": "cancelled"}
        self.candidate = {"source": sha, "platform": "macos-arm64", "backend": "mlf-ncg"}
        self.gate = {"status": "passed", "complete": True, "source": sha, "run": "8",
                     "runtime_mode": "precompiled-archive", "runs": 7, "workloads": 10,
                     "limits": game.LIMITS}

    def record(self):
        return game.record(self.artifact, self.run, self.candidate, self.gate,
                           json.dumps(self.report).encode())

    def test_medians_and_process_peaks_even_if_release_cancelled(self):
        entry = self.record()
        self.assertEqual(entry["passed"], 20)
        self.assertEqual(entry["geomean"], {"runtime": 2, "compilation": 2})
        row = entry["workloads"][0]
        self.assertEqual(row["compilation"]["mlf"]["peak_rss_bytes"], 603)
        self.assertEqual(row["runtime"]["mlf"]["peak_rss_bytes"], 103)

    def test_rounding_never_promotes_a_native_failure(self):
        self.report["performance_checks"][0]["passed"] = False
        self.report["status"] = "failed"
        self.gate = {"complete": False, "status": "failed"}
        self.assertEqual(self.record()["passed"], 19)

    def test_corrupt_or_partial_report_rejected(self):
        checks = self.report["performance_checks"]
        row = self.report["benchmarks"][0]
        sample = row["languages"]["c"]["runtime"]["samples"][0]
        for target, fields in [
            (checks[0], {"mlf_over_c": 0.5}), (checks[0], {"maximum_ratio": 4}),
            (checks[0], checks[1]), (row, {"input": 1}), (self.report, {"runs": 6}),
            (self.report, {"benchmarks": [row] * 10}), (self.report, {"status": "failed"}),
            (sample, {"peak_rss_bytes": 0}), (sample, {"exit_code": 1}),
            (sample, {"wall_seconds": float("nan")}), (sample, {"timed_out": True}),
            (row["languages"]["c"]["runtime"], {"median_wall_seconds": 3}),
            (self.candidate, {"platform": "linux-x64"}), (self.candidate, {"source": "b" * 40}),
            (self.gate, {"complete": False}), (self.run, {"path": "other.yml"}),
            (self.run, {"head_sha": "b" * 40}), (self.run, {"event": "pull_request"}),
            (self.artifact["workflow_run"], {"head_repository_id": 123}),
        ]:
            with self.subTest(keys=list(fields)), patch.dict(target, fields), self.assertRaises(ValueError):
                self.record()

    def test_incremental_range_read_skips_bulk_files_and_incomplete_runs(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("unused", bytes(2 * 1024**2))
            for name, data in [("candidate-manifest.json", self.candidate), ("gate.json", self.gate),
                               ("results/results.json", self.report)]:
                archive.writestr("benchmark-game/" + name, json.dumps(data))
        data = buf.getvalue()
        downloaded = []
        self.artifact["size_in_bytes"] = len(data)
        incomplete = {**self.artifact, "id": 10}
        partial = io.BytesIO()
        with zipfile.ZipFile(partial, "w") as archive:
            archive.writestr("benchmark-game/results/results.json", '{"status":"running"}')
        incomplete["size_in_bytes"] = len(partial.getvalue())

        def fetch(path, token, span=None):
            if path.startswith("artifacts?"):
                return {"artifacts": [incomplete, self.artifact, {**self.artifact, "expired": True}]}
            if path == "runs/8":
                return self.run
            lo, end, _ = span
            downloaded.append(end - lo)
            return (data if path == "artifacts/9/zip" else partial.getvalue())[lo:end]

        history = {"schema": game.SCHEMA, "limits": game.LIMITS,
                   "entries": [], "incomplete_artifacts": []}
        with patch.object(game, "fetch", fetch):
            game.collect(history, "offline")
            self.assertEqual(history["entries"], [self.record()])
            self.assertEqual(history["incomplete_artifacts"], [10])
            self.assertLess(sum(downloaded), len(data) // 2)
            downloaded.clear()
            game.collect(history, "offline")
            self.assertEqual(downloaded, [])
            game.collect(history, "offline", verify_latest=True)
            self.assertEqual(len(history["entries"]), 1)
            self.assertTrue(downloaded)

    def test_published_ratios_and_aggregates(self):
        entries = json.loads(game.OUTPUT.read_bytes())["entries"]
        self.assertEqual(len({e["artifact_id"] for e in entries}), len(entries))
        for entry in entries:
            rows = entry["workloads"]
            self.assertEqual(sorted(w["name"] for w in rows), sorted(game.INPUTS))
            self.assertEqual(entry["passed"], sum(w[d]["passed"] for w in rows for d in game.LIMITS))
            for dim in game.LIMITS:
                for row in rows:
                    m = row[dim]
                    self.assertAlmostEqual(m["ratio"], m["mlf"]["wall_s"] / m["c"]["wall_s"], delta=1e-6)
                self.assertAlmostEqual(entry["geomean"][dim], game.geometric_mean(w[dim]["ratio"] for w in rows))
