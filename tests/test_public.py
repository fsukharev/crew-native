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
                     ".local/avatars.json", ".local/settings.json",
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
        self.run_setup(answers="русский\n\n\n")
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

    def test_english_setup_and_explicit_approval(self):
        path = self.prepare_setup()
        first = self.run_setup()
        self.assertEqual(first.count("?"), 1)
        self.assertTrue(first.startswith("Which language should we use to communicate with you?"))
        self.assertFalse((self.root / ".local").exists())
        keep = "\n" * (2 * len(ROLES))
        later = self.run_setup(answers="\n\n\n" + keep + "later\n")
        self.assertIn("Communication — en · Memory — en · Journals — en", later)
        self.assertIn("yes / edit / later", later)
        self.assertFalse(path.exists())
        edited = "Taylor\nExplains each step.\n" + keep[2:]
        approved = self.run_setup(answers=keep + "edit\n" + edited + "yes\n")
        self.assertNotIn("Which language", approved)
        self.assertEqual(json.loads(path.read_text())["cto"]["name"], "Taylor")
        self.assertEqual(json.loads(self.run_setup("--languages")), {
            "languages": {"communication": "en", "memory": "en", "journals": "en"}})
        self.assertEqual(self.run_setup(), "")

    def test_russian_followup_keeps_independent_defaults(self):
        self.prepare_setup()
        output = self.run_setup(answers="ru\n\n\n")
        memory = output.index("На каком языке аватарам вести личную память? [английский, en]")
        journals = output.index("На каком языке вести журналы? [английский, en]")
        summary = output.index("Общение — ru · Память — en · Журналы — en")
        self.assertLess(output.index("Which language"), memory)
        self.assertLess(memory, journals)
        self.assertLess(journals, summary)
        self.assertLess(summary, output.index("Придумай имена"))

    def test_language_change_keeps_other_choices_and_history(self):
        self.prepare_setup()
        self.assertEqual(json.loads(self.run_setup("--languages")), {"languages": {}})
        self.assertFalse((self.root / ".local").exists())
        self.run_setup("--languages", "--memory", "de")
        output = self.run_setup(answers="ru\nfr\n")
        self.assertNotIn("личную память", output)
        self.assertIn("Общение — ru · Память — de · Журналы — fr", output)
        history = {}
        for name in ("LOG.md", "NOW.md", "TASKS.md", "avatars/qa/journal/TASKS.md",
                     "avatars/qa/memory/MEMORY.md"):
            path = self.root / name
            with path.open("a", encoding="utf-8") as target:
                target.write("Note de test\n")
            history[path] = path.read_bytes()
        settings = self.root / ".local/settings.json"
        data = json.loads(settings.read_text())
        data["other"] = {"example": 1}
        settings.write_text(json.dumps(data))
        updated = self.run_setup("--languages", "--journals", "en")
        expected = {"communication": "ru", "memory": "de", "journals": "en"}
        self.assertEqual(json.loads(updated), {"languages": expected})
        self.assertEqual(json.loads(settings.read_text()), dict(data, languages=expected))
        from_qa = subprocess.check_output(
            [sys.executable, "../../setup_crew.py", "--languages"], text=True,
            cwd=self.root / "avatars/qa", timeout=10)
        self.assertEqual(json.loads(from_qa), {"languages": expected})
        for path, before in history.items():
            self.assertEqual(path.read_bytes(), before)

    def test_upgrade_keeps_approved_profiles(self):
        path = self.prepare_setup()
        profiles = json.loads(self.run_setup("--preview"))
        profiles["analyst"] = {"name": "Аналитик", "description": "Уточняет требования."}
        self.run_setup("--approve", answers=json.dumps(profiles))
        before = path.read_bytes()
        self.assertFalse((self.root / ".local/settings.json").exists())
        answers = self.run_setup(answers="en\nde\nfr\n")
        self.assertIn("Communication — en · Memory — de · Journals — fr", answers)
        self.assertNotIn("Name the avatars", answers)
        self.assertEqual(self.run_setup(), "")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(json.loads(self.run_setup("--preview")), profiles)

    def test_translated_titles_only_restrict_new_approvals(self):
        path = self.prepare_setup()
        profiles = json.loads(self.run_setup("--preview"))
        profiles["developer"]["name"] = profiles["security"]["name"]
        profiles["security"]["name"] = "Robin"
        self.run_setup("--approve", answers=json.dumps(profiles), ok=False)
        self.assertFalse(path.exists())

        # A previous release could approve this name before the role title changed.
        path.write_text(json.dumps(profiles))
        before = path.read_bytes()
        self.assertEqual(json.loads(self.run_setup("--preview")), profiles)
        self.run_setup(answers="en\nde\nfr\n")
        self.assertEqual(path.read_bytes(), before)

        for invalid in ("robin", "qa", ""):
            with self.subTest(name=invalid):
                profiles["developer"]["name"] = invalid
                path.write_text(json.dumps(profiles))
                self.run_setup("--preview", ok=False)

    def test_duplicate_settings_keys_block_reads_and_updates(self):
        self.prepare_setup()
        settings = self.root / ".local/settings.json"
        settings.parent.mkdir()
        for raw in ('{"languages":{}, "languages":{}}',
                    '{"languages":{"memory":"ru","memory":"fr"}}',
                    '{"other":[{"key":1,"key":2}]}'):
            with self.subTest(settings=raw):
                settings.write_text(raw)
                self.run_setup("--languages", ok=False)
                self.run_setup("--languages", "--journals", "en", ok=False)
                self.assertEqual(settings.read_text(), raw)

    def test_settings_fail_closed(self):
        self.prepare_setup()
        settings = self.root / ".local/settings.json"
        self.run_setup("--languages", "--communication", "ru", "--memory", "../bad", ok=False)
        self.assertFalse(settings.exists())
        settings.parent.mkdir()
        target = self.root / "other.json"
        target.write_text("{}")
        settings.symlink_to(target)
        self.run_setup("--languages", "--memory", "en", ok=False)
        self.assertTrue(settings.is_symlink())
        self.assertEqual(target.read_text(), "{}")
        settings.unlink()
        for bad in ('[', '[]', '{"languages":null}', '{"languages":{"memory":"two words"}}'):
            settings.write_text(bad)
            self.run_setup("--languages", "--journals", "en", ok=False)
            self.assertEqual(settings.read_text(), bad)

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
