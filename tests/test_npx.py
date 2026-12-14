"""Exercise the actual package offline, outside the checkout and the user's home."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = "system-design-from-code"


@unittest.skipUnless(all(shutil.which(tool) for tool in ("node", "npm", "npx")), "needs Node and npm")
class NpxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        cls.env = {**os.environ, "HOME": tmp.name, "npm_config_cache": str(cls.base / "cache"),
                   "npm_config_offline": "true", "npm_config_audit": "false"}
        pack = subprocess.run(["npm", "pack", "--ignore-scripts", "--json", "--pack-destination", tmp.name],
                              cwd=ROOT, env=cls.env, text=True, stdout=subprocess.PIPE, check=True)
        cls.package, = json.loads(pack.stdout)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.base))
        self.project = self.home / "my project"
        self.project.mkdir()

    def npx(self, *args, expected=0):
        spec = "file:" + str(self.base / self.package["filename"])
        result = subprocess.run(["npx", "--yes", "--offline", spec, *args], cwd=self.project,
                                env={**self.env, "HOME": str(self.home)}, stdin=subprocess.DEVNULL,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_package_contains_only_the_installer_skill_and_demo(self):
        files = {item["path"] for item in self.package["files"]}
        expected = {"README.md", "LICENSE", "package.json", "bin/cli.cjs", "install.sh"}
        for fixture in ("docker_postgres", "threaded_postgres"):
            directory = f"tests/fixtures/{fixture}"
            expected.add(f"{directory}/card-model.json")
            expected.update(f"{directory}/repo/{name}" for name in ("Dockerfile", "docker-compose.yml"))
        expected.add("tests/fixtures/threaded_postgres/repo/checkout-sample.json")
        expected.add("tests/fixtures/docker_postgres/repo/requirements.txt")
        expected.update(p.relative_to(ROOT).as_posix() for p in (ROOT / "tests/fixtures/docker_postgres/repo/app").glob("*.py"))
        expected.update(p.relative_to(ROOT).as_posix() for p in (ROOT / SKILL).rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store")
        self.assertEqual(files, expected)

    def test_each_assistant_from_an_empty_project(self):
        for flag, folder in (("--claude", ".claude/skills"), ("--codex", ".agents/skills"),
                             ("--antigravity", ".gemini/config/skills"), ("--opencode", "my project/.opencode/skills")):
            with self.subTest(flag=flag):
                self.npx(flag)
                installed = self.home / folder / SKILL
                self.assertEqual((installed / "SKILL.md").read_bytes(), (ROOT / SKILL / "SKILL.md").read_bytes())
                self.assertTrue((installed / "scripts/card_run.py").is_file())

    def test_preserves_edits_and_handles_paths_with_spaces(self):
        other = self.home / "second project"
        other.mkdir()
        self.npx("--opencode", str(other))
        skill = other / ".opencode/skills" / SKILL / "SKILL.md"
        skill.write_text("my edits")
        result = self.npx("--opencode", str(other), expected=1)
        self.assertIn("refusing to overwrite", result.stderr)
        self.assertEqual(skill.read_text(), "my edits")

    def test_help_invalid_options_and_demo_do_not_install(self):
        self.assertIn("--codex", self.npx("--help").stdout)
        self.npx("--claude", "--codex", expected=2)
        self.npx(expected=2)
        self.assertEqual(self.npx("--demo").stdout.count("checks: pass (0 failures)"), 2)
        self.assertEqual(list(self.home.iterdir()), [self.project])
        self.assertFalse(list(self.project.iterdir()))
