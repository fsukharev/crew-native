"""Run both CLI tools against synthetic ledgers in disposable directories."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
RUN = {"harness": "Codex", "run_id": "one"}
SLOT = {"reservation_id": "s1"}
ROW = {
    "project_id": "Demo",
    "task_id": "T1",
    "avatar": "qa",
    "activity": "consultation",
    "budget_source": "consult",
    **RUN,
    "started_at": "2026-12-31T23:58:00Z",
    "finished_at": "2027-01-01T04:00:00+04:00",
    "result_status": "finished",
    "measurement": "exact",
    "total_tokens": 120,
}
UNKNOWN = {"measurement": "unavailable", "total_tokens": None}


class Reports(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "logs"
        self.root.mkdir()
        self.plan = None

    def write(self, uid, **fields):
        row = {**ROW, "usage_id": uid, **fields}
        path = self.root / row["avatar"] / "2026-12.jsonl"
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            print(json.dumps(row), file=stream)
        return path

    def expect(self, *refs, **fields):
        self.plan = self.base / "plan.json"
        plan = {"project_id": "Demo", "task_id": "T1", "runs": refs, **fields}
        self.plan.write_text(json.dumps(plan))

    def invoke(self, error=False, old=False, task="T1"):
        args = [
            sys.executable,
            "-B",
            str(HERE / ("usage.py" if old else "report.py")),
            "--root",
            str(self.root),
        ]
        if old:
            args.append("summary")
        if self.plan:
            args += ["--plan", str(self.plan)]
        args += ["--project", "Demo"]
        if task:
            args += ["--task", task]
        proc = subprocess.run(
            args, text=True, capture_output=True, timeout=10, check=False
        )
        if error:
            self.assertEqual(proc.returncode, 2, proc)
            self.assertEqual(proc.stdout, "")
            self.assertTrue(json.loads(proc.stderr)["error"])
            return proc.stderr
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

    def test_invalid_time_outside_filter_is_private(self):
        self.write("bad-time", project_id="Other", started_at="TEST_MARKER")
        self.assertNotIn("TEST_MARKER", self.invoke(error=True))

    def test_legacy_and_replay(self):
        path = self.write("a", avatar="analyst")
        self.write(
            "b",
            avatar="analyst",
            run_id="two",
            measurement="estimated",
            total_tokens=30,
            task_id="child",
            parent_task_id="T1",
        )
        self.write("c", avatar="analyst", run_id="three", **UNKNOWN)
        old = self.invoke(old=True)
        self.write("a", avatar="analyst", skills=[])
        before = path.read_bytes()
        result = self.invoke()
        self.assertEqual(result["avatars"], old["avatars"])
        self.assertEqual(result["tasks"], old["tasks"])
        self.assertEqual(result["activities"], old["activities"])
        self.assertEqual(
            [
                result[k]
                for k in (
                    "records",
                    "charged_runs",
                    "exact_tokens",
                    "estimated_tokens",
                    "rows_without_total",
                )
            ],
            [3, 3, 120, 30, 1],
        )
        self.assertEqual(result["time"]["intervals"], 3)
        self.assertIsNone(result["reconciliation"])
        self.assertEqual(result, self.invoke())
        self.assertEqual(old, self.invoke(old=True))
        self.assertEqual(before, path.read_bytes())

    def test_parallel_work_and_unused_reserve(self):
        # Matching display names cannot collapse two different role codes.
        self.expect(
            {**RUN, "avatar": "qa", "name": "Sam"},
            {**SLOT, "avatar": "developer", "name": "Sam"},
            budget={"planned": [], "reserves": [{"id": "unused", "count": 1}]},
        )
        self.write("review", finished_at="2026-12-31T23:59:00Z")
        self.write(
            "work", avatar="developer", run_id="two", total_tokens=30,
            measurement="estimated", started_at="2026-12-31T23:58:40Z",
            finished_at="2026-12-31T23:59:40Z",
        )
        report = self.invoke()
        self.assertEqual(report["time"]["active_seconds"], 100)
        self.assertEqual(report["time"]["interval_seconds"], 120)
        self.assertEqual(report["avatars"]["qa"]["exact_tokens"], 120)
        self.assertEqual(report["avatars"]["developer"]["estimated_tokens"], 30)
        self.assertEqual(report["reconciliation"], {
            "expected": 2, "matched": 1, "missing": [SLOT],
            "unexpected": [{"harness": "Codex", "run_id": "two"}],
        })

    def test_project_and_task_filters(self):
        self.write("top")
        self.write("other", project_id="Other")
        self.write("second", task_id="T2", run_id="two")
        self.write("child", task_id="T3", parent_task_id="T1", run_id="three")
        for task, count in ((None, 3), ("T1", 2), ("T3", 1)):
            with self.subTest(task=task):
                result = self.invoke(task=task)
                self.assertEqual(result["records"], count)
                old = self.invoke(old=True, task=task)
                self.assertEqual({k: result[k] for k in old}, old)

    def test_union_overlap_nesting_gaps_timezones(self):
        self.write("a")
        self.write(
            "b",
            started_at="2026-12-31T23:59:00Z",
            finished_at="2027-01-01T00:01:00Z",
            activity="self_check",
        )
        self.write(
            "c",
            run_id="two",
            started_at="2026-12-31T23:59:00Z",
            finished_at="2026-12-31T23:59:30Z",
            **UNKNOWN,
        )
        self.write(
            "d",
            run_id="two",
            started_at="2026-12-31T23:55:00Z",
            finished_at="2026-12-31T23:56:00Z",
        )
        self.write("e", run_id="three", finished_at=None)
        report = self.invoke()
        self.assertEqual(
            report["time"],
            {
                "active_seconds": 240,
                "elapsed_seconds": 360,
                "interval_seconds": 330,
                "rows_without_finish": 1,
                "intervals": 4,
            },
        )
        self.assertEqual(report["runs"][0]["time"]["active_seconds"], 180)
        self.assertEqual(report["runs"][0]["usage_ids"], ["a", "b"])
        self.assertEqual(report["charged_runs"], 3)

    def test_zero_missing_and_component_counts(self):
        self.expect(RUN)
        empty = self.invoke()
        self.assertEqual(empty["reconciliation"]["missing"], [RUN])
        self.assertIsNone(empty["time"]["active_seconds"])
        self.write(
            "a", finished_at=None, total_tokens=None, input_tokens=5, cached_tokens=3
        )
        report = self.invoke()
        self.assertIsNone(report["exact_tokens"])
        self.assertEqual(report["rows_without_total"], 1)
        self.assertIsNone(report["time"]["elapsed_seconds"])
        self.write("b", total_tokens=0, finished_at=ROW["started_at"])
        report = self.invoke()
        self.assertEqual(report["exact_tokens"], 0)
        self.assertEqual(report["time"]["active_seconds"], 0)

    def test_late_link_and_retry(self):
        self.expect(SLOT)
        self.write(
            "pending", result_status="closed_unknown", run_id=None, **SLOT, **UNKNOWN
        )
        first = self.invoke()
        self.assertEqual(first["charged_runs"], 1)
        self.assertEqual(first["charged_without_total"], 1)
        self.assertEqual(first["reconciliation"]["matched"], 1)
        self.write("late", **SLOT)
        self.write(
            "retry",
            run_id="two",
            reservation_id="s2",
            attempt=2,
            measurement="estimated",
            total_tokens=5,
        )
        self.expect(SLOT, RUN, {**SLOT, **RUN}, {"reservation_id": "s2"})
        report = self.invoke()
        self.assertEqual(report["charged_runs"], 2)
        self.assertEqual(report["runs"][0]["usage_ids"], ["late", "pending"])
        self.assertEqual(report["runs"][1]["estimated_tokens"], 5)
        self.assertEqual(report["charged_without_total"], 0)
        self.assertEqual(
            report["reconciliation"],
            {"expected": 2, "matched": 2, "missing": [], "unexpected": []},
        )

    def test_released_unlinked_main_and_other_harness(self):
        self.write("a")
        self.write("b", harness="Other")
        self.write(
            "released",
            run_id=None,
            reservation_id="free",
            result_status="released",
            started_at="2026-12-01T12:00Z",
            **UNKNOWN,
        )
        self.write(
            "main", run_id="main", budget_source=None, total_tokens=10, avatar="cto"
        )
        self.write("no-id", run_id=None, budget_source=None, total_tokens=0)
        self.expect(RUN, SLOT, {"reservation_id": "free", "state": "released"})
        report = self.invoke()
        self.assertEqual(report["charged_runs"], 2)
        self.assertEqual(report["exact_tokens"], 250)
        self.assertEqual(report["unlinked_usage_ids"], ["no-id"])
        self.assertEqual(report["time"]["active_seconds"], 120)
        self.assertEqual(
            report["reconciliation"],
            {
                "expected": 2,
                "matched": 1,
                "missing": [SLOT],
                "unexpected": [{"harness": "Other", "run_id": "one"}],
            },
        )

    def test_bad_plan_does_not_fall_back(self):
        for ref in ({}, "only-id", {"run_id": "one"}, {"reservation_id": 2}):
            self.expect(ref)
            self.invoke(error=True)
        self.expect(RUN, project_id="Another")
        self.invoke(error=True)
        self.expect(RUN, task_id="Another")
        self.invoke(error=True)
        self.expect(runs="RUNS.tsv")
        self.invoke(error=True)
        self.plan.write_text('{"project_id":"Demo","task_id":"T1","runs":[],"runs":[]}')
        self.invoke(error=True)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "YAML requires PyYAML")
    def test_yaml_plan(self):
        self.write("a", **SLOT)
        self.plan = self.base / "plan.yaml"
        self.plan.write_text(
            "project_id: Demo\ntask_id: T1\nruns:\n  - reservation_id: s1\n"
        )
        self.assertEqual(self.invoke()["reconciliation"]["matched"], 1)
        with self.plan.open("a") as stream:
            print("    reservation_id: s2", file=stream)
        self.invoke(error=True)
        self.plan.write_text("!!python/name:sys.version")
        self.invoke(error=True)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "YAML requires PyYAML")
    def test_yaml_conversion_errors_keep_field_values_private(self):
        self.plan = self.base / "plan.yaml"
        for tag in ("int", "bool", "timestamp", "float"):
            with self.subTest(tag=tag):
                self.plan.write_text(f"goal: !!{tag} EXAMPLE_FIELD\n")
                error = self.invoke(error=True)
                self.assertEqual(json.loads(error), {"error": "Invalid YAML plan"})

    def test_plan_never_creates_a_run_in_actuals(self):
        self.write(
            "pending", run_id=None, result_status="closed_unknown", **SLOT, **UNKNOWN
        )
        baseline = self.invoke()
        self.expect({**RUN, **SLOT})
        result = self.invoke()
        self.assertEqual(result["runs"], baseline["runs"])
        self.assertEqual(result["reconciliation"]["matched"], 1)
        self.write("late", run_id="different", **SLOT)
        self.invoke(error=True)

    def test_global_reservation_conflict(self):
        self.write("a", project_id="Other", **SLOT)
        self.write("b", project_id="Other", run_id="two", **SLOT)
        self.invoke(error=True)

    def test_conflicting_repeat_reports_source_and_keeps_log(self):
        path = self.write("same")
        self.write("same", total_tokens=999)
        previous = path.read_bytes()
        error = self.invoke(error=True)
        self.assertIn("usage_id", error)
        self.assertIn("line 2", error)
        self.assertEqual(path.read_bytes(), previous)

    def test_conflict_different_participant_outside_filter(self):
        self.write("a", project_id="Other")
        self.write("a", project_id="Other", avatar="analyst")
        self.invoke(error=True)

    def test_unknown_role(self):
        self.write("a", avatar="other", project_id="Other")
        self.invoke(error=True)

    def test_parent_symlink_for_all_inputs(self):
        self.write("a")
        self.expect(RUN)
        link = self.base / "alias"
        link.symlink_to(self.base, target_is_directory=True)
        for field in ("root", "plan"):
            original = getattr(self, field)
            with self.subTest(field=field):
                setattr(self, field, link / original.name)
                self.invoke(error=True)
                setattr(self, field, original)
        self.invoke()

    def test_symlink_at_each_level(self):
        path = self.write("a")
        self.expect(RUN)
        for item in (path, path.parent, self.root, self.plan):
            with self.subTest(item=item):
                alternate = item.with_name("target")
                item.rename(alternate)
                item.symlink_to(alternate, target_is_directory=alternate.is_dir())
                self.invoke(error=True)
                item.unlink()
                alternate.rename(item)
        self.invoke()

    def test_hard_link_fifo_and_parent_traversal(self):
        path = self.write("a")
        duplicate = self.base / "duplicate"
        os.link(path, duplicate)
        self.invoke(error=True)
        duplicate.unlink()
        self.root = self.root / ".." / "logs"
        self.invoke(error=True)
        self.root = self.base / "logs"
        path.unlink()
        os.mkfifo(path)
        self.invoke(error=True)


if __name__ == "__main__":
    unittest.main()
