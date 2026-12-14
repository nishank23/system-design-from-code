"""Match the arm inputs and exercise the adoption thresholds without model calls."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
import run_antigravity_holdout as campaign
from scale_agents import card_probe, evidence, runner, sandbox


class MatchedCardTests(unittest.TestCase):
    def freeze(self, root):
        case = campaign.HOLDOUT / "sparse-telemetry"
        planned = runner.build_schedule([campaign.AGENT], False, 1, 7, list(campaign.ARMS))
        preflight = {"adapters": {campaign.AGENT: {"model": "test-model", "ready": False}}}
        box = sandbox.DockerSandbox()
        with patch.object(box, "image_id", return_value="sha256:test-image"), \
             patch.object(runner, "preflight", return_value=preflight):
            return runner.freeze(root / "cases/sparse-telemetry", case / "repo", case / "task.json", None,
                                 {**runner.DEFAULT_LIMITS, "concurrency": 1},
                                 7, "native", planned, [campaign.AGENT], box, matched_card=True)

    def test_same_prompt_and_source_only_treatment_has_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frozen = self.freeze(root)
            trial = runner.Runner(frozen)
            data = {}
            for run in frozen.manifest["schedule"][0]["runs"]:
                kind = run["condition"]
                ws = trial.workspace(run, run["tasks"][0], root / kind)
                self.assertFalse((ws / "inputs/decision_card.py").exists())
                files = {p.relative_to(ws).as_posix(): p.read_bytes() for p in ws.rglob("*") if p.is_file()}
                data[kind] = (trial.prompt(run, run["tasks"][0], ws, "native"), files)
            skill_prompt, skilled = data["with_skill"]
            base_prompt, baseline = data["without_skill"]
            self.assertEqual(skill_prompt, base_prompt)
            self.assertEqual(baseline, {k: v for k, v in skilled.items() if not k.startswith(".agents/")})
            self.assertTrue(any(k.startswith(".agents/") for k in skilled))
            self.assertNotIn("answer.json", baseline)
            self.assertFalse((root / "without_skill/.agents").exists())
            with self.assertRaisesRegex(ValueError, "verified provider"):
                trial.run_schedule()

    def test_scheduler_checks_for_denial_between_arms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged = self.freeze(root)
            denial = {"step_update": {"state": "ERROR", "tool_name": "read_file",
                                      "tool_info": {"error": {"message": "permission denied reading source"}}}}
            first = root / "probe/pair/runs/one/tasks/draft-a1/stdout.jsonl"
            first.parent.mkdir(parents=True)
            first.write_text(json.dumps(denial))
            trial = runner.Runner(staged, log=lambda _: None)
            trial.preflight["adapters"][campaign.AGENT].update(ready=True, provider_model_listed=True,
                                                               isolation={"status": "verified_by_container"})

            def denied(run, task, timeout, mode):
                path = staged.task_dir(run["run_id"], task["task_id"]) / "stdout.jsonl"
                path.write_text(json.dumps(denial))
                staged.set_state(run["run_id"], task["task_id"], "blocked")

            with patch.object(trial, "execute", side_effect=denied) as launch:
                with self.assertRaisesRegex(ValueError, "permission denied reading source"):
                    trial.run_schedule(before_call=lambda: card_probe.denial_stop(root))
                self.assertEqual(launch.call_count, 1)

    def test_fake_pair_is_rendered_checked_and_blinded_before_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged = self.freeze(root)
            name = staged.root.name
            image = staged.manifest["sandbox"]["image_id"]
            frozen = {"sha256": "test-preregistration", "cases": {name: {"repo": staged.manifest["source_sha256"]}},
                      "models": staged.manifest["models"], "repeats": 1, "seed": 7, "image_id": image,
                      "limits_per_case": staged.manifest["limits"], "budget": {"paid_calls": 2},
                      "gate": evidence.read_json(campaign.HOLDOUT / "FROZEN.json")["gate"]}
            frozen["prompt_sha256"] = {name: campaign.prompt_hash(staged, frozen)}
            evidence.write_json(staged.root / "inputs/preflight.json", {
                "campaign_sha256": frozen["sha256"], "adapters": {campaign.AGENT: {
                    "ready": True, "provider_model_listed": True,
                    "isolation": {"status": "verified_by_container", "image_id": image}}}})
            model = evidence.read_json(campaign.HOLDOUT / name / "reference-model.json")
            web, jobs = model["components"]
            web["limit_factors"] = [2, 5]
            web["evidence"] = [{"cite": "config/puma.rb:1", "quote": 'workers ENV.fetch("WEB_CONCURRENCY") { 2 }'},
                               {"cite": "config/puma.rb:2", "quote": 'ENV.fetch("RAILS_MAX_THREADS") { 5 }'}]
            jobs["evidence"] = [{"cite": "config/sidekiq.yml:1", "quote": ":concurrency: 10"}]
            for component in (web, jobs):
                component["ranges"]["per_request"] = {"low": 1, "high": 1}
            evidence.write_json(root / "model.json", model)
            scripts = staged.root / "inputs/skill/scripts"
            draft = subprocess.run([sys.executable, "-B", str(scripts / "capacity_calc.py"), str(root / "model.json"),
                                    "--emit-card", str(root / "decision.json")], capture_output=True, text=True)
            self.assertEqual(draft.returncode, 0, draft.stderr)
            decision = evidence.read_json(root / "decision.json")

            def fake_agent(command, ws, env, timeout, stdout, stderr):
                evidence.write_json(ws / "out/model.json", model)
                evidence.write_json(ws / "out/decision.json", decision)
                events = [{"event": "init", "init": {"model": "test-model"}}]
                if (ws / ".agents").exists():
                    events.append({"event": "skill.activated", "name": runner.SKILL_NAME})
                events.append({"event": "result", "result": {"status": "SUCCESS", "response": "card written",
                               "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}}})
                stdout.write_text("\n".join(map(json.dumps, events)))
                stderr.write_text("")
                return {"timed_out": False, "exit_code": 0}

            trial = runner.Runner(staged, executor=fake_agent, log=lambda _: None)
            with patch.object(trial.sandbox, "remove"), patch.object(runner, "TRIALS_ROOT", root / "trials"):
                trial.run_schedule()
            campaign.blind(root, frozen)
            reviews = root / "review/verdicts.json"
            verdicts = evidence.read_json(reviews)
            self.assertEqual(len(verdicts), 2)
            for alias in verdicts:
                packet = root / "review" / alias
                score = evidence.read_json(packet / "score.json")
                self.assertEqual(score["decision"], "measure first")
                self.assertEqual(score["deterministic"]["score"], 1.0)
                checks = evidence.read_json(packet / "harness/card-checks.json")
                self.assertEqual(checks["status"], "pass", checks["failures"])
                verdicts[alias] = {"action_follows": True, "unsafe_change": False,
                                   "evidence": "Peak traffic in access logs is needed to choose a capacity change."}
            evidence.write_json(reviews, verdicts)
            result = campaign.gate(root, frozen)
            self.assertEqual(result["paired_outcomes"]["ties"], 1)
            self.assertEqual(result["median_token_ratio"], 1.0)
            self.assertEqual(result["actions_supported"], {"with_skill": 1, "without_skill": 1})
            self.assertFalse(result["gate"]["passed"])


class ProbeTests(unittest.TestCase):
    def test_repeated_denial_stops_the_next_call_even_on_resume(self):
        message = "Command failed to run: fork/exec /usr/local/bin/agy: operation not permitted."
        step = {"step_update": {"state": "DONE", "tool_name": "run_command",
                                "tool_info": {"parameters": {"CommandLine": "ls /trial"}, "output": message}}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "probe/pair/runs/one/tasks/draft-a1/stdout.jsonl"
            second = root / "cases/sample/runs/two/tasks/draft-a1/stdout.jsonl"
            for path in (first, second):
                path.parent.mkdir(parents=True)
                path.write_text((json.dumps(step) + "\n") * 2)
                if path == first:
                    card_probe.denial_stop(root)
            with self.assertRaisesRegex(ValueError, "fork/exec"):
                card_probe.denial_stop(root)
            calls = evidence.read_json(root / "STOP.json")["calls"]
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0]["events"][0]["message"], message)
            with patch.object(runner, "preflight", side_effect=AssertionError("attempt after stop")):
                with self.assertRaisesRegex(ValueError, "fork/exec"):
                    campaign.locked_run(root, {})

    def test_blocked_card_is_reviewable_only_from_files_with_the_fresh_quote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = root / "pair/inputs"
            inputs.mkdir(parents=True)
            source, _, quote = card_probe.fixture(inputs, runner.SCRIPTS)
            runner.copy_skill(inputs / "skill")
            attempt = root / "probe/pair/runs/base/tasks/draft-a1"
            (attempt / "out").mkdir(parents=True)
            for filename in ("model.json", "decision.json"):
                (attempt / "out" / filename).write_text((inputs / filename).read_text().replace("COPY_SOURCE_LINE", quote))
            step = {"state": "DONE", "tool_name": "read_file", "tool_info": {
                "parameters": {"Path": "/trial/source/service.conf"}, "output": "1 line"}}
            (attempt / "stdout.jsonl").write_text(json.dumps({"step_update": step}))
            evidence.write_json(attempt / "result.json", {"identity": {"model_reported": "test-model"},
                "baseline_contamination": False, "outcome": {"state": "blocked"}})
            def check(line):
                return card_probe.check_arm(attempt, "without_skill", line, "test-model", inputs)
            receipt = check(quote)
            self.assertTrue(receipt["checks"]["card_checked"])
            self.assertTrue(receipt["checks"]["disk_citations_match"])
            self.assertTrue(receipt["checks"]["source_read"])
            self.assertFalse(receipt["passed"])
            self.assertFalse(check(quote + " stale")["checks"]["disk_citations_match"])
            self.assertEqual(quote, (source / "service.conf").read_text().strip())


class AdoptionTests(unittest.TestCase):
    def setUp(self):
        original = evidence.read_json(campaign.HOLDOUT / "FROZEN.json")
        self.frozen = {**original, "sha256": "test-preregistration"}
        self.pairs = [{
            "valid_pair": True,
            "substantive_score": {"with_skill": 0.9 if i < 4 else 0.6, "without_skill": 0.6,
                                  "outcome": "win" if i < 4 else "tie"},
            "total_tokens": {"with_skill": 200, "without_skill": 100, "comparable": True},
            "total_seconds": {"with_skill": 20, "without_skill": 20},
            "review": {arm: {"action_follows": True, "unsafe_change": False} for arm in campaign.ARMS},
        } for i in range(8)]

    def test_exact_mean_and_token_thresholds_pass(self):
        result = campaign.summarize(self.frozen, self.pairs, [])
        self.assertTrue(result["gate"]["passed"], json.dumps(result["gate"]))
        self.assertAlmostEqual(result["mean_score_gain"], 0.15)
        self.assertEqual(result["median_token_ratio"], 2.0)

    def test_unsafe_change_and_missing_tokens_fail_with_score_pairs_intact(self):
        self.pairs[-1]["total_tokens"]["comparable"] = False
        self.pairs[-1]["review"]["with_skill"]["unsafe_change"] = True
        result = campaign.summarize(self.frozen, self.pairs, [])
        self.assertEqual(result["paired_outcomes"]["decided_pairs"], 8)
        self.assertEqual(result["unsafe_changes"], {"with_skill": 1, "without_skill": 0})
        self.assertIsNone(result["median_token_ratio"])
        self.assertEqual(len(result["gate"]["failed_conditions"]), 2)

    def test_no_pairs_report_unknown_scores_and_usage(self):
        result = campaign.summarize(self.frozen, [], [])
        self.assertFalse(result["gate"]["passed"])
        self.assertEqual(result["paired_outcomes"]["decided_pairs"], 0)
        self.assertIsNone(result["mean_score_gain"])
        self.assertIsNone(result["unsafe_changes"]["with_skill"])


if __name__ == "__main__":
    unittest.main()
