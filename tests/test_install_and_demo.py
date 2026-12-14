"""install.sh copies the skill into one agent's folder and never overwrites a changed copy; card_run.py --demo
runs the docker_postgres test project end to end without an agent."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support

ROOT = support.TESTS.parent
INSTALL = ROOT / "install.sh"


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def install(self, *args):
        return subprocess.run(["sh", str(INSTALL), *args], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home)})

    def test_installs_for_each_agent_and_updates_an_unchanged_copy(self):
        (self.home / "project").mkdir()
        for args, folder in ((["--claude"], ".claude/skills"), (["--codex"], ".agents/skills"),
                             (["--antigravity"], ".gemini/config/skills"),
                             (["--opencode", str(self.home / "project")], "project/.opencode/skills")):
            with self.subTest(agent=args[0]):
                skill = self.home / folder / "system-design-from-code"
                for _ in range(2):  # the second run replaces the copy the first one made
                    done = self.install(*args)
                    self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual((skill / "SKILL.md").read_bytes(), (ROOT / "system-design-from-code/SKILL.md").read_bytes())
                self.assertTrue((skill / "scripts/card_run.py").is_file())
                self.assertFalse(list(skill.rglob("__pycache__")))

    def test_codex_updates_existing_install_without_creating_a_second_copy(self):
        self.assertEqual(self.install("--codex").returncode, 0)
        current = self.home / ".agents/skills/system-design-from-code"
        legacy = self.home / ".codex/skills/system-design-from-code"
        legacy.parent.mkdir(parents=True)
        current.rename(legacy)
        done = self.install("--codex")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(str(legacy), done.stdout)
        self.assertFalse(current.exists())

    def test_help_lists_agent_choices_without_installing(self):
        done = self.install("--help")
        self.assertEqual(done.returncode, 0)
        for flag in ("--claude", "--codex", "--antigravity", "--opencode"):
            self.assertIn(flag, done.stdout)
        self.assertFalse(list(self.home.iterdir()))

    def test_refuses_to_overwrite_a_changed_copy(self):
        self.assertEqual(self.install("--claude").returncode, 0)
        skill = self.home / ".claude/skills/system-design-from-code/SKILL.md"
        skill.write_text(skill.read_text() + "\nmy own rule\n")
        done = self.install("--claude")
        self.assertEqual(done.returncode, 1)
        self.assertIn("it changed since it was installed (SKILL.md)", done.stderr)
        self.assertTrue(skill.read_text().endswith("my own rule\n"))

    def test_refuses_a_copy_it_did_not_install_that_differs(self):
        foreign = self.home / ".codex/skills/system-design-from-code"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("an older skill\n")
        done = self.install("--codex")
        self.assertEqual(done.returncode, 1)
        self.assertIn("was not installed by install.sh and differs from this checkout", done.stderr)
        self.assertEqual((foreign / "SKILL.md").read_text(), "an older skill\n")

    def test_needs_exactly_one_agent(self):
        for args in ([], ["--claude", "--codex"], ["--antigravity", "--codex"],
                     ["--opencode"], ["--opencode", str(self.home / "missing")]):
            with self.subTest(args=args):
                self.assertEqual(self.install(*args).returncode, 2)


class DemoTests(unittest.TestCase):
    def test_demo_prints_the_checked_card(self):
        done = subprocess.run([sys.executable, "-B", str(support.SCRIPTS / "card_run.py"), "--demo"],
                              capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sync, threaded = done.stdout.split("## threaded_postgres")
        self.assertIn("## Decision: measure first", sync)
        self.assertIn("4 simultaneous across all workers", sync)
        self.assertNotIn("from `10` to `25`", sync)
        self.assertIn("## Decision: change a setting", threaded)
        self.assertIn("10 checked out, 40 waiting", threaded)
        self.assertIn("`pool_size` from `10` to `25`", threaded)
        readme = (ROOT / "README.md").read_text()
        for output in (sync, threaded):
            self.assertIn("checks: pass (0 failures)", output)
            self.assertIn(output[output.index("## Decision:"):output.index("stage durations:")].strip(), readme)


if __name__ == "__main__":
    unittest.main()
