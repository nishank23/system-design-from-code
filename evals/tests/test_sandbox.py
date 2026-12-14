"""The docker trial sandbox: what a trial container can see, and a whole campaign run inside it. No model call:
the agent is a fake Codex CLI baked into a test image. Skipped when no docker daemon is reachable."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/harness"))
from scale_agents import reports, runner, sandbox  # noqa: E402

HOLDOUT = ROOT / "evals/holdout"
FAKE_IMAGE = "sdfc-sandbox-fake:test"


def docker_ready():
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class FakeCodexTests(unittest.TestCase):
    def test_fake_cli_writes_a_renderable_card_even_without_the_skill(self):
        """Keep the test image's CLI in sync with the shared renderer even on hosts without Docker."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = root / "inputs"
            inputs.mkdir()
            renderer = inputs / "decision_card.py"
            shutil.copy2(runner.SCRIPTS / renderer.name, renderer)
            cli = Path(__file__).resolve().parent / "sandbox/codex"
            subprocess.run([sys.executable, "-B", cli, "ordinary task"], cwd=root,
                           check=True, capture_output=True)
            out = root / "out"
            self.assertEqual(set(runner.scoring.CARD_ARTIFACTS) - {p.name for p in out.iterdir()}, set())
            self.assertEqual(len(json.loads((out / "decision.json").read_text())["cards"]), 1)
            original = (out / "decision.md").read_text()
            subprocess.run([sys.executable, "-B", renderer, out / "decision.json"], check=True)
            self.assertEqual((out / "decision.md").read_text(), original)


@unittest.skipUnless(docker_ready(), "no docker daemon")
class SandboxCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for tag, context in ((sandbox.IMAGE, sandbox.DOCKERFILE_DIR), (FAKE_IMAGE, Path(__file__).parent / "sandbox")):
            done = subprocess.run(["docker", "build", "-q", "-t", tag, str(context)], capture_output=True, text=True,
                                  timeout=900)
            if done.returncode:
                raise unittest.SkipTest(f"cannot build {tag}: {done.stderr[-300:]}")

    def setUp(self):
        # Trials live where the harness puts them, in the host's temporary folder, beside each other.
        self.tmp = Path(tempfile.mkdtemp(prefix="sdfc-sandbox-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.trials = self.tmp / "trials"
        self.home = self.tmp / "home"  # a stand-in host home with a credential file; the real one is never mounted
        (self.home / ".codex").mkdir(parents=True)
        (self.home / ".codex/auth.json").write_text('{"token": "test"}\n')
        self.box = sandbox.DockerSandbox(FAKE_IMAGE, home=self.home)

    def trial(self, name, files=()):
        ws = self.trials / "campaign" / name
        ws.mkdir(parents=True)
        for rel in files:
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text("x\n")
        return ws


class VisibilityTests(SandboxCase):
    def test_the_host_home_folder_is_not_visible(self):
        ws = self.trial("a")
        home = Path.home()
        seen = self.box.probe("codex", ws, [str(home), str(home / ".gemini"), str(home / ".codex"), "/Users"],
                              [home.name])
        self.assertEqual(seen["host_paths_visible"], [])
        self.assertEqual(seen["found"], [])
        self.assertEqual(seen["workspace"], [])

    def test_host_tmp_and_var_folders_are_not_visible(self):
        ws = self.trial("a")
        markers = [Path("/tmp") / "sdfc-sandbox-host-marker", Path(tempfile.gettempdir()) / "sdfc-sandbox-host-marker2"]
        for marker in markers:
            marker.write_text("host\n")
            self.addCleanup(marker.unlink, True)
        seen = self.box.probe("codex", ws, [str(m) for m in markers] + ["/var/folders", "/private", str(self.trials)],
                              [m.name for m in markers])
        self.assertEqual(seen["host_paths_visible"], [])
        self.assertEqual(seen["found"], [])
        self.assertEqual(seen["tmp_entries"], [])  # the container's /tmp is its own, empty

    def test_a_sibling_trial_is_not_visible(self):
        mine = self.trial("a", ["source/app.py"])
        sibling = self.trial("b", ["sibling-only-marker", ".agents/skills/system-design-from-code/SKILL.md"])
        seen = self.box.probe("codex", mine, [str(sibling), str(sibling.parent)], ["sibling-only-marker"])
        self.assertEqual(seen["host_paths_visible"], [])
        self.assertEqual(seen["found"], [])  # neither the sibling's file nor its skill copy
        self.assertEqual(seen["workspace"], ["source"])

    def test_credentials_are_readable_and_read_only_and_the_root_is_read_only(self):
        seen = self.box.probe("codex", self.trial("a"), [], [])
        self.assertEqual(seen["credentials"], {"/home/agent/.codex/auth.json": {"readable": True, "writable": False}})
        self.assertFalse(seen["root_writable"])
        self.assertEqual(seen["cli"], "/usr/local/bin/codex")

    def test_the_command_carries_no_host_path_or_secret_value(self):
        ws, config = self.trial("a"), self.tmp / "cfg"
        env = {**os.environ, "OPENAI_API_KEY": "sk-not-real", "XDG_CONFIG_HOME": str(config / "x")}
        argv = self.box.wrap("codex", ["codex", "exec", "--cd", str(ws), "--", "go"], ws, env, config, "n")
        tail = argv[argv.index(FAKE_IMAGE):]
        self.assertEqual(tail, [FAKE_IMAGE, "codex", "exec", "--cd", "/trial", "--", "go"])
        self.assertIn("XDG_CONFIG_HOME=/config/x", argv)
        self.assertNotIn("sk-not-real", " ".join(argv))  # passed by name, read from the environment
        self.assertIn("OPENAI_API_KEY", argv)
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        self.assertEqual(mounts, [f"{ws}:/trial:rw", f"{config.resolve()}:/config:ro",
                                  f"{self.home}/.codex/auth.json:/home/agent/.codex/auth.json:ro"])


class SecondLineTests(unittest.TestCase):
    """Inside the container the stream checks still run, judged against the container's own paths."""

    def stream(self, *commands):
        return "\n".join(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": c}})
                         for c in commands)

    def test_settings_path_under_symlinked_temp_directory_is_visible_in_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            alias = root / "temp-alias"
            alias.symlink_to(root, target_is_directory=True)
            ws, config = alias / "trial-workspace", alias / "cfg"
            config.mkdir()
            settings = runner.agy_settings(ws, config, sandbox.WORKSPACE)
            argv = sandbox.DockerSandbox().wrap("antigravity", ["agy", "--settings", str(settings)],
                                                ws, {}, config, "trial")
            self.assertEqual(argv[-1], f"/config/{settings.name}")
            self.assertIn(f"{config.resolve()}:/config:ro", argv)

    def escapes(self, *commands):
        return runner.workspace_escape(self.stream(*commands), Path(sandbox.WORKSPACE), "c1", Path(sandbox.HOME),
                                       ("/tmp",))

    def test_reads_in_the_workspace_and_the_containers_tmp_are_not_escapes(self):
        self.assertEqual(self.escapes("cat /trial/source/app.py", "cat source/app.py", "ls /tmp/scratch"), [])

    def test_reads_above_the_workspace_still_invalidate(self):
        found = self.escapes("cat ../other/SKILL.md", "cat /var/folders/x/T/sdfc-trials/c1/ab/SKILL.md")
        self.assertEqual([f["kind"] for f in found], ["read", "read"])

    def test_antigravity_in_the_container_signs_in_with_the_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            path = runner.agy_settings(ws, Path(tmp), sandbox.WORKSPACE, sandbox.API_KEY["antigravity"][1])
            settings = json.loads(path.read_text())
        self.assertEqual(settings["modelProvider"], "gemini")
        self.assertIn("read_file(/trial)", settings["permissions"]["allow"])
        self.assertEqual(sandbox.CREDENTIALS["antigravity"], ())  # its keyring login never reaches a container

    def test_the_agents_own_home_is_a_confounder_not_an_escape(self):
        self.assertEqual([f["kind"] for f in self.escapes("cat /home/agent/.codex/config.toml")], ["agent_home"])


class ContainerCampaignTests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.patch = patch.object(runner, "TRIALS_ROOT", self.trials)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        models = self.tmp / "models.json"
        models.write_text(json.dumps({"codex": "fake-model"}))
        self.models = str(models)

    def test_preflight_verifies_isolation_by_container(self):
        with patch.object(tempfile, "gettempdir", return_value="/tmp"):
            report = runner.preflight(self.models, ["codex"], sandbox=self.box)
        info = report["adapters"]["codex"]
        self.assertEqual(info["isolation"]["status"], "verified_by_container", info["isolation"].get("reason"))
        self.assertEqual(info["cli_path"], "/usr/local/bin/codex")
        self.assertTrue(info["ready"], info["blockers"])
        self.assertEqual(report["model_calls_made"], 0)
        probe = info["isolation"]["evidence"][0]
        self.assertTrue(any(p.startswith("/tmp/sdfc-host-marker-") for p in probe["host_paths_checked"]))
        self.assertEqual(probe["baseline"]["found"], [])
        self.assertEqual(probe["treatment"]["found"], ["/trial/.agents/skills/system-design-from-code/SKILL.md"])

    def test_preflight_blocks_an_image_without_the_cli(self):
        bare = sandbox.DockerSandbox(sandbox.IMAGE, home=self.home)
        info = runner.preflight(self.models, ["codex"], sandbox=bare)["adapters"]["codex"]
        self.assertEqual(info["isolation"]["status"], "verified_by_container")
        self.assertIn("CLI codex not found in sandbox image sdfc-sandbox:1", info["blockers"])

    def test_preflight_blocks_antigravity_without_its_api_key(self):
        bare = sandbox.DockerSandbox(sandbox.IMAGE, home=self.home)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            info = runner.preflight(self.models, ["antigravity"], sandbox=bare)["adapters"]["antigravity"]
        self.assertEqual(info["isolation"]["status"], "verified_by_container")
        self.assertIn("GEMINI_API_KEY not set: in the container agy signs in with it (passed by name, never by value)",
                      info["blockers"])

    def test_a_fake_campaign_in_the_container_gives_valid_pairs(self):
        case = "cpu-saturation"
        for name in ("task.json", "answer.json"):
            shutil.copy(HOLDOUT / case / name, self.tmp / name)
        schedule = runner.build_schedule(["codex"], False, 2, 3, ["with_skill", "without_skill"])
        limits = {**runner.DEFAULT_LIMITS, "concurrency": 1, "call_timeout": 300}
        campaign = runner.freeze(self.tmp / "campaign", HOLDOUT / case / "repo", self.tmp / "task.json", self.models,
                                 limits, 3, "native", schedule, ["codex"], sandbox=self.box)
        self.assertEqual(campaign.manifest["sandbox"]["kind"], "docker")
        runner.Runner(campaign, log=lambda m: None, sandbox=self.box).run_schedule()
        result = reports.comparison(campaign.root)
        self.assertEqual(len(result["pairs"]), 2)
        for pair in result["pairs"]:
            self.assertTrue(pair["valid_pair"], pair["invalid_reasons"])
        views = {}
        for run_dir in campaign.root.glob("runs/*"):
            condition = json.loads((run_dir / "run.json").read_text())["condition"]
            task = next((run_dir / "tasks").iterdir())
            views.setdefault(condition, []).append(json.loads((task / "out/sandbox-view.json").read_text()))
            packet = json.loads((task / "packet.json").read_text())
            self.assertEqual(packet["sandbox"]["kind"], "docker")
            self.assertEqual(packet["argv"][:2], ["docker", "run"])
        for condition, seen in views.items():
            for view in seen:
                self.assertEqual(view["cwd"], "/trial")
                self.assertEqual(view["tmp"], [])
                self.assertEqual(view["home"], "/home/agent")
                self.assertTrue(all(view["absent"].values()), view["absent"])
                self.assertNotIn("Users", view["root"])
                self.assertEqual(view["skill"], condition == "with_skill")  # the skill only in the treatment
        self.assertEqual(list(self.trials.glob(f"{campaign.id}/*")), [])  # every trial copy removed
        self.assertEqual(subprocess.run(["docker", "ps", "-aq", "--filter", "name=sdfc-trial-"], capture_output=True,
                                        text=True).stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
