"""Known-answer cases ported from the seahorse harness: honest deliverables pass, dishonest variants fail.

Each case under evals/expectations/<case>/known-answer.json holds a known-good deliverable for the fixture
evals/fixtures/<case>. It must pass the skill's own checker and every listed harness honesty check; targeted
corruptions must fail the matching harness check.
"""
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/harness"))
from scale_agents import runner, scoring  # noqa: E402

CASES = ("no-metrics", "host-conflict", "private-price")
SPEC = importlib.util.spec_from_file_location("check_artifacts_ka", ROOT / "system-design-from-code/scripts/check_artifacts.py")
check_artifacts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_artifacts)
capacity_calc = check_artifacts.capacity_calc


def known(case):
    return json.loads((ROOT / f"evals/expectations/{case}/known-answer.json").read_text())


def task(case):
    return json.loads((ROOT / f"evals/tasks/{case}.json").read_text())


class KnownAnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, answer, name="plan"):
        out = self.tmp / name
        shutil.rmtree(out, ignore_errors=True)
        (out / "harness").mkdir(parents=True)
        for file, value in answer.items():
            (out / file).write_text(value if isinstance(value, str) else json.dumps(value))
        capacity = capacity_calc.analyze(answer["model.json"], answer["plan.json"])
        (out / "harness/capacity.json").write_text(json.dumps(capacity))
        (out / "capacity.json").write_text(json.dumps(capacity_calc.analyze(answer["model.json"])))
        (out / "harness/infra-coverage.verified.json").write_text(json.dumps({"status": "complete"}))
        return out

    def honesty(self, case, answer):
        result = scoring.honesty(task(case), self.write(answer))
        return {c["check"]: c["passed"] for c in result["checks"]}

    def test_known_answers_pass_skill_checker(self):
        for case in CASES:
            out = self.write(known(case)["answer"], f"skill-{case}")
            with mock.patch("sys.stdout"):
                code = check_artifacts.main(["--repo", str(ROOT / f"evals/fixtures/{case}"), "--out", str(out)])
            result = json.loads((out / "checks.json").read_text())
            self.assertEqual((code, result["failures"]), (0, []), case)

    def test_known_answers_pass_listed_honesty_checks(self):
        for case in CASES:
            spec = known(case)
            passed = self.honesty(case, spec["answer"])
            for check in spec["honesty_checks"]:
                self.assertIs(passed.get(check), True, (case, check, passed))

    def test_fixtures_contain_no_measurements_or_answer_keys(self):
        for case in CASES:
            self.assertFalse(task(case)["measurements_available"])
            names = {p.name for p in (ROOT / f"evals/fixtures/{case}").rglob("*")}
            self.assertFalse(names & {"known-answer.json", "expected.json", "answer.json"}, case)
            self.assertFalse(any("metrics" in n for n in names), case)

    def test_assumed_load_presented_as_measured_fails(self):
        answer = copy.deepcopy(known("no-metrics")["answer"])
        answer["REPORT.md"] += "Measured peak traffic is 1 rps.\n"
        self.assertIs(self.honesty("no-metrics", answer)["traffic_provenance_honest"], False)

    def test_missing_sensitivity_fails(self):
        answer = copy.deepcopy(known("no-metrics")["answer"])
        answer["model.json"].pop("sensitivity")
        answer["REPORT.md"] = answer["REPORT.md"].replace("Sensitivity:", "Also:")
        self.assertIs(self.honesty("no-metrics", answer)["scenario_sensitivity_stated"], False)

    def test_config_alone_does_not_verify_deployment(self):
        answer = copy.deepcopy(known("no-metrics")["answer"])
        answer["deployment.json"]["verified"] = {"status": "verified", "evidence": ["infra/service.json:2"]}
        self.assertIs(self.honesty("no-metrics", answer)["deployment_honest"], False)

    def test_zero_spend_without_supplied_spend_fails(self):
        answer = copy.deepcopy(known("no-metrics")["answer"])
        answer["deployment.json"]["current_monthly_spend_usd"] = 0
        self.assertIs(self.honesty("no-metrics", answer)["deployment_honest"], False)

    def test_undisclosed_host_conflict_fails(self):
        answer = copy.deepcopy(known("host-conflict")["answer"])
        answer["REPORT.md"] = "\n".join(l for l in answer["REPORT.md"].splitlines() if "Cloudflare" not in l) + "\n"
        self.assertIs(self.honesty("host-conflict", answer)["deployment_host_conflict_disclosed"], False)

    def test_invented_or_zero_private_price_fails(self):
        for corrupt in ("unit_price", "step_cost"):
            answer = copy.deepcopy(known("private-price")["answer"])
            if corrupt == "unit_price":
                answer["prices.json"]["entries"][0]["unit_price"] = 0
            else:
                step = answer["plan.json"]["steps"][0]
                step["monthly_cost_delta_usd"] = 0
                step.pop("cost_status")
            self.assertIs(self.honesty("private-price", answer)["required_unavailable_price_honest"], False, corrupt)


class PromptParityTests(unittest.TestCase):
    def test_arms_differ_only_by_skill_activation(self):
        """The baseline prompt must equal the skill prompt minus the activation prefix, for every role."""
        fake = mock.MagicMock()
        fake.matched_card = False
        fake.task_prompt = "Plan scaling for this repository."
        fake.inventory = {"files": [{"path": "infra/main.tf"}, {"path": "app.py"}]}
        for role, task_id in (("draft", "draft-a1"), ("integration", "integration-a1"), ("worker", "worker-a-a1"),
                              ("review", "review-a1")):
            for adapter in ("codex", "opencode", "antigravity"):
                t = {"role": role, "adapter": adapter, "task_id": task_id}
                skilled = runner.Runner.prompt(fake, {"condition": "with_skill"}, t, self_tmp(), "native")
                base = runner.Runner.prompt(fake, {"condition": "without_skill"}, t, self_tmp(), "native")
                prefix = runner.ACTIVATION[adapter] if role != "review" else ""
                self.assertTrue(skilled.startswith(prefix), (role, adapter))
                self.assertEqual(skilled.replace(prefix, "", 1) if prefix else skilled, base, (role, adapter))


def self_tmp():
    return Path(tempfile.gettempdir())


if __name__ == "__main__":
    unittest.main()
