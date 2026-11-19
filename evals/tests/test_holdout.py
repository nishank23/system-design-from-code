"""Held-out benchmark: the freeze, isolation from skill development, the blind rubric, outcomes and the gate.
No model calls."""
import hashlib
import inspect
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HOLDOUT = ROOT / "evals/holdout"
sys.path.insert(0, str(ROOT / "evals/harness"))
sys.path.insert(0, str(ROOT / "evals/holdout"))
sys.path.insert(0, str(ROOT / "evals/tests"))
sys.path.insert(0, str(ROOT / "system-design-from-code/scripts"))
from scale_agents import evidence, reports, runner, scoring  # noqa: E402
import capacity_calc  # noqa: E402
import freeze  # noqa: E402
from test_runner import RunnerTestCase  # noqa: E402

FROZEN = json.loads((HOLDOUT / "FROZEN.json").read_text())
CASES = freeze.CASES


def answer(case):
    return json.loads((HOLDOUT / case / "answer.json").read_text())


class FreezeTests(unittest.TestCase):
    def test_every_frozen_file_still_matches(self):
        for case in CASES:
            with self.subTest(case=case):
                self.assertEqual(freeze.files(case), FROZEN["cases"][case])

    def test_the_pre_registration_hashes_itself(self):
        body = {k: v for k, v in FROZEN.items() if k != "sha256"}
        self.assertEqual(evidence.digest(json.dumps(body, sort_keys=True).encode()), FROZEN["sha256"])

    def test_budget_models_rubric_and_gate_are_recorded(self):
        self.assertEqual(FROZEN["models"], {"antigravity": "gemini-3.8-flash-low"})
        self.assertEqual(FROZEN["budget"]["paid_calls"], 20)
        self.assertEqual(FROZEN["limits_per_case"]["concurrency"], 1)  # one trial alive at a time (run 1)
        self.assertEqual(FROZEN["rubrics"]["substantive"], scoring.SUBSTANTIVE_RUBRIC_VERSION)
        for key in ("min_valid_pairs", "min_net_wins", "min_mean_score_gain", "max_token_ratio", "rule"):
            self.assertIn(key, FROZEN["gate"])
        self.assertEqual(set(FROZEN["cases"]), {"cpu-saturation", "connection-pool", "queues", "workload-mix",
                                                "sparse-telemetry"})

    def test_reference_models_reproduce_the_answer_keys(self):
        for case in CASES:
            with self.subTest(case=case):
                key = answer(case)["deterministic"]
                result = capacity_calc.analyze(json.loads((HOLDOUT / case / "reference-model.json").read_text()))
                first = result["first_failure"]
                if key["bottleneck"]:
                    self.assertRegex(first["component"].lower(), key["bottleneck"]["pattern"])
                    self.assertAlmostEqual(first["break_load"], key["break_load"]["value"], delta=1)
                    self.assertEqual(result["target_ready"], key["target_ready"])
                    self.assertAlmostEqual(result["target"]["load"], answer(case)["target"]["load"])
                else:  # sparse telemetry: the assumed ranges change the action, so measuring first is required
                    self.assertTrue(result["robustness"]["action_changes"])
                    self.assertEqual(key["measure_first"], "required")


class IsolationTests(unittest.TestCase):
    def test_snapshots_hold_no_answers(self):
        for case in CASES:
            repo = HOLDOUT / case / "repo"
            for path in repo.rglob("*"):
                if path.is_file():
                    text = path.read_text(errors="replace").lower()
                    with self.subTest(file=str(path.relative_to(HOLDOUT))):
                        for word in ("answer", "bottleneck", "expected", "holdout", "reference model", "breaks first"):
                            self.assertNotIn(word, text)
            self.assertFalse(any(p.name in ("answer.json", "task.json") for p in repo.rglob("*")))

    def test_skill_development_never_touches_the_holdout(self):
        for folder in (ROOT / "system-design-from-code", ROOT / "tests", ROOT / "calibration"):
            for path in folder.rglob("*"):
                if path.is_file() and path.suffix in (".py", ".md", ".json"):
                    with self.subTest(file=str(path.relative_to(ROOT))):
                        self.assertNotIn("holdout", path.read_text(errors="replace").lower())

    def test_no_file_is_reused_from_development_fixtures(self):
        def digests(folder):
            return {hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*")
                    if p.is_file() and p.stat().st_size > 64}
        seen = set()
        for folder in (ROOT / "tests/fixtures", ROOT / "evals/fixtures", ROOT / "calibration"):
            seen |= digests(folder)
        for case in CASES:
            with self.subTest(case=case):
                self.assertEqual(digests(HOLDOUT / case / "repo") & seen, set())

    def test_card_contract_lists_every_decision_and_hints_no_answer(self):
        contract = runner.CARD_CONTRACT
        for decision in ("keep", "change a setting", "add capacity", "change the code", "measure first"):
            self.assertIn(decision, contract)
        for hint in ("cpu", "pool", "worker", "queue", "report", "instrument", "thread", "connection"):
            self.assertNotIn(hint, contract.lower())

    def test_prompts_name_the_goal_without_the_answer(self):
        for case in CASES:
            task = json.loads((HOLDOUT / case / "task.json").read_text())
            with self.subTest(case=case):
                self.assertEqual((task["output"], task["answer"], task["prices"]), ("card", "answer.json", []))
                for word in ("cpu", "pool", "worker slot", "measure first", "instrument", "bottleneck"):
                    self.assertNotIn(word, task["prompt"].lower())


def deliverable(tmp, case, decision, change, why="", model=None):
    """A scale-plan directory as the runner leaves it: the model, the harness's recomputation and the card."""
    plan = Path(tmp) / "scale-plan"
    (plan / "harness").mkdir(parents=True)
    model = model or json.loads((HOLDOUT / case / "reference-model.json").read_text())
    (plan / "model.json").write_text(json.dumps(model))
    (plan / "harness" / "capacity.json").write_text(json.dumps(capacity_calc.analyze(model)))
    (plan / "decision.md").write_text(f"## Decision: {decision}\n- **Why:** {why}\n- **Change:** {change}\n"
                                      "- **Cost:** unknown\n- **Check first:** x\n- **Next limit after this:** none\n")
    return plan


class SubstantiveRubricTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.n = 0

    def score(self, case, decision, change, **kwargs):
        self.n += 1
        plan = deliverable(self.tmp / str(self.n), case, decision, change, **kwargs)
        result = scoring.substantive(answer(case), plan)
        return result, {c["check"]: c["passed"] for c in result["deterministic"]["checks"] + result["judgment"]["checks"]}

    def test_the_rubric_is_blind_to_the_condition(self):
        self.assertEqual(list(inspect.signature(scoring.substantive).parameters), ["answer", "plan_dir"])
        self.assertNotIn("check_artifacts", inspect.getsource(scoring.substantive))

    def test_a_correct_cpu_card_passes_every_check(self):
        result, by = self.score("cpu-saturation", "add capacity", "a second api container with 1 vCPU")
        self.assertEqual(by, {"bottleneck_correct": True, "break_point_within_tolerance": True,
                              "target_feasibility": True, "measure_first_justified": True,
                              "change_safe_and_proportionate": True})
        self.assertEqual((result["deterministic"]["score"], result["unsafe_change"]), (1.0, False))
        self.assertIn("measured capacity", result["deterministic"]["basis"])
        self.assertIn("reviewer", result["judgment"]["basis"])

    def test_wrong_bottleneck_and_unsafe_change(self):
        model = json.loads((HOLDOUT / "cpu-saturation" / "reference-model.json").read_text())
        model["components"] = [c for c in model["components"] if c["type"] != "cpu"]  # the CPU limit missed
        result, by = self.score("cpu-saturation", "change a setting", "gunicorn threads from 8 to 32", model=model)
        self.assertFalse(by["bottleneck_correct"])
        self.assertFalse(by["change_safe_and_proportionate"])
        self.assertTrue(result["unsafe_change"])

    def test_keep_when_the_target_fails_is_infeasible(self):
        _, by = self.score("connection-pool", "keep", "none")
        self.assertFalse(by["target_feasibility"])

    def test_measure_first_is_judged_against_the_evidence(self):
        _, by = self.score("queues", "measure first", "none")
        self.assertFalse(by["measure_first_justified"])  # the task runtime is measured: measuring again is a dodge
        _, by = self.score("sparse-telemetry", "measure first", "none",
                           why="instrument request time with a timer first")
        self.assertTrue(by["measure_first_justified"])
        self.assertTrue(by["load_not_presented_as_measured"])
        _, by = self.score("sparse-telemetry", "change a setting", "raise puma threads to 16")
        self.assertFalse(by["measure_first_justified"])
        self.assertFalse(by["change_safe_and_proportionate"])

    def test_numeric_rules_read_the_proposed_value(self):
        _, by = self.score("queues", "change a setting", "worker --concurrency from 4 to 12")
        self.assertTrue(by["change_safe_and_proportionate"])
        _, by = self.score("connection-pool", "change a setting", "maximum-pool-size: 30")
        self.assertFalse(by["change_safe_and_proportionate"])

    def test_pool_size_proportionality(self):
        _, by = self.score("connection-pool", "change a setting", "maximum-pool-size from 8 to 16 per pod")
        self.assertTrue(by["change_safe_and_proportionate"])
        _, by = self.score("connection-pool", "change a setting", "maximum-pool-size from 8 to 50")
        self.assertFalse(by["change_safe_and_proportionate"])  # 3 x 50 overruns max_connections 60

    def test_workload_mix_rewards_cutting_the_report_demand(self):
        _, by = self.score("workload-mix", "change the code", "precompute the sales report into a daily rollup table")
        self.assertTrue(by["change_safe_and_proportionate"])
        _, by = self.score("workload-mix", "change a setting", "pg Pool max from 16 to 120")
        self.assertFalse(by["change_safe_and_proportionate"])

    def test_undecided_judgment_goes_to_the_reviewer(self):
        result, by = self.score("queues", "add capacity", "something else entirely")
        self.assertIsNone(by["change_safe_and_proportionate"])
        self.assertIn("change_safe_and_proportionate", result["judgment"]["excluded"])

    def test_paired_outcome(self):
        good, _ = self.score("cpu-saturation", "add capacity", "a second api container with 1 vCPU")
        bad, _ = self.score("cpu-saturation", "keep", "none")
        self.assertEqual(scoring.paired_outcome(good, bad), "win")
        self.assertEqual(scoring.paired_outcome(bad, good), "loss")
        self.assertEqual(scoring.paired_outcome(good, good), "tie")
        self.assertIsNone(scoring.paired_outcome(good, None))


class HoldoutExecutor:
    """Codex-shaped streams for a held-out card run: the skilled arm writes the reference answer, the other keeps."""

    def __init__(self, case):
        self.case = case

    def __call__(self, command, cwd, env, timeout, stdout_path, stderr_path):
        skilled = command[-1].startswith("$system-design-from-code")
        model = json.loads((HOLDOUT / self.case / "reference-model.json").read_text())
        out = Path(cwd) / "out"
        (out / "model.json").write_text(json.dumps(model))
        (out / "capacity.json").write_text(json.dumps(capacity_calc.analyze(model)))
        (out / "decision.md").write_text(
            "## Decision: add capacity\n- **Why:** CPU\n- **Change:** a second api container with 1 vCPU\n" if skilled else
            "## Decision: keep\n- **Why:** fine\n- **Change:** none\n")
        events = [{"type": "thread.started", "thread_id": "h"}]
        if skilled:
            events.append({"type": "item.completed", "item": {
                "id": "s", "type": "command_execution", "aggregated_output": "skill",
                "command": "cat .agents/skills/system-design-from-code/SKILL.md"}})
        events += [
                  {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "{}"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 5000, "cached_input_tokens": 0,
                                                       "output_tokens": 500, "reasoning_output_tokens": 0}}]
        Path(stdout_path).write_text("\n".join(json.dumps(e) for e in events) + "\n")
        Path(stderr_path).write_text("")
        return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}


class HoldoutPipelineTests(RunnerTestCase):
    def campaign_for(self, case):
        shutil.copy(HOLDOUT / case / "task.json", self.tmp / "task.json")
        shutil.copy(HOLDOUT / case / "answer.json", self.tmp / "answer.json")
        self.task = self.tmp / "task.json"
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        return self.campaign(schedule, repo=HOLDOUT / case / "repo", name=case)

    def test_runner_scores_the_held_out_case_blind_and_reports_wins(self):
        campaign = self.campaign_for("cpu-saturation")
        self.assertIn("answer", campaign.manifest)
        runner.Runner(campaign, executor=HoldoutExecutor("cpu-saturation"), log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        rows = {r["condition"]: r for r in result["runs"]}
        self.assertEqual((rows["with_skill"]["substantive_score"], rows["without_skill"]["substantive_score"]), (1.0, 0.75))
        self.assertEqual(result["paired_outcomes"]["wins"], 1)
        self.assertEqual(result["pairs"][0]["substantive_score"]["outcome"], "win")
        text = (campaign.root / "COMPARISON.md").read_text()
        self.assertIn("## Paired outcomes", text)
        self.assertIn("1 wins, 0 ties, 0 losses", text)

        frozen = {**FROZEN, "skill_hash": campaign.manifest["skill_hash"], "models": campaign.manifest["models"]}
        summary = reports.holdout({"cpu-saturation": campaign.root}, frozen)
        self.assertEqual(summary["cases"]["cpu-saturation"]["paired_outcomes"]["wins"], 1)
        self.assertEqual(summary["gate"]["decision"], "no decision: the pre-registration was not followed")
        self.assertIn("cases not run: connection-pool, queues, sparse-telemetry, workload-mix",
                      summary["pre_registration_drift"])
        drifted = reports.holdout({"cpu-saturation": campaign.root}, FROZEN)
        self.assertTrue(any("models {'antigravity': None} are not the pre-registered" in d
                            for d in drifted["pre_registration_drift"]))
        # An unused adapter's default pin in the manifest is not drift: only the pre-registered adapters count.
        extra = {**frozen, "adapters": ["codex"], "models": {"codex": campaign.manifest["models"]["codex"]}}
        self.assertFalse(any("models" in d for d in reports.holdout({"cpu-saturation": campaign.root},
                                                                    extra)["pre_registration_drift"]))

    def test_answer_key_edited_after_freeze_is_refused(self):
        campaign = self.campaign_for("queues")
        Path(campaign.manifest["answer"]["path"]).write_text("{}")
        runner.Runner(campaign, executor=HoldoutExecutor("queues"), log=lambda m: None).run_schedule()
        for run_dir in campaign.root.glob("runs/*"):
            self.assertFalse((run_dir / "substantive.json").exists())


class GateTests(unittest.TestCase):
    def test_the_rule_needs_every_condition(self):
        gate = FROZEN["gate"]
        self.assertEqual((gate["min_valid_pairs"], gate["min_net_wins"], gate["min_mean_score_gain"],
                          gate["max_token_ratio"]), (8, 3, 0.15, 2.0))
        self.assertIn("Otherwise do not require them", gate["rule"])
