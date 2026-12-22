"""Public template checks. Never read local notes or the user's actual Git index."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from setup_crew import ROLES, initialize
from skills.registry import load_registry


class TemplateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_repeat_preserves_state(self):
        self.assertGreater(initialize(self.root), 0)
        for name in ["NOW.md", "LOG.md", "TASKS.md", "avatars/cto/memory/MEMORY.md",
                     "avatars/qa/journal/TASKS.md"]:
            (self.root / name).write_text("sentinel", encoding="utf-8")
            self.assertEqual(initialize(self.root), 0)
            self.assertEqual((self.root / name).read_text(), "sentinel")
        for role in ROLES:
            self.assertTrue((self.root / "avatars" / role / "memory/MEMORY.md").is_file())

    def test_link_rejected_before_write(self):
        target = self.root / "target"
        target.mkdir()
        (self.root / "avatars").mkdir()
        (self.root / "avatars" / ROLES[-1]).symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            initialize(self.root)
        self.assertFalse(any(target.iterdir()))
        self.assertFalse((self.root / "LOG.md").exists())

    def test_entry_points(self):
        for folder in [ROOT, *(ROOT / "avatars" / name for name in ROLES)]:
            alias = folder / "CLAUDE.md"
            self.assertTrue(alias.is_symlink())
            self.assertEqual(alias.resolve(strict=True), folder / "AGENTS.md")

    @unittest.skipUnless(shutil.which("git"), "Git not available")
    def test_git_excludes_private_state(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True)
        git("init", "-q")
        shutil.copyfile(ROOT / ".gitignore", self.root / ".gitignore")
        initialize(self.root)
        for name in ["tasks/demo/plan.yaml", "projects/demo/notes.md", "avatars/analyst/memory/new.md",
                     ".local/avatars.json",
                     ".local/usage/month.jsonl", ".env", "backup.zip", "other.txt"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.root / "README.md").touch()
        files = git("ls-files", "--others", "--exclude-standard").splitlines()
        self.assertCountEqual(files, [".gitignore", "README.md"])

    def prepare_setup(self):
        shutil.copyfile(ROOT / "setup_crew.py", self.root / "setup_crew.py")
        for role in ROLES:
            path = Path("avatars", role, "IDENTITY.md")
            (self.root / path).parent.mkdir(parents=True)
            shutil.copyfile(ROOT / path, self.root / path)
        return self.root / ".local/avatars.json"

    def run_setup(self, *args, answers="", ok=True):
        result = subprocess.run([sys.executable, "setup_crew.py", *args], cwd=self.root,
                                input=answers, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout

    def test_interview_requires_approval_and_preserves_choices(self):
        path = self.prepare_setup()
        keep = "\n" * (2 * len(ROLES))
        for answers in ("", "Тест\n", keep + "отложить\n", keep + "\n"):
            self.run_setup(answers=answers)
            self.assertFalse(path.exists())
        edited = "Тест\nОбъясняет шаги.\n" + keep[2:]
        output = self.run_setup(answers=keep + "изменить\n" + edited + "да\n")
        self.assertIn("Тест — Объясняет шаги.", output)
        saved = path.read_bytes()
        team = json.loads(saved)
        self.assertEqual(team["cto"], {"name": "Тест", "description": "Объясняет шаги."})
        self.assertEqual(team["qa"]["name"], "QA")
        self.assertNotIn("Придумай", self.run_setup())
        self.assertEqual(json.loads(self.run_setup("--preview")), team)
        self.run_setup("--approve", answers="{}", ok=False)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual((self.root / "avatars/cto/IDENTITY.md").read_bytes(),
                         (ROOT / "avatars/cto/IDENTITY.md").read_bytes())

    def test_chat_preview_and_approval(self):
        path = self.prepare_setup()
        team = json.loads(self.run_setup("--preview"))
        self.assertEqual(list(team), ROLES)
        for role, profile in team.items():
            text = (self.root / "avatars" / role / "IDENTITY.md").read_text()
            self.assertTrue(text.startswith("# " + profile["name"] + "\n"))
            self.assertIn(profile["description"], text)
        self.assertFalse(path.exists())
        team["analyst"] = {"name": "Тест", "description": "Показывает пример."}
        self.run_setup("--approve", answers=json.dumps(team))
        self.assertEqual(json.loads(path.read_text()), team)

    def test_incomplete_and_ambiguous_profiles_are_rejected(self):
        path = self.prepare_setup()
        team = json.loads(self.run_setup("--preview"))
        team["qa"]["name"] = "Тест"
        for bad in ({}, {"name": " тест ", "description": "Описание"},
                    {"name": "qa", "description": "Описание"},
                    {"name": "Тест 2", "description": " "}):
            team["cto"] = bad
            self.run_setup("--approve", answers=json.dumps(team), ok=False)
            self.assertFalse(path.exists())
        del team["cto"]
        self.run_setup("--approve", answers=json.dumps(team), ok=False)
        self.assertFalse(path.exists())

    def test_profile_link_rejected_before_setup(self):
        path = self.prepare_setup()
        path.parent.mkdir()
        path.symlink_to(self.root / "target")
        self.run_setup("--preview", ok=False)
        self.assertFalse((self.root / "target").exists())
        self.assertFalse((self.root / "LOG.md").exists())

    def test_catalog(self):
        cards = load_registry()
        self.assertEqual(len(cards), 28)
        for card in cards:
            self.assertIn(card["curator"], ROLES)
            self.assertTrue(set(card["roles"]) <= set(ROLES))

    def test_changed_method_fails(self):
        path = self.root / "group/demo/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("original")
        entry = dict(name="demo", id="demo-id", mode="read_only", status="pending_review",
                     path="group/demo/SKILL.md", sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        (self.root / "registry.json").write_text(json.dumps([entry]))
        self.assertEqual(load_registry(self.root), [entry])
        path.write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            load_registry(self.root)


if __name__ == "__main__":
    unittest.main()
