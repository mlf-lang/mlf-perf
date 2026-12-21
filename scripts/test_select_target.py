"""Test target selection ancestry guards and workflow isolation contracts (stdlib only)."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import select_target as selector


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
    ).strip()


def commit_file(repo: Path, name: str, content: str, message: str) -> str:
    (repo / name).write_text(content, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class SelectTargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mlf = Path(self.tmp.name) / "mlf"
        self.perf = Path(self.tmp.name) / "perf"
        self.mlf.mkdir()
        (self.perf / "data").mkdir(parents=True)
        git(self.mlf, "init", "-b", "main")
        git(self.mlf, "config", "user.name", "Test")
        git(self.mlf, "config", "user.email", "test@example.com")
        self.pre_floor = commit_file(self.mlf, "a.txt", "0\n", "pre floor")
        self.floor = commit_file(self.mlf, "a.txt", "1\n", "floor")
        self.mid = commit_file(self.mlf, "a.txt", "2\n", "mid")
        self.head_main = commit_file(self.mlf, "a.txt", "3\n", "head main")
        git(self.mlf, "checkout", "-b", "side", self.floor)
        self.side = commit_file(self.mlf, "b.txt", "side\n", "side branch")
        git(self.mlf, "checkout", "main")

    def call(self, **overrides):
        params = dict(
            event_name="workflow_dispatch",
            input_ref="main",
            dispatch_sha="",
            include_native=True,
            mlf_repo=self.mlf,
            perf_repo=self.perf,
            stop_commit=self.pre_floor,
            native_floor_commit=self.floor,
            series="mlf-ncg",
            ncg_floor_commit=self.floor,
        )
        params.update(overrides)
        return selector.select_target(**params)

    def test_ncg_accepts_descendants_of_floor_on_main(self):
        for ref, expected in (
            ("main", self.head_main),
            ("HEAD", self.head_main),
            (self.head_main, self.head_main),
            (self.mid, self.mid),
            (self.floor, self.floor),
        ):
            picked = self.call(input_ref=ref)
            self.assertTrue(picked["should_run"])
            self.assertEqual(picked["target_ref"], expected)
            self.assertFalse(picked["is_backfill"])
            self.assertTrue(picked["try_native"])

    def test_ncg_rejects_pre_floor_side_branch_auto_and_non_dispatch(self):
        for overrides in (
            {"input_ref": self.pre_floor},
            {"input_ref": self.side},
            {"include_native": False},
            {"input_ref": "auto"},
            {"input_ref": "backfill"},
            {"input_ref": ""},
            {"event_name": "schedule"},
            {"event_name": "repository_dispatch", "dispatch_sha": self.head_main},
        ):
            with self.assertRaises(ValueError, msg=str(overrides)):
                self.call(**overrides)

    def test_llvm_preserves_existing_selection_behavior(self):
        explicit = self.call(series="llvm", input_ref=self.pre_floor, include_native=False)
        self.assertEqual(explicit["target_ref"], self.pre_floor)
        self.assertFalse(explicit["try_native"])
        sched = self.call(series="llvm", event_name="schedule", input_ref="")
        self.assertTrue(sched["should_run"])
        self.assertEqual(sched["target_ref"], self.head_main)
        disp = self.call(series="llvm", event_name="repository_dispatch", dispatch_sha=self.mid)
        self.assertEqual(disp["target_ref"], self.mid)

    def test_workflow_isolation_contracts(self):
        root = Path(__file__).resolve().parents[1]
        benchmark = (root / ".github/workflows/benchmark.yml").read_text(encoding="utf-8")
        pages = (root / ".github/workflows/pages.yml").read_text(encoding="utf-8")
        self.assertIn("group: mlf-perf-benchmark", benchmark)
        self.assertIn("types: [mlf-main-push, mlf-main-push-ncg]", benchmark)
        self.assertIn("4532101ed9df62e2b172a64098992edb3a3a33d2", benchmark)
        self.assertIn("--seed-backend mlf-ncg", benchmark)
        self.assertIn("--output-backend mlf-ncg", benchmark)
        self.assertIn("--dispatch-action \"$DISPATCH_ACTION\"", benchmark)
        self.assertIn("main_sha=\"$(git rev-parse 'HEAD^{commit}')\"", benchmark)
        self.assertIn("--main-ref \"$MAIN_SHA\"", benchmark)
        self.assertIn("git add data/history-ncg.jsonl docs/data/history-ncg.json", benchmark)
        self.assertIn("git add data/history.jsonl data/backfill-skipped.json docs/data/history.json", benchmark)
        self.assertIn("'docs/data/history-ncg.json'", pages)
        self.assertIn("'docs/data/history.json'", pages)


if __name__ == "__main__":
    unittest.main()
