"""Test trend ingestion without compilers, secrets or edits to checked-in history."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collect_metrics as collector


def sample_report():
    ghc = {
        "passed": True, "status": "passed", "jobs": 1, "cpu_pinned": 0,
        "sampled_process_tree_peak_rss_bytes": 2097152,
        "wall_seconds": 100, "cpu_seconds": 99, "peak_rss_bytes": 1048576,
        "rts": {"bytes_allocated": 123}, "artifacts": {"emlf": {"bytes": 1024}},
        "stages": [{"name": "ghc-o2-cold", "wall_seconds": 100}],
    }

    def run(endpoint, producer, wall):
        stages = [{"name": "test:source-to-llvm", "wall_seconds": wall - 2},
                  {"name": "test:llvm-to-object", "wall_seconds": 1},
                  {"name": "test:native-link", "wall_seconds": 1}]
        if endpoint.startswith("production-split"):
            name = "hosted-cold-build" if producer == "a" else "native-cold-build"
            stages = [{"name": name, "wall_seconds": wall}]
        return {
            **ghc, "commit_sha": "f" * 40, "reused_groups": 0, "fresh_groups": 7031,
            "producer_sha256": producer * 64, "endpoint": endpoint, "wall_seconds": wall,
            "runtime_sha256": "c" * 64,
            "stages": stages,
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
            "rounds": [{"head": head, "ghc": ghc, "order": [
                "ghc", "head.hosted_fused", "head.native_split", "head.hosted_split", "head.native_fused",
            ]}],
        },
    }


def metrics(report):
    return collector.build_entry(
        report, benchmark_dir=None, producer_dir=None, mlf_repo=None,
        trigger="test", run_id="", run_url="",
    )["metrics"]


class CollectTest(unittest.TestCase):
    def test_history_orders_instants_without_rewriting_timestamps(self):
        rows = [
            dict(commit_sha="f", commit_date="2026-12-11T18:49:56Z", timestamp_utc="2026-12-11T19:54:42Z"),
            dict(commit_sha="a", commit_date="2026-12-11T19:41:12+08:00", timestamp_utc="2026-12-12T04:00:00Z"),
            dict(commit_sha="e", commit_date="2026-12-11T11:00:00-07:00", timestamp_utc="2026-12-11T19:00:00.000001Z"),
            dict(commit_sha="d", commit_date="2026-12-12T02:00:00+08:00", timestamp_utc="2026-12-11T19:00:00Z"),
            dict(commit_sha="c", commit_date="2026-12-11T18:00:00Z", timestamp_utc="2026-12-12T03:00:00+08:00"),
            dict(commit_sha="b", timestamp_utc="2026-12-12T00:00:00+08:00"),
        ]
        original = json.dumps(rows)
        for source in (rows, reversed(rows)):
            ordered = sorted(source, key=collector.sort_key)
            self.assertEqual([row["commit_sha"] for row in ordered], list("abcdef"))
        self.assertEqual(json.dumps(rows), original)

    def test_history_requires_absolute_measurement_and_never_guesses_a_zone(self):
        row = dict(commit_sha="a", timestamp_utc="2026-12-11T18:00:00Z")
        for date in (None, ""):
            self.assertEqual(collector.sort_key(dict(row, commit_date=date)), collector.sort_key(row))
        for field in ("commit_date", "timestamp_utc"):
            for value in ("2026-12-11T18:00:00", "2026-12-11T18:00:00+08:60", "bad", False):
                with self.assertRaises(ValueError):
                    collector.sort_key({**row, field: value})
        with self.assertRaises(ValueError):
            collector.sort_key(dict(commit_sha="a", commit_date=row["timestamp_utc"]))

    def test_published_history_matches_collector_order(self):
        root = Path(__file__).resolve().parents[1]
        rows = collector.load_jsonl(root / "data/history.jsonl")
        published = json.loads((root / "docs/data/history.json").read_text(encoding="utf-8"))
        self.assertEqual(rows, sorted(rows, key=collector.sort_key))
        self.assertEqual(published["entries"], rows)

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
            lambda r: r["cold_build_a_ghc"].update(passed=False),
            lambda r: r["matrix"]["rounds"][0]["order"].reverse(),
            lambda r: r["matrix"]["rounds"][0].update(order=["ghc"] * 5),
            lambda r: [leg.pop("runtime_sha256") for leg in r["matrix"]["rounds"][0]["head"].values()],
        ):
            report = sample_report()
            mutation(report)
            with self.assertRaises(ValueError):
                metrics(report)
        for field, value in (
            ("endpoint", "crate-plan-v1"), ("producer_sha256", "a" * 64),
            ("cpu_pinned", 1), ("jobs", 2), ("commit_sha", "d" * 40),
            ("reused_groups", 1), ("wall_seconds", 0), ("runtime_sha256", "e" * 64),
            ("wall_seconds", True), ("cpu_seconds", -1), ("peak_rss_bytes", -1),
            ("sampled_process_tree_peak_rss_bytes", float("nan")), ("fresh_groups", 0),
        ):
            report = sample_report()
            report["matrix"]["rounds"][0]["head"]["native_fused"][field] = value
            with self.assertRaises(ValueError, msg=field):
                metrics(report)

    def test_recorded_statistics_and_stage_identity(self):
        for change in (
            lambda r: r["cold_build_head_hosted_mlf"]["artifacts"].update(emlf={"bytes": -1048576}),
            lambda r: r["cold_build_a_ghc"]["rts"].update(bytes_allocated=-1),
            lambda r: r["cold_build_head_native_mlf"].update(gc={"complete_collection_seconds": -100}),
            lambda r: r["native_producer"].update(setup_wall_seconds=-99),
            lambda r: r["head_producer"].update(emlf_bytes=True),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(
                stages=[{"name": "test:source-to-llvm", "wall_seconds": 100}]),
            lambda r: r["cold_build_head_native_mlf"]["stages"][0].update(name="hosted-cold-build"),
            lambda r: r["cold_build_a_ghc"]["stages"][0].update(name=""),
        ):
            report = sample_report()
            change(report)
            with self.assertRaises(ValueError):
                metrics(report)
        report = sample_report()
        report["cold_build_head_native_mlf"].update(
            cold_dir_bytes=None, gc={"collection_count": 0, "world_stopped_seconds": 0.0})
        native = metrics(report)["native"]
        self.assertIsNone(native["cold_dir_bytes"])
        self.assertEqual(native["gc"]["collection_count"], 0)
        self.assertEqual(native["gc"]["world_stopped_seconds"], 0.0)

    def test_dispatch_time_window(self):
        run = dict(created_at="2026-12-11T23:00:00Z", run_started_at="2026-12-11T23:59:00Z",
                   updated_at="2026-12-12T00:00:00Z", status="completed")
        collector.check_run_time({"timestamp_utc": "2026-12-12T00:00:00.999Z"}, run)
        for stamp in ("2026-12-11T23:58:00Z", "2026-12-12T00:00:01Z", "2031-01-01T00:00:00Z"):
            with self.assertRaises(ValueError):
                collector.check_run_time({"timestamp_utc": stamp}, run)
        with self.assertRaises(ValueError):
            collector.check_run_time({"timestamp_utc": "9999-01-01T00:00:00Z"}, dict(run, status="in_progress"))

    @patch.object(collector, "git_show_field", return_value=None)
    @patch.object(collector.subprocess, "run")
    def test_dispatch_preserves_origin_and_protects_matrix_from_downgrade(self, git, _show):
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            report = sample_report()
            payload = {"sha": report["head_sha"], "run_id": "4321", "report": report}
            event.write_text(json.dumps({"client_payload": payload}))
            source = Path(tmp) / "run.json"
            run = dict(id=4321, head_sha=payload["sha"], event="push", head_branch="main",
                       created_at="2026-12-11T23:59:00Z", updated_at="2026-12-12T00:01:00Z",
                       path=".github/workflows/frozen-build-benchmark.yml", status="in_progress", conclusion=None)
            source.write_text(json.dumps(run))
            args = ["--perf-repo", tmp, "--mlf-repo", tmp, "--dispatch-event", str(event),
                    "--source-run", str(source)]
            self.assertEqual(collector.main(args), 0)
            git.assert_called_once_with(["git", "-C", tmp, "merge-base", "--is-ancestor", payload["sha"], "HEAD"],
                                        check=True)
            history = Path(tmp) / "docs/data/history.json"
            entry, = json.loads(history.read_text())["entries"]
            self.assertEqual(entry["run_url"], "https://github.com/mlf-lang/mlf/actions/runs/4321")
            self.assertEqual(entry["metrics"]["artifact_size"]["producer_emlf_bytes"], 1234)
            self.assertEqual(entry["metrics"]["artifact_size"]["program_o_bytes"], 1024)
            self.assertEqual(entry["metrics"]["native"]["cold_dir_bytes"], 5678)
            def snapshot():
                return {p: p.read_bytes() for p in Path(tmp).glob("**/data/*")}

            original = snapshot()
            collector.main(args)
            self.assertEqual(snapshot(), original)
            for fields in ({"id": 1}, {"event": "pull_request"}, {"path": "ci.yml"}, {"head_branch": "test"},
                           {"head_sha": "a" * 40}, {"status": "completed", "conclusion": "failure"}):
                source.write_text(json.dumps({**run, **fields}))
                with self.assertRaises(ValueError):
                    collector.main(args)
            source.write_text(json.dumps({**run, "status": "completed", "conclusion": "success"}))
            for key, value in (("sha", "d" * 40), ("run_id", 0)):
                event.write_text(json.dumps({"client_payload": {**payload, key: value}}))
                with self.assertRaises(ValueError):
                    collector.main(args)
            for change in (lambda r: r.update(timestamp_utc="bad"),
                           lambda r: r["matrix"]["rounds"][0]["head"].pop("native_fused"),
                           lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(cpu_seconds=88),
                           lambda r: r["cold_build_a_ghc"]["stages"][0].update(wall_seconds=float("inf"))):
                bad = sample_report()
                change(bad)
                event.write_text(json.dumps({"client_payload": {**payload, "report": bad}}))
                with self.assertRaises(ValueError):
                    collector.main(args)
            local = ["--perf-repo", tmp, "--report", str(event), "--expected-sha", payload["sha"]]
            event.write_text(json.dumps(report))
            with self.assertRaises(ValueError):
                collector.main([*local[:-1], "0" * 40])
            collector.main(local)
            del report["matrix"]
            event.write_text(json.dumps(report))
            collector.main(local)
            self.assertEqual(snapshot(), original)

    def test_recovered_source_rejects_stale_runs(self):
        old = dict(run_id="42", run_url=collector.SOURCE_RUN + "42", trigger="artifact_backfill",
                   timestamp_utc="2026-12-12T01:00:00Z", metrics=metrics(sample_report()))
        def keep(run_id, timestamp):
            return collector.keep_previous(old, dict(old, run_id=run_id, run_url=collector.SOURCE_RUN + run_id,
                                                     timestamp_utc=timestamp, trigger="repository_dispatch"))
        self.assertTrue(keep("41", "2026-12-12T01:30:00Z"))
        self.assertTrue(keep("43", "2026-12-12T00:30:00Z"))
        self.assertFalse(keep("43", "2026-12-12T01:30:00Z"))


if __name__ == "__main__":
    unittest.main()
