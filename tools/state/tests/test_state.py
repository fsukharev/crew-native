"""Use only synthetic task state in temporary installations."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/state"))
sys.path.insert(0, str(ROOT))
import check
import setup_crew


class StateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "installation"
        self.root.mkdir()
        setup_crew.initialize(self.root)

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def append(self, path, text):
        with (self.root / path).open("a", encoding="utf-8") as out:
            out.write(text)

    def errors(self):
        return "\n".join(check.inspect(self.root).errors)

    def example(self, status="IN_PROGRESS"):
        self.append("TASKS.md", "| ORD-1 | Orders | Export | [start](LOG.md#ord-1-start) |\n")
        self.append("LOG.md", f"\n## ORD-1-start\n\n2026-01-01 · ORD-1 · cto · {status}.\n")
        self.write("NOW.md", "# Current state\nLatest [entry](LOG.md#ord-1-start)\n"
                   "## In progress\n- **ORD-1** · developer · export\n")

    def test_empty_installation(self):
        self.assertEqual(self.errors(), "")
        for section in ("In progress", "В работе"):
            with self.subTest(section=section):
                self.write("NOW.md", f"# Crew\n\n## {section}\n")
                self.assertEqual(self.errors(), "")

    def test_invalid_typed_values_do_not_expose_plan_data(self):
        self.example()
        for tag in ("int", "float", "bool", "timestamp"):
            with self.subTest(tag=tag):
                self.write("tasks/ORD-1/plan.yaml",
                           f"task_id: ORD-1\nproject_id: !!{tag} EXAMPLE_FIELD\n")
                self.assertEqual(self.errors(), "invalid-yaml tasks/ORD-1/plan.yaml")

    def test_utf8_byte_limit(self):
        text = "# Crew\n## In progress\né"
        self.write("NOW.md", text + " " * (2000 - len(text.encode("utf-8"))))
        self.assertEqual(self.errors(), "")
        self.append("NOW.md", " ")
        self.assertIn("oversize NOW.md", self.errors())

    def test_closure_and_reopening_in_append_order(self):
        self.example("DONE")
        self.assertIn("closed-active ORD-1", self.errors())
        self.append("LOG.md", "## ORD-1-again\n2026-01-02 · ORD-1 · cto · DONE → IN_PROGRESS.\n")
        self.assertIn("stale-pointer", self.errors())
        self.write("NOW.md", "# Crew\n[latest](./LOG.md#ORD-1-again)\n## In progress\nORD-1\n")
        self.assertEqual(self.errors(), "")

    def test_parallel_work_and_legacy_heading(self):
        self.example("Выполнено")
        self.append("TASKS.md", "| ORD-10 | Orders | Search | [log](LOG.md#ord-10-open) |\n")
        self.append("LOG.md", "## ORD-10-open\nIN_REVIEW\n")
        self.write("NOW.md", "# Текущее состояние\n[Запись](LOG.md#ord-10-open)\n"
                   "## В работе\nORD-10 · qa. ORD-1 is complete.\n## History\nORD-1\n")
        self.assertEqual(self.errors(), "")
        self.write("NOW.md", "[latest](LOG.md#ord-10-open)\n## В работе\nORD-10, ORD-1\n")
        self.assertIn("closed-active ORD-1 ", self.errors())

    def test_duplicates(self):
        self.example()
        self.append("TASKS.md", "| ORD-1 | Another | Duplicate | - |\n")
        self.append("LOG.md", "## ord-1-START\n")
        errors = self.errors()
        self.assertIn("duplicate-id ORD-1", errors)
        self.assertIn("duplicate-log LOG.md", errors)

    def test_misdirected_log_and_plan_links(self):
        self.example()
        self.append("TASKS.md", "| ORD-2 | Orders | Other | [Plan](tasks/ORD-1/plan.yaml) |\n")
        self.append("NOW.md", "[ORD-2](LOG.md#ord-1-start)\n")
        self.write("tasks/ORD-1/plan.yaml", "task_id: ORD-1\n")
        errors = self.errors()
        self.assertIn("wrong-target ORD-2", errors)
        self.assertIn("wrong-plan ORD-2", errors)

    def test_unknown_references(self):
        self.example()
        self.append("NOW.md", "- ORD-9\n[ORD-7](LOG.md#ord-1-start)\n")
        self.append("LOG.md", "## ORD-1-extra\n2026-01-02 · ORD-8 · qa · DONE.\n")
        self.write("tasks/ORD-6/result.md", "")
        self.append("TASKS.md", "[report](tasks/ORD-6/result.md)\n")
        errors = self.errors()
        for expected in ("unregistered-active ORD-9", "unregistered-log ORD-8",
                         "unregistered-link ORD-7", "unregistered-link ORD-6"):
            self.assertIn(expected, errors)

    def test_missing_files_plans_and_log_entries(self):
        self.example()
        for file in ("NOW.md", "TASKS.md"):
            self.append(file, "[log](LOG.md#gone) [plan](tasks/ORD-1/plan.yaml) "
                        "[proof](tasks/ORD-1/final%20result.txt#total)\n")
        errors = self.errors()
        for file in ("NOW.md", "TASKS.md"):
            for code in ("broken-anchor", "missing-plan", "missing-file"):
                self.assertIn(f"{code} {file}:", errors)
        self.write("tasks/ORD-1/final result.txt", "ok")
        self.assertNotIn("missing-file", self.errors())

    def test_links_outside_installation_never_opened(self):
        other = self.root.parent / "other"
        other.mkdir()
        (other / "plan.yaml").write_text("unreadable: [", encoding="utf-8")
        (self.root / "tasks").symlink_to(other, target_is_directory=True)
        self.append("TASKS.md", f"[external]({other}/plan.yaml) [relative](%2E%2E/other/plan.yaml)\n")
        self.append("NOW.md", "[remote](https://example.org/project) [via symlink](tasks/plan.yaml)\n")
        original = Path.stat

        def guard(path, *args, **kwargs):
            self.assertFalse(path.is_relative_to(other))
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", guard):
            report = check.inspect(self.root)
        self.assertFalse(report.errors)
        self.assertEqual(sum("unchecked-link" in note for note in report.notes), 5)

    def test_public_template_ignores_individual_work_status(self):
        self.example()
        template = (ROOT / "templates/plan.yaml").read_text(encoding="utf-8")
        plan = template.replace("task_id: null", "task_id: ORD-1").replace("status: PLANNED", "status: DONE")
        self.write("tasks/ORD-1/plan.yaml", plan)
        report = check.inspect(self.root)
        self.assertFalse(report.errors)
        self.assertIn("no-global-stage ORD-1", "\n".join(report.notes))
        self.append("tasks/ORD-1/plan.yaml", "\nstatus: IN_PROGRESS\n")
        self.assertEqual(self.errors(), "")

    def test_global_status_conflict(self):
        self.example("DONE")
        self.write("tasks/ORD-1/plan.yaml", "task_id: ORD-1\nstatus: IN_REVIEW\nwork: [{status: DONE}]\n")
        self.assertIn("plan-log ORD-1 tasks/ORD-1/plan.yaml=IN_REVIEW LOG.md#ord-1-start=DONE", self.errors())

    def test_plan_only_closure(self):
        self.example("")
        for stage in ("DONE", "CANCELLED", "FAILED"):
            self.write("tasks/ORD-1/plan.yaml", f"task_id: ORD-1\nstatus: {stage}\n")
            self.assertIn("closed-active ORD-1", self.errors())

    def test_invalid_plan_data(self):
        self.example()
        for extra, code in [
            ("status: [", "invalid-yaml"), ("status: DONE\nstatus: READY", "invalid-yaml"),
            ("status: [DONE]", "invalid-status"), ("status: WRONG", "invalid-status"),
            ("status: !!python/name:os.getcwd", "invalid-yaml"),
        ]:
            with self.subTest(extra=extra):
                self.write("tasks/ORD-1/plan.yaml", "task_id: ORD-1\n" + extra)
                self.assertIn(code, self.errors())
        self.write("tasks/ORD-1/plan.yaml", "task_id: ORD-7\n")
        self.assertIn("unregistered-plan", self.errors())

    def test_cli_exit_codes_and_read_only(self):
        path = self.root / "tools/state/check.py"
        path.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "tools/state/check.py", path)
        self.example()
        for expected in (0, 1, 2):
            before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
            result = subprocess.run([sys.executable, "-B", str(path)], capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, expected, result)
            self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
            if expected == 0:
                self.append("NOW.md", "[missing](missing.txt)\n")
            elif expected == 1:
                (self.root / "LOG.md").unlink()


if __name__ == "__main__":
    unittest.main()
