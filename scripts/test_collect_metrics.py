"""Test trend ingestion without compilers, secrets or edits to checked-in history."""
import json
from pathlib import Path
import tempfile
import unittest

import collect_metrics as collector


def sample_report():
    ghc = {
        "passed": True, "jobs": 1, "cpu_pinned": 0,
        "wall_seconds": 100, "cpu_seconds": 99, "peak_rss_bytes": 1048576,
        "rts": {"bytes_allocated": 123}, "artifacts": {"emlf": {"bytes": 1024}},
        "stages": [{"name": "ghc", "wall_seconds": 100}],
    }

    def run(endpoint, producer, wall):
        return {
            **ghc, "status": "passed", "commit_sha": "f" * 40, "reused_groups": 0,
            "producer_sha256": producer * 64, "endpoint": endpoint, "wall_seconds": wall,
            "runtime_sha256": "c" * 64,
            "sampled_process_tree_peak_rss_bytes": 2097152,
            "stages": [{"name": "build", "wall_seconds": wall}],
            "artifacts": {"program_o": {"bytes": 1024}}, "cold_dir_bytes": 5678,
        }

    head = {
        "hosted_fused": run("crate-plan-v1", "a", 80),
        "hosted_split": run("production-split-hosted-v1", "a", 120),
        "native_fused": run("crate-plan-native-v1", "b", 100),
        "native_split": run("production-split-native-v1", "b", 240),
    }
    return {
        "schema": "frozen-build-report-v1", "mode": "trend", "complete": True,
        "evaluation": {"passed": True}, "timestamp_utc": "2026-12-12T00:00:00Z",
        "head_sha": "f" * 40, "host": {"cpu_pinned": 0},
        "head_producer": {"ghc_version": "9.14.1", "emlf_bytes": 1234},
        "native_producer": {"setup_wall_seconds": 76},
        "frozen_source": json.loads(collector.CONFIG.read_text())["frozen_source"],
        "cold_build_a_ghc": ghc, "cold_build_head_hosted_mlf": head["hosted_fused"],
        "cold_build_head_native_mlf": head["native_split"],
        "matrix": {
            "schema": "frozen-matrix-v1", "repeats": 1,
            "rounds": [{"head": head, "ghc": ghc, "order": ["ghc", *("head." + k for k in head)]}],
        },
    }


def metrics(report):
    return collector.build_entry(
        report, benchmark_dir=None, producer_dir=None, mlf_repo=None,
        trigger="test", run_id="", run_url="",
    )["metrics"]


class CollectTest(unittest.TestCase):
    def test_matched_ratios_and_legacy_keys(self):
        result = metrics(sample_report())
        self.assertEqual(result["wall_time"]["emlf_s"], 80)
        self.assertEqual(result["native"]["wall_s"], 240)
        matrix = result["matrix"]
        self.assertEqual({key: v["ratio_over_ghc_wall"] for key, v in matrix["lanes"].items()}, {
            "hosted_fused": 0.8, "hosted_split": 1.2, "native_fused": 1, "native_split": 2.4,
        })
        self.assertEqual(matrix["ratios"], {
            "hosted_split_over_fused": 1.5, "native_split_over_fused": 2.4,
            "fused_native_over_hosted": 1.25, "split_native_over_hosted": 2,
        })
        self.assertEqual(matrix["lanes"]["native_fused"]["sampled_process_tree_peak_rss_mib"], 2)

    def test_legacy_reports_keep_historical_meaning(self):
        report = sample_report()
        del report["matrix"]
        self.assertNotIn("matrix", metrics(report))
        self.assertEqual(metrics(report)["native"]["ratio_over_hosted_wall"], 3)
        del report["cold_build_head_native_mlf"]
        self.assertIsNone(metrics(report)["native"])

    def test_gaps_do_not_produce_ratios_or_zero_measurements(self):
        for status in ("failed", "timeout", "unsupported", "missing"):
            report = sample_report()
            head = report["matrix"]["rounds"][0]["head"]
            if status == "missing":
                del head["native_fused"]
            else:
                head["native_fused"].update(status=status, passed=False, error="unavailable")
            matrix = metrics(report)["matrix"]
            lane = matrix["lanes"]["native_fused"]
            self.assertEqual(lane["status"], status)
            self.assertNotIn("wall_s", lane)
            self.assertIsNone(matrix["ratios"]["native_split_over_fused"])
            self.assertIsNone(matrix["ratios"]["fused_native_over_hosted"])
            self.assertEqual(matrix["ratios"]["split_native_over_hosted"], 2)

    def test_reject_mixed_cohorts(self):
        for mutation in (
            lambda r: r.update(mode="compare"),
            lambda r: r["matrix"].update(repeats=2),
            lambda r: r["frozen_source"].update(commit="e2fff438" + "0" * 32),
            lambda r: r["frozen_source"].update(workload_tree_sha256="0" * 64),
            lambda r: r["head_producer"].update(ghc_version="9.14.2"),
            lambda r: r.update(cold_build_a_ghc={"wall_seconds": 40}),
            lambda r: r["evaluation"].update(passed=False),
        ):
            report = sample_report()
            mutation(report)
            with self.assertRaises(ValueError):
                metrics(report)
        for field, value in (
            ("endpoint", "crate-plan-v1"), ("producer_sha256", "a" * 64),
            ("cpu_pinned", 1), ("jobs", 2), ("commit_sha", "d" * 40),
            ("reused_groups", 1), ("wall_seconds", 0), ("runtime_sha256", "e" * 64),
        ):
            report = sample_report()
            report["matrix"]["rounds"][0]["head"]["native_fused"][field] = value
            with self.assertRaises(ValueError, msg=field):
                metrics(report)

    def test_dispatch_preserves_origin_and_protects_matrix_from_downgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            report = sample_report()
            payload = {"sha": report["head_sha"], "run_id": "4321", "report": report}
            event.write_text(json.dumps({"client_payload": payload}))
            args = ["--perf-repo", tmp, "--dispatch-event", str(event)]
            self.assertEqual(collector.main(args), 0)
            history = Path(tmp) / "docs/data/history.json"
            entry, = json.loads(history.read_text())["entries"]
            self.assertEqual(entry["run_url"], "https://github.com/mlf-lang/mlf/actions/runs/4321")
            self.assertEqual(entry["metrics"]["artifact_size"]["producer_emlf_bytes"], 1234)
            self.assertEqual(entry["metrics"]["artifact_size"]["program_o_bytes"], 1024)
            self.assertEqual(entry["metrics"]["native"]["cold_dir_bytes"], 5678)
            payload["sha"] = "d" * 40
            event.write_text(json.dumps({"client_payload": payload}))
            with self.assertRaises(ValueError):
                collector.main(args)
            del report["matrix"]
            event.write_text(json.dumps(report))
            collector.main(["--perf-repo", tmp, "--report", str(event)])
            self.assertEqual(json.loads(history.read_text())["entries"], [entry])


if __name__ == "__main__":
    unittest.main()
