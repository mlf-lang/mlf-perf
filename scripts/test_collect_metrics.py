"""Test trend ingestion without compilers, secrets or edits to checked-in history."""
import copy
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


def sample_split_projection():
    return json.loads(collector.CONFIG.read_text(encoding="utf-8"))["split_projection"]


def sample_non_matrix_llvm_report(*, include_native=False):
    ghc = {
        "passed": True, "status": "passed", "jobs": 1, "cpu_pinned": 0,
        "sampled_process_tree_peak_rss_bytes": 2097152,
        "wall_seconds": 100, "cpu_seconds": 99, "peak_rss_bytes": 1048576,
        "rts": {"bytes_allocated": 123}, "artifacts": {"emlf": {"bytes": 1024}},
        "stages": [{"name": "ghc-o2-cold", "wall_seconds": 100}],
    }
    hosted = {
        **ghc, "commit_sha": "f" * 40, "reused_groups": 0, "fresh_groups": 7031,
        "producer_sha256": "a" * 64, "endpoint": "crate-plan-v1", "wall_seconds": 80,
        "output_backend": "llvm", "ncg": None,
        "stages": [
            {"name": "cold-b-head:source-to-llvm", "wall_seconds": 78},
            {"name": "cold-b-head:llvm-to-object", "wall_seconds": 1},
            {"name": "cold-b-head:native-link", "wall_seconds": 1},
        ],
        "artifacts": {"emlf": {"bytes": 1024}, "program_ll": {"bytes": 4096}, "program_o": {"bytes": 1024}},
        "cold_dir_bytes": 5678,
    }
    report = {
        "schema": "frozen-build-report-v1", "mode": "trend", "complete": True,
        "evaluation": {"passed": True}, "timestamp_utc": "2026-12-12T00:00:00Z",
        "head_sha": "f" * 40,
        "host": {"os": "linux", "machine": "x86_64", "scheduling": "linux-affinity", "cpu_pinned": 0},
        # Real benchmark.py omits output_backend on head_producer in non-matrix mode.
        "head_producer": {"ghc_version": "9.14.1", "emlf_bytes": 1234},
        "frozen_source": json.loads(collector.CONFIG.read_text())["frozen_source"],
        "cold_build_a_ghc": ghc, "cold_build_head_hosted_mlf": hosted,
    }
    if include_native:
        report["native_producer"] = {
            "setup_wall_seconds": 76, "seed_backend": "llvm", "output_backend": "llvm",
            "ncg": None, "seed_ncg": None,
        }
        report["cold_build_head_native_mlf"] = {
            **ghc, "commit_sha": "f" * 40, "reused_groups": 0, "fresh_groups": 7031,
            "producer_sha256": "b" * 64, "endpoint": "production-split-native-v1", "wall_seconds": 240,
            "output_backend": "llvm", "ncg": None,
            "stages": [{"name": "native-cold-build", "wall_seconds": 240}],
            "artifacts": {"emlf": {"bytes": 1024}, "llvm": {"bytes": 8192, "count": 10}},
            "cold_dir_bytes": 6789,
        }
    return report


def sample_modern_llvm_report():
    report = sample_report()
    report["host"] = {"os": "linux", "machine": "x86_64", "scheduling": "linux-affinity", "cpu_pinned": 0}
    report["head_producer"]["output_backend"] = "llvm"
    report["head_producer"]["ncg"] = None
    report["native_producer"]["seed_backend"] = "llvm"
    report["native_producer"]["output_backend"] = "llvm"
    report["native_producer"]["ncg"] = None
    report["native_producer"]["seed_ncg"] = None
    head = report["matrix"]["rounds"][0]["head"]
    for lane_key, lane_run in head.items():
        lane_run["output_backend"] = "llvm"
        lane_run["ncg"] = None
        if lane_key.endswith("_fused"):
            lane_run["artifacts"] = {"emlf": {"bytes": 1024}, "program_ll": {"bytes": 4096}, "program_o": {"bytes": 1024}}
        else:
            lane_run["artifacts"] = {"emlf": {"bytes": 1024}, "llvm": {"bytes": 8192, "count": 10}}
    report["cold_build_head_hosted_mlf"] = head["hosted_fused"]
    report["cold_build_head_native_mlf"] = head["native_split"]
    return report


def sample_ncg_report(*, compact=True):
    ghc = {
        "passed": True, "status": "passed", "jobs": 1, "cpu_pinned": 0,
        "sampled_process_tree_peak_rss_bytes": 2097152,
        "wall_seconds": 100, "cpu_seconds": 99, "peak_rss_bytes": 1048576,
        "rts": {"bytes_allocated": 123}, "artifacts": {"emlf": {"bytes": 1024}},
        "stages": [{"name": "ghc-o2-cold", "wall_seconds": 100}],
    }
    proj = sample_split_projection()

    def run(endpoint, producer, wall, label):
        if endpoint.startswith("production-split"):
            name = "hosted-cold-build" if producer == "a" else "native-cold-build"
            stages = [{"name": name, "wall_seconds": wall}]
            artifacts = {
                "emlf": {"bytes": 2048},
                "objects": {"bytes": 16384, "count": 10},
            }
            extra = {} if compact else {"split_projection": proj}
        else:
            stages = [
                {"name": f"{label}:source-to-object", "wall_seconds": wall - 1},
                {"name": f"{label}:native-link", "wall_seconds": 1},
            ]
            artifacts = {
                "emlf": {"bytes": 2048},
                "program_o": {"bytes": 4096},
            }
            extra = {}
        return {
            **ghc, **extra, "commit_sha": "f" * 40, "reused_groups": 0, "fresh_groups": 7031,
            "producer_sha256": producer * 64, "endpoint": endpoint, "wall_seconds": wall,
            "runtime_sha256": "c" * 64, "output_backend": "mlf-ncg", "ncg": None,
            "stages": stages, "artifacts": artifacts, "cold_dir_bytes": 5678,
        }

    head = {
        "hosted_fused": run("crate-plan-v1", "a", 50, "cold-b-head"),
        "hosted_split": run("production-split-hosted-v1", "a", 90, "cold-d-head"),
        "native_fused": run("crate-plan-native-v1", "b", 60, "cold-e-head"),
        "native_split": run("production-split-native-v1", "b", 110, "cold-c-head"),
    }
    report = {
        "schema": "frozen-build-report-v1", "mode": "trend", "complete": True,
        "evaluation": {"passed": True}, "timestamp_utc": "2026-12-12T00:05:00Z",
        "head_sha": "f" * 40,
        "host": {"os": "linux", "machine": "x86_64", "scheduling": "linux-affinity", "cpu_pinned": 0},
        "head_producer": {"ghc_version": "9.14.1", "emlf_bytes": 1234, "output_backend": "mlf-ncg"},
        "native_producer": {"setup_wall_seconds": 76, "seed_backend": "mlf-ncg", "output_backend": "mlf-ncg"},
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
    if compact:
        report["split_projection"] = proj
    return report


def metrics(report, *, series="llvm", from_dispatch=False):
    return collector.build_entry(
        report, benchmark_dir=None, producer_dir=None, mlf_repo=None,
        trigger="test", run_id="", run_url="", series=series, from_dispatch=from_dispatch,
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
            event.write_text(json.dumps({"action": "mlf-main-push", "client_payload": payload}))
            source = Path(tmp) / "run.json"
            run = dict(id=4321, head_sha=payload["sha"], event="push", head_branch="main",
                       created_at="2026-12-11T23:59:00Z", updated_at="2026-12-12T00:01:00Z",
                       path=".github/workflows/frozen-build-benchmark.yml", status="in_progress", conclusion=None)
            source.write_text(json.dumps(run))
            args = ["--perf-repo", tmp, "--mlf-repo", tmp, "--dispatch-event", str(event),
                    "--dispatch-action", "mlf-main-push", "--source-run", str(source)]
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
            for fields in ({"id": 1}, {"event": "pull_request"}, {"path": "ci.yml"},
                           {"path": ".github/workflows/frozen-build-benchmark-ncg.yml"},
                           {"head_branch": "test"},
                           {"head_sha": "a" * 40}, {"status": "completed", "conclusion": "failure"}):
                source.write_text(json.dumps({**run, **fields}))
                with self.assertRaises(ValueError):
                    collector.main(args)
            source.write_text(json.dumps({**run, "status": "completed", "conclusion": "success"}))
            for key, value in (("sha", "d" * 40), ("run_id", 0)):
                event.write_text(json.dumps({"action": "mlf-main-push", "client_payload": {**payload, key: value}}))
                with self.assertRaises(ValueError):
                    collector.main(args)
            for change in (lambda r: r.update(timestamp_utc="bad"),
                           lambda r: r["matrix"]["rounds"][0]["head"].pop("native_fused"),
                           lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(cpu_seconds=88),
                           lambda r: r["cold_build_a_ghc"]["stages"][0].update(wall_seconds=float("inf"))):
                bad = sample_report()
                change(bad)
                event.write_text(json.dumps({"action": "mlf-main-push", "client_payload": {**payload, "report": bad}}))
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

    def test_published_ncg_history_matches_collector_order(self):
        root = Path(__file__).resolve().parents[1]
        rows = collector.load_jsonl(root / "data/history-ncg.jsonl")
        published = json.loads((root / "docs/data/history-ncg.json").read_text(encoding="utf-8"))
        self.assertEqual(published["schema"], "mlf-perf-history-ncg-v1")
        self.assertEqual(published["backend"], "mlf-ncg")
        self.assertEqual(published["count"], len(rows))
        self.assertEqual(rows, sorted(rows, key=collector.sort_key))
        self.assertEqual(published["entries"], rows)

    def test_llvm_accepts_modern_program_o_and_ncg_commit_message(self):
        modern = sample_modern_llvm_report()
        entry = collector.build_entry(
            modern, benchmark_dir=None, producer_dir=None, mlf_repo=None,
            trigger="repository_dispatch", run_id="1", run_url=collector.SOURCE_RUN + "1",
            commit_message="Enable mlf-ncg cross-target check while keeping llvm default",
            series="llvm", from_dispatch=True,
        )
        self.assertEqual(entry["metrics"]["artifact_size"]["program_o_bytes"], 1024)
        self.assertEqual(entry["metrics"]["artifact_size"]["program_ll_bytes"], 4096)
        self.assertEqual(entry["metrics"]["native"]["llvm_bytes"], 8192)
        self.assertEqual(entry["metrics"]["native"]["llvm_file_count"], 10)
        self.assertIn("mlf-ncg", entry["commit_message"])

    @patch.object(collector, "git_show_field", return_value=None)
    @patch.object(collector.subprocess, "run")
    def test_ncg_dispatch_isolates_llvm_files_and_supports_same_sha_dual_storage(self, git, _show):
        import hashlib
        import shutil

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            perf = Path(tmp) / "perf"
            (perf / "data").mkdir(parents=True)
            (perf / "docs" / "data").mkdir(parents=True)
            llvm_files = [
                perf / "data/history.jsonl",
                perf / "docs/data/history.json",
                perf / "data/backfill-skipped.json",
            ]
            for rel in ("data/history.jsonl", "docs/data/history.json", "data/backfill-skipped.json"):
                shutil.copy2(root / rel, perf / rel)
            before_hashes = {str(p.relative_to(perf)): hashlib.sha256(p.read_bytes()).hexdigest() for p in llvm_files}

            ncg_report = sample_ncg_report(compact=True)
            sha = ncg_report["head_sha"]
            event = Path(tmp) / "ncg-event.json"
            event.write_text(json.dumps({
                "action": "mlf-main-push-ncg",
                "client_payload": {"sha": sha, "run_id": "9001", "report": ncg_report},
            }))
            source = Path(tmp) / "ncg-run.json"
            run = dict(id=9001, head_sha=sha, event="push", head_branch="main",
                       created_at="2026-12-12T00:00:00Z", updated_at="2026-12-12T00:10:00Z",
                       path=".github/workflows/frozen-build-benchmark-ncg.yml", status="completed", conclusion="success")
            source.write_text(json.dumps(run))
            args = [
                "--series", "mlf-ncg", "--perf-repo", str(perf), "--mlf-repo", tmp,
                "--dispatch-event", str(event), "--dispatch-action", "mlf-main-push-ncg",
                "--source-run", str(source),
            ]
            self.assertEqual(collector.main(args), 0)
            self.assertEqual(git.call_args_list, [
                unittest.mock.call(["git", "-C", tmp, "merge-base", "--is-ancestor", sha, "HEAD"], check=True),
                unittest.mock.call(
                    ["git", "-C", tmp, "merge-base", "--is-ancestor", collector.NCG_FLOOR_COMMIT, sha],
                    check=True,
                ),
            ])
            after_hashes = {str(p.relative_to(perf)): hashlib.sha256(p.read_bytes()).hexdigest() for p in llvm_files}
            self.assertEqual(after_hashes, before_hashes)
            self.assertFalse((perf / "data/backfill-skipped-ncg.json").exists())

            ncg_rows = collector.load_jsonl(perf / "data/history-ncg.jsonl")
            self.assertEqual(len(ncg_rows), 1)
            ncg_entry = ncg_rows[0]
            self.assertEqual(ncg_entry["backend"], "mlf-ncg")
            self.assertEqual(ncg_entry["seed_backend"], "mlf-ncg")
            self.assertEqual(ncg_entry["output_backend"], "mlf-ncg")
            self.assertEqual(ncg_entry["metrics"]["wall_time"]["emlf_ncg_obj_s"], 49.0)
            self.assertEqual(ncg_entry["metrics"]["wall_time"]["emlf_link_s"], 1.0)
            self.assertIsNone(ncg_entry["metrics"]["wall_time"]["emlf_frontend_s"])
            self.assertIsNone(ncg_entry["metrics"]["wall_time"]["emlf_llvm_obj_s"])
            self.assertIsNone(ncg_entry["metrics"]["artifact_size"]["program_ll_bytes"])
            self.assertEqual(ncg_entry["metrics"]["artifact_size"]["program_o_bytes"], 4096)
            self.assertIsNone(ncg_entry["metrics"]["native"]["llvm_bytes"])
            self.assertEqual(ncg_entry["metrics"]["native"]["objects_bytes"], 16384)
            self.assertEqual(ncg_entry["metrics"]["native"]["objects_file_count"], 10)
            self.assertEqual(ncg_entry["metrics"]["matrix"]["backend"], "mlf-ncg")
            ncg_pages = json.loads((perf / "docs/data/history-ncg.json").read_text())
            self.assertEqual(ncg_pages["schema"], "mlf-perf-history-ncg-v1")
            self.assertEqual(ncg_pages["backend"], "mlf-ncg")
            self.assertEqual(ncg_pages["entries"], ncg_rows)

            # Idempotent duplicate replay leaves NCG files byte-identical.
            ncg_jsonl_bytes = (perf / "data/history-ncg.jsonl").read_bytes()
            ncg_pages_bytes = (perf / "docs/data/history-ncg.json").read_bytes()
            self.assertEqual(collector.main(args), 0)
            self.assertEqual((perf / "data/history-ncg.jsonl").read_bytes(), ncg_jsonl_bytes)
            self.assertEqual((perf / "docs/data/history-ncg.json").read_bytes(), ncg_pages_bytes)

            # Same-run conflict rejected.
            bad_ncg = sample_ncg_report(compact=True)
            bad_ncg["matrix"]["rounds"][0]["head"]["hosted_fused"]["wall_seconds"] = 51
            bad_ncg["matrix"]["rounds"][0]["head"]["hosted_fused"]["stages"][0]["wall_seconds"] = 50
            bad_ncg["cold_build_head_hosted_mlf"] = bad_ncg["matrix"]["rounds"][0]["head"]["hosted_fused"]
            event.write_text(json.dumps({
                "action": "mlf-main-push-ncg",
                "client_payload": {"sha": sha, "run_id": "9001", "report": bad_ncg},
            }))
            with self.assertRaises(ValueError):
                collector.main(args)

            # Dual storage: storing LLVM for the exact same commit_sha leaves NCG untouched.
            llvm_report = sample_modern_llvm_report()
            llvm_event = Path(tmp) / "llvm-event.json"
            llvm_event.write_text(json.dumps({
                "action": "mlf-main-push",
                "client_payload": {"sha": sha, "run_id": "9002", "report": llvm_report},
            }))
            llvm_source = Path(tmp) / "llvm-run.json"
            llvm_source.write_text(json.dumps({**run, "id": 9002, "path": ".github/workflows/frozen-build-benchmark.yml"}))
            self.assertEqual(collector.main([
                "--series", "llvm", "--perf-repo", str(perf), "--mlf-repo", tmp,
                "--dispatch-event", str(llvm_event), "--dispatch-action", "mlf-main-push",
                "--source-run", str(llvm_source),
            ]), 0)
            self.assertEqual((perf / "data/history-ncg.jsonl").read_bytes(), ncg_jsonl_bytes)
            self.assertEqual((perf / "docs/data/history-ncg.json").read_bytes(), ncg_pages_bytes)
            llvm_shas = {row["commit_sha"] for row in collector.load_jsonl(perf / "data/history.jsonl")}
            self.assertIn(sha, llvm_shas)

            # Full local report without top-level split_projection (split lanes carry it).
            local_ncg = sample_ncg_report(compact=False)
            local_ncg["head_sha"] = "e" * 40
            for lane in local_ncg["matrix"]["rounds"][0]["head"].values():
                lane["commit_sha"] = "e" * 40
            local_path = Path(tmp) / "local-ncg.json"
            local_path.write_text(json.dumps(local_ncg))
            # Local persistence requires --mlf-repo for floor and main ancestry verification.
            with self.assertRaises(ValueError):
                collector.main([
                    "--series", "mlf-ncg", "--perf-repo", str(perf),
                    "--report", str(local_path), "--expected-sha", "e" * 40,
                ])
            self.assertEqual(collector.main([
                "--series", "mlf-ncg", "--perf-repo", str(perf), "--mlf-repo", tmp,
                "--main-ref", "e" * 40,
                "--report", str(local_path), "--expected-sha", "e" * 40,
            ]), 0)
            self.assertEqual(len(collector.load_jsonl(perf / "data/history-ncg.jsonl")), 2)

            # Same-SHA benchmark_dir check: NCG does not overwrite program_o_bytes with None.
            entry_with_dir = collector.build_entry(
                local_ncg, benchmark_dir=Path(tmp), producer_dir=None, mlf_repo=None,
                trigger="workflow_dispatch", run_id="", run_url="", series="mlf-ncg",
            )
            self.assertEqual(entry_with_dir["metrics"]["artifact_size"]["program_o_bytes"], 4096)
            self.assertEqual(entry_with_dir["metrics"]["native"]["cold_dir_bytes"], 5678)

    def test_non_matrix_llvm_compatibility_and_no_matrix_downgrade(self):
        # Real non-matrix A+B (include_native=false) and A+B+C omit head_producer.output_backend.
        ab = sample_non_matrix_llvm_report(include_native=False)
        ab_metrics = metrics(ab, series="llvm")
        self.assertEqual(ab_metrics["wall_time"]["emlf_s"], 80)
        self.assertIsNone(ab_metrics["native"])
        self.assertEqual(ab_metrics["artifact_size"]["program_ll_bytes"], 4096)
        self.assertEqual(ab_metrics["artifact_size"]["program_o_bytes"], 1024)

        abc = sample_non_matrix_llvm_report(include_native=True)
        abc_metrics = metrics(abc, series="llvm")
        self.assertEqual(abc_metrics["native"]["wall_s"], 240)
        self.assertEqual(abc_metrics["native"]["llvm_file_count"], 10)

        # Resampling an existing matrix SHA with modern non-matrix A+B succeeds without downgrading.
        with tempfile.TemporaryDirectory() as tmp:
            matrix_path = Path(tmp) / "matrix.json"
            ab_path = Path(tmp) / "ab.json"
            matrix_report = sample_modern_llvm_report()
            matrix_path.write_text(json.dumps(matrix_report))
            ab_path.write_text(json.dumps(ab))
            self.assertEqual(collector.main([
                "--series", "llvm", "--perf-repo", tmp,
                "--report", str(matrix_path), "--expected-sha", matrix_report["head_sha"],
            ]), 0)
            before = (Path(tmp) / "data/history.jsonl").read_bytes()
            self.assertEqual(collector.main([
                "--series", "llvm", "--perf-repo", tmp,
                "--report", str(ab_path), "--expected-sha", ab["head_sha"],
            ]), 0)
            self.assertEqual((Path(tmp) / "data/history.jsonl").read_bytes(), before)

    def test_canonical_ncg_compact_fixture_under_budget_and_ingests(self):
        fixture_path = Path(__file__).resolve().parent / "fixtures/mlf-main-push-ncg-sample.json"
        event = json.loads(fixture_path.read_text(encoding="utf-8"))
        compact_body = json.dumps(
            {"event_type": event["action"], "client_payload": event["client_payload"]},
            separators=(",", ":"),
            allow_nan=False,
        )
        self.assertLess(len(compact_body.encode("utf-8")), 65535)
        sha = event["client_payload"]["sha"]
        run_id = int(event["client_payload"]["run_id"])
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source-run.json"
            source.write_text(json.dumps({
                "id": run_id, "head_sha": sha, "event": "push", "head_branch": "main",
                "created_at": "2026-12-21T00:00:00Z", "updated_at": "2026-12-21T00:10:00Z",
                "path": ".github/workflows/frozen-build-benchmark-ncg.yml",
                "status": "completed", "conclusion": "success",
            }))
            with patch.object(collector.subprocess, "run"), patch.object(collector, "git_show_field", return_value=None):
                self.assertEqual(collector.main([
                    "--series", "mlf-ncg", "--perf-repo", tmp, "--mlf-repo", tmp,
                    "--dispatch-event", str(fixture_path), "--dispatch-action", "mlf-main-push-ncg",
                    "--source-run", str(source),
                ]), 0)
            entry, = collector.load_jsonl(Path(tmp) / "data/history-ncg.jsonl")
            self.assertEqual(entry["commit_sha"], sha)
            self.assertEqual(entry["metrics"]["native"]["objects_file_count"], 10)

    def test_local_ncg_import_requires_floor_and_main_ancestry(self):
        import subprocess as sp

        def git(repo, *args):
            return sp.check_output(["git", "-C", str(repo), *args], text=True).strip()

        def commit(repo, name, content, msg):
            (repo / name).write_text(content, encoding="utf-8")
            git(repo, "add", name)
            git(repo, "commit", "-m", msg)
            return git(repo, "rev-parse", "HEAD")

        with tempfile.TemporaryDirectory() as tmp:
            mlf = Path(tmp) / "mlf"
            perf = Path(tmp) / "perf"
            mlf.mkdir()
            perf.mkdir()
            git(mlf, "init", "-b", "main")
            git(mlf, "config", "user.name", "Test")
            git(mlf, "config", "user.email", "test@example.com")
            pre_floor = commit(mlf, "f.txt", "0\n", "pre floor")
            floor = commit(mlf, "f.txt", "1\n", "floor")
            target = commit(mlf, "f.txt", "2\n", "target")
            main_sha = commit(mlf, "f.txt", "3\n", "main tip")
            git(mlf, "checkout", "-b", "side", floor)
            side = commit(mlf, "side.txt", "s\n", "off main")

            def write_report(sha):
                rep = sample_ncg_report(compact=False)
                rep["head_sha"] = sha
                for lane in rep["matrix"]["rounds"][0]["head"].values():
                    lane["commit_sha"] = sha
                p = Path(tmp) / f"{sha[:8]}.json"
                p.write_text(json.dumps(rep))
                return p

            # Valid target checked out detached: allowed with explicit main_sha upper bound.
            git(mlf, "checkout", "--detach", target)
            target_report = write_report(target)
            with self.assertRaises(ValueError):
                collector.main([
                    "--series", "mlf-ncg", "--perf-repo", str(perf),
                    "--report", str(target_report), "--expected-sha", target,
                ])
            self.assertEqual(collector.main([
                "--series", "mlf-ncg", "--perf-repo", str(perf), "--mlf-repo", str(mlf),
                "--ncg-floor-commit", floor, "--main-ref", main_sha,
                "--report", str(target_report), "--expected-sha", target,
            ]), 0)

            # Pre-floor rejected.
            pre_report = write_report(pre_floor)
            with self.assertRaises(sp.CalledProcessError):
                collector.main([
                    "--series", "mlf-ncg", "--perf-repo", str(perf), "--mlf-repo", str(mlf),
                    "--ncg-floor-commit", floor, "--main-ref", main_sha,
                    "--report", str(pre_report), "--expected-sha", pre_floor,
                ])

            # Off-main side branch rejected even when HEAD is checked out at side.
            git(mlf, "checkout", "--detach", side)
            side_report = write_report(side)
            with self.assertRaises(sp.CalledProcessError):
                collector.main([
                    "--series", "mlf-ncg", "--perf-repo", str(perf), "--mlf-repo", str(mlf),
                    "--ncg-floor-commit", floor, "--main-ref", main_sha,
                    "--report", str(side_report), "--expected-sha", side,
                ])

    def test_bidirectional_cross_event_and_semantic_rejection(self):
        import subprocess as sp

        # Cross-series direct validation.
        with self.assertRaises(ValueError):
            metrics(sample_ncg_report(compact=True), series="llvm", from_dispatch=True)
        with self.assertRaises(ValueError):
            metrics(sample_report(), series="mlf-ncg", from_dispatch=True)
        with self.assertRaises(ValueError):
            metrics(sample_modern_llvm_report(), series="mlf-ncg", from_dispatch=True)

        # Negative LLVM cases (partial axes, external NCG, relabeled NCG stages/artifacts, Darwin).
        llvm_mutations = [
            lambda r: r.update(backend_matrix_requested=True),
            lambda r: r.update(backend_matrix={}),
            lambda r: r.update(backend="mlf-ncg"),
            lambda r: r.update(seed_backend="mlf-ncg"),
            lambda r: r["head_producer"].update(seed_backend="mlf-ncg"),
            lambda r: r["cold_build_a_ghc"].update(output_backend="mlf-ncg"),
            lambda r: r["head_producer"].update(ncg={"path": "/tmp/ncg", "sha256": "0" * 64}),
            lambda r: r["native_producer"].update(seed_ncg={"path": "/tmp/ncg", "sha256": "0" * 64}),
            lambda r: r["head_producer"].pop("output_backend"),
            lambda r: r["native_producer"].pop("seed_backend"),
            lambda r: r["native_producer"].update(seed_backend="mlf-ncg"),
            lambda r: r["native_producer"].update(output_backend="cpp-ncg"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(output_backend="mlf-ncg"),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"].update(
                stages=[{"name": "cold-b-head:source-to-object", "wall_seconds": 79},
                        {"name": "cold-b-head:native-link", "wall_seconds": 1}]),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"]["artifacts"].pop("program_ll"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"].update(
                objects={"bytes": 100, "count": 1}),
            lambda r: r["host"].update(os="darwin"),
            lambda r: r["host"].update(machine="arm64"),
            lambda r: r["host"].update(scheduling="system"),
            lambda r: r["host"].update(cpu_model="M4"),
        ]
        for idx, mutate in enumerate(llvm_mutations):
            bad = sample_modern_llvm_report()
            mutate(bad)
            with self.assertRaises(ValueError, msg=f"llvm mutation {idx} should fail"):
                metrics(bad, series="llvm", from_dispatch=True)

        # Stripped/axis-less LLVM with stray backend field, NCG stages, or split objects must still fail LLVM.
        for mutate in (
            lambda r: r.update(output_backend="mlf-ncg"),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"].update(
                stages=[{"name": "test:source-to-object", "wall_seconds": 79},
                        {"name": "test:native-link", "wall_seconds": 1}]),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"].update(
                objects={"bytes": 100, "count": 1}),
        ):
            bad = sample_report()
            mutate(bad)
            with self.assertRaises(ValueError):
                metrics(bad, series="llvm")

        def flip_one_hex(digest):
            return ("0" if digest[0] != "0" else "1") + digest[1:]

        # Negative NCG cases.
        ncg_mutations = [
            lambda r: r.update(backend_matrix_requested=True),
            lambda r: r.update(backend_matrix={}),
            lambda r: r["host"].pop("os"),
            lambda r: r["host"].update(os="darwin"),
            lambda r: r["host"].update(machine="arm64"),
            lambda r: r["host"].update(scheduling="system"),
            lambda r: r["host"].update(cpu_model="Intel"),
            lambda r: r["host"].update(cpu_pinned=True),
            lambda r: r["head_producer"].pop("output_backend"),
            lambda r: r["head_producer"].update(output_backend="llvm"),
            lambda r: r["head_producer"].update(ncg={"path": "/tmp/x", "sha256": "0" * 64}),
            lambda r: r["native_producer"].pop("seed_backend"),
            lambda r: r["native_producer"].update(seed_backend="llvm"),
            lambda r: r["native_producer"].update(output_backend="cpp-ncg"),
            lambda r: r["native_producer"].update(seed_ncg={"path": "/tmp/x", "sha256": "0" * 64}),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(output_backend="llvm"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(seed_backend="llvm"),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"].update(
                stages=[{"name": "cold-b-head:source-to-llvm", "wall_seconds": 48},
                        {"name": "cold-b-head:llvm-to-object", "wall_seconds": 1},
                        {"name": "cold-b-head:native-link", "wall_seconds": 1}]),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"]["artifacts"].update(
                program_ll={"bytes": 100}),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_fused"]["artifacts"].pop("program_o"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"].update(
                llvm={"bytes": 100, "count": 1}),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"].pop("objects"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"]["objects"].update(count=0),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"]["objects"].update(count=1),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"]["objects"].update(count=9),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_split"]["artifacts"]["objects"].update(count=11),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_split"]["artifacts"]["objects"].update(count=1),
            lambda r: r["matrix"]["rounds"][0]["head"]["hosted_split"]["artifacts"].pop("objects"),
            lambda r: r["matrix"]["rounds"][0]["head"].pop("native_fused"),
            lambda r: r["matrix"]["rounds"][0]["head"]["native_fused"].update(status="failed", passed=False),
            lambda r: r.pop("split_projection"),
            lambda r: r["split_projection"].update(profile="other"),
            lambda r: r["split_projection"].update(manifest_sha256="bad"),
            lambda r: r["split_projection"].update(
                source_manifest_sha256=flip_one_hex(r["split_projection"]["source_manifest_sha256"])),
            lambda r: r["split_projection"].update(
                unmodified_manifest_sha256=flip_one_hex(r["split_projection"]["unmodified_manifest_sha256"])),
            lambda r: r["split_projection"].update(
                manifest_sha256=flip_one_hex(r["split_projection"]["manifest_sha256"])),
            lambda r: r["split_projection"].update(
                manifests_sha256=flip_one_hex(r["split_projection"]["manifests_sha256"])),
            lambda r: r["split_projection"].update(
                workload_sha256=flip_one_hex(r["split_projection"]["workload_sha256"])),
        ]
        for idx, mutate in enumerate(ncg_mutations):
            bad = sample_ncg_report(compact=True)
            mutate(bad)
            bad["cold_build_head_hosted_mlf"] = bad["matrix"]["rounds"][0]["head"].get("hosted_fused", bad["cold_build_head_hosted_mlf"])
            bad["cold_build_head_native_mlf"] = bad["matrix"]["rounds"][0]["head"].get("native_split", bad["cold_build_head_native_mlf"])
            with self.assertRaises(ValueError, msg=f"ncg mutation {idx} should fail"):
                metrics(bad, series="mlf-ncg", from_dispatch=True)

        # Local NCG report must have valid authoritative split_projection on both split lanes.
        local_both_missing = sample_ncg_report(compact=False)
        local_both_missing["split_projection"] = sample_split_projection()
        for k in ("hosted_split", "native_split"):
            local_both_missing["matrix"]["rounds"][0]["head"][k].pop("split_projection")
        with self.assertRaises(ValueError):
            metrics(local_both_missing, series="mlf-ncg", from_dispatch=False)

        local_both_wrong = sample_ncg_report(compact=False)
        tampered = sample_split_projection()
        tampered["workload_sha256"] = flip_one_hex(tampered["workload_sha256"])
        for k in ("hosted_split", "native_split"):
            local_both_wrong["matrix"]["rounds"][0]["head"][k]["split_projection"] = dict(tampered)
        with self.assertRaises(ValueError):
            metrics(local_both_wrong, series="mlf-ncg", from_dispatch=False)

        # CLI-level checks: action mismatch, SHA-only dispatch, --record-skip, pre-floor ancestry.
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            source = Path(tmp) / "run.json"
            sha = "f" * 40
            run = dict(id=77, head_sha=sha, event="push", head_branch="main",
                       created_at="2026-12-12T00:00:00Z", updated_at="2026-12-12T00:10:00Z",
                       path=".github/workflows/frozen-build-benchmark-ncg.yml", status="completed", conclusion="success")
            source.write_text(json.dumps(run))
            base = ["--perf-repo", tmp, "--mlf-repo", tmp, "--dispatch-event", str(event), "--source-run", str(source)]
            with patch.object(collector.subprocess, "run"):
                # Bidirectional cross-workflow-path and missing-path rejection.
                event.write_text(json.dumps({"action": "mlf-main-push-ncg", "client_payload": {"sha": sha, "run_id": 77, "report": sample_ncg_report()}}))
                for bad_run in (
                    {**run, "path": ".github/workflows/frozen-build-benchmark.yml"},
                    {k: v for k, v in run.items() if k != "path"},
                ):
                    source.write_text(json.dumps(bad_run))
                    with self.assertRaisesRegex(ValueError, "Invalid main dispatch provenance"):
                        collector.main([*base, "--series", "mlf-ncg", "--dispatch-action", "mlf-main-push-ncg"])
                event.write_text(json.dumps({"action": "mlf-main-push", "client_payload": {"sha": sha, "run_id": 77, "report": sample_modern_llvm_report()}}))
                for bad_run in (
                    {**run, "path": ".github/workflows/frozen-build-benchmark-ncg.yml"},
                    {k: v for k, v in run.items() if k != "path"},
                ):
                    source.write_text(json.dumps(bad_run))
                    with self.assertRaisesRegex(ValueError, "Invalid main dispatch provenance"):
                        collector.main([*base, "--series", "llvm", "--dispatch-action", "mlf-main-push"])
                source.write_text(json.dumps(run))
                # Missing action
                event.write_text(json.dumps({"client_payload": {"sha": sha, "run_id": 77, "report": sample_ncg_report()}}))
                with self.assertRaises(ValueError):
                    collector.main([*base, "--series", "mlf-ncg"])
                # Mismatched action vs series
                event.write_text(json.dumps({"action": "mlf-main-push", "client_payload": {"sha": sha, "run_id": 77, "report": sample_ncg_report()}}))
                with self.assertRaises(ValueError):
                    collector.main([*base, "--series", "mlf-ncg"])
                event.write_text(json.dumps({"action": "mlf-main-push-ncg", "client_payload": {"sha": sha, "run_id": 77, "report": sample_ncg_report()}}))
                with self.assertRaises(ValueError):
                    collector.main([*base, "--series", "llvm"])
                with self.assertRaises(ValueError):
                    collector.main([*base, "--series", "mlf-ncg", "--dispatch-action", "mlf-main-push"])
                # SHA-only rejected on mlf-main-push-ncg
                event.write_text(json.dumps({"action": "mlf-main-push-ncg", "client_payload": {"sha": sha}}))
                with self.assertRaises(ValueError):
                    collector.main([*base, "--series", "mlf-ncg"])
                # --record-skip rejected on mlf-ncg
                with self.assertRaises(ValueError):
                    collector.main(["--perf-repo", tmp, "--series", "mlf-ncg", "--record-skip", "--skip-sha", sha])
            # Pre-floor ancestry failure propagated
            event.write_text(json.dumps({"action": "mlf-main-push-ncg", "client_payload": {"sha": sha, "run_id": 77, "report": sample_ncg_report()}}))
            def fail_floor(cmd, check):
                if collector.NCG_FLOOR_COMMIT in cmd:
                    raise sp.CalledProcessError(1, cmd)
            with patch.object(collector.subprocess, "run", side_effect=fail_floor):
                with self.assertRaises(sp.CalledProcessError):
                    collector.main([*base, "--series", "mlf-ncg"])

    def test_cross_seed_llvm_validation_and_ratios(self):
        base = sample_ncg_report(compact=True)
        head_lanes = base["matrix"]["rounds"][0]["head"]
        nf = copy.deepcopy(head_lanes["native_fused"])
        ns = copy.deepcopy(head_lanes["native_split"])
        nf["wall_seconds"] = 75.0
        ns["wall_seconds"] = 100.0
        nf["producer_sha256"] = "c" * 64
        ns["producer_sha256"] = "c" * 64
        base["cross_seed_llvm"] = {
            "seed_backend": "llvm",
            "output_backend": "mlf-ncg",
            "native_producer": {
                "seed_backend": "llvm",
                "output_backend": "mlf-ncg",
                "setup_wall_seconds": 95.5,
            },
            "lanes": {
                "native_fused": nf,
                "native_split": ns,
            },
        }
        out = metrics(base, series="mlf-ncg", from_dispatch=True)
        cs = out["cross_seed_llvm"]
        self.assertEqual(cs["seed_backend"], "llvm")
        self.assertEqual(cs["output_backend"], "mlf-ncg")
        self.assertEqual(cs["setup_wall_s"], 95.5)
        self.assertAlmostEqual(cs["ratios"]["fused_ncg_seed_over_llvm_seed"], 60.0 / 75.0, places=5)
        self.assertAlmostEqual(cs["ratios"]["split_ncg_seed_over_llvm_seed"], 110.0 / 100.0, places=5)

        # Fail closed on llvm series
        llvm_rep = sample_modern_llvm_report()
        llvm_rep["cross_seed_llvm"] = copy.deepcopy(base["cross_seed_llvm"])
        with self.assertRaisesRegex(ValueError, "llvm series rejects cross_seed_llvm"):
            metrics(llvm_rep, series="llvm", from_dispatch=True)

        # Fail closed on wrong seed_backend / output_backend / IR leakage / missing lane
        bad_seed = copy.deepcopy(base)
        bad_seed["cross_seed_llvm"]["seed_backend"] = "mlf-ncg"
        with self.assertRaises(ValueError):
            metrics(bad_seed, series="mlf-ncg", from_dispatch=True)

        bad_ir = copy.deepcopy(base)
        bad_ir["cross_seed_llvm"]["lanes"]["native_fused"]["artifacts"]["program_ll"] = {"bytes": 10}
        with self.assertRaises(ValueError):
            metrics(bad_ir, series="mlf-ncg", from_dispatch=True)

        bad_lanes = copy.deepcopy(base)
        del bad_lanes["cross_seed_llvm"]["lanes"]["native_split"]
        with self.assertRaises(ValueError):
            metrics(bad_lanes, series="mlf-ncg", from_dispatch=True)

    def test_pinned_codegen_validation_and_ratios(self):
        base = sample_ncg_report(compact=True)
        nf = base["matrix"]["rounds"][0]["head"]["native_fused"]
        pin_sha = "b58dab38143101ee877f81bdeeb403514900e07a"

        def pin_lane(seed_key: str, wall: float, endpoint: str):
            run = copy.deepcopy(nf)
            run["commit_sha"] = pin_sha
            run["endpoint"] = endpoint
            run["wall_seconds"] = wall
            run["stages"] = [
                {"name": f"pinned-{seed_key}:source-to-object", "wall_seconds": wall - 1.0},
                {"name": f"pinned-{seed_key}:native-link", "wall_seconds": 1.0},
            ]
            return run

        base["pinned_codegen"] = {
            "schema": "pinned-codegen-v1",
            "pin_commit": pin_sha,
            "pin_source_tree_sha256": "1" * 64,
            "pin_runtime_tree_sha256": "2" * 64,
            "compiler_runtime_tree_sha256": "3" * 64,
            "output_backend": "mlf-ncg",
            "setup_wall_seconds": {"ghc_seed": 0.0, "llvm_seed": 70.0, "ncg_seed": 45.0},
            "lanes": {
                "ghc_seed": pin_lane("ghc-seed", 44.0, "crate-plan-v1"),
                "llvm_seed": pin_lane("llvm-seed", 56.0, "crate-plan-native-v1"),
                "ncg_seed": pin_lane("ncg-seed", 50.0, "crate-plan-native-v1"),
            },
        }
        out = metrics(base, series="mlf-ncg", from_dispatch=True)
        pc = out["pinned_codegen"]
        self.assertEqual(pc["pin_commit"], pin_sha)
        self.assertEqual(pc["pin_commit_short"], "b58dab3")
        self.assertEqual(pc["setup_wall_s"]["ncg_seed"], 45.0)
        self.assertAlmostEqual(pc["ratios"]["ncg_over_llvm_wall"], 50.0 / 56.0, places=5)
        self.assertAlmostEqual(pc["ratios"]["ncg_over_ghc_wall"], 50.0 / 44.0, places=5)
        self.assertAlmostEqual(pc["ratios"]["llvm_over_ghc_wall"], 56.0 / 44.0, places=5)

        # Reject on llvm series
        llvm_rep = sample_modern_llvm_report()
        llvm_rep["pinned_codegen"] = copy.deepcopy(base["pinned_codegen"])
        with self.assertRaisesRegex(ValueError, "llvm series rejects pinned_codegen"):
            metrics(llvm_rep, series="llvm", from_dispatch=True)

        # Reject IR leakage
        bad_ir = copy.deepcopy(base)
        bad_ir["pinned_codegen"]["lanes"]["ncg_seed"]["artifacts"]["program_ll"] = {"bytes": 12}
        with self.assertRaises(ValueError):
            metrics(bad_ir, series="mlf-ncg", from_dispatch=True)

        # Reject mismatched lane commit_sha
        bad_sha = copy.deepcopy(base)
        bad_sha["pinned_codegen"]["lanes"]["llvm_seed"]["commit_sha"] = "a" * 40
        with self.assertRaises(ValueError):
            metrics(bad_sha, series="mlf-ncg", from_dispatch=True)


if __name__ == "__main__":
    unittest.main()
