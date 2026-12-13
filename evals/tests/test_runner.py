"""Runner, scoring and report regressions with a fake executor. No model calls."""
from __future__ import annotations

import ast
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/harness"))
from scale_agents import evidence, reports, runner, scoring  # noqa: E402
import run_agents  # noqa: E402

FIXTURE = ROOT / "evals/fixtures/request-api"
EXPECTED = ROOT / "evals/expectations/request-api"


def ready_preflight(models_file, agents):
    return {"checked_at": evidence.now(), "skill_hash": "x", "model_calls_made": 0,
            "adapters": {a: {"model": f"{a}-model", "version": "1.0.0", "ready": True, "blockers": [],
                             "isolation": {"status": "verified"}} for a in agents}}


def reference_files(model_override=None):
    model = json.loads((EXPECTED / "model.json").read_text())
    model["baseline"].update(status="measured", source="ops/metrics/2026-10-peak.json")
    if model_override:
        model = model_override(model)
    plan = {"baseline_monthly_cost_usd": None, "steps": [
        {"title": "Commit the order before calling the payment provider (shorter DB connection hold)",
         "changes": {"app DB connection pool": {"hold_ms": 25}, "Cloud SQL max_connections": {"hold_ms": 25}},
         "monthly_cost_delta_usd": 0}]}
    return {"architecture.md": "# Architecture\n", "REPORT.md": "# Report\n", "model.json": model, "plan.json": plan,
            "prices.json": {"entries": []},
            "infra-coverage.json": {"status": "partial", "files": [], "external_references": ["edge module"]},
            "deployment.json": {"configured": [{"host": "Cloud Run", "plan_tier": None, "region": "us-central1",
                                                "evidence": "infra/env/prod.tfvars:1"}],
                                "verified": {"status": "unverified", "evidence": []},
                                "current_monthly_spend_usd": None, "spend_status": "unknown", "spend_source": None}}


class FakeExecutor:
    """Emits Codex-shaped streams; reads every inventory file via a tool output."""

    def __init__(self, degrade_baseline=True, fail_adapter=None):
        self.calls = []
        self.degrade_baseline = degrade_baseline
        self.fail_adapter = fail_adapter

    def __call__(self, command, cwd, env, timeout, stdout_path, stderr_path):
        self.calls.append(command)
        adapter = {"codex": "codex", "opencode": "opencode", "agy": "antigravity"}[command[0]]
        prompt = command[-1]
        if adapter == self.fail_adapter:
            Path(stdout_path).write_text("")
            Path(stderr_path).write_text("Error: quota exceeded\n")
            return {"exit_code": 1, "timed_out": False, "time_to_first_output_seconds": None}
        events = [{"type": "thread.started", "thread_id": f"t{len(self.calls)}"}]
        skilled = prompt.startswith("$system-design-from-code")
        if "Review a scaling-analysis deliverable" in prompt:
            message = {"verdict": "revise", "scores": {"repo_and_infra": 2, "traffic": 2, "breaks": 1,
                                                        "prices": 0, "plan": 1, "project_fit": 2},
                       "findings": [{"severity": "high", "location": "prices.json", "evidence": "no entries",
                                     "issue": "no live prices"}], "summary": "fake review"}
        else:
            for path in sorted((Path(cwd) / "source").rglob("*")):
                if path.is_file() and (skilled or not self.degrade_baseline):
                    events.append({"type": "item.completed", "item": {
                        "id": f"c{path.name}", "type": "command_execution",
                        "command": f"cat {path}", "aggregated_output": path.read_text()}})
            if skilled:
                events.append({"type": "item.completed", "item": {
                    "id": "calc", "type": "command_execution",
                    "command": "python3 .agents/skills/system-design-from-code/scripts/capacity_calc.py model.json",
                    "aggregated_output": "ok"}})
            override = None
            if not skilled and self.degrade_baseline:
                def override(model):  # daily-average trap
                    model["baseline"]["load"] = 13.9
                    return model
            message = {"files": reference_files(override), "observations": [], "assumptions": []}
        events.append({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": json.dumps(message)}})
        events.append({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 400,
                                                            "output_tokens": 200, "reasoning_output_tokens": 50}})
        Path(stdout_path).write_text("\n".join(json.dumps(e) for e in events) + "\n")
        Path(stderr_path).write_text("")
        return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.patches = [patch.object(runner, "TRIALS_ROOT", self.tmp / "trials"),
                        patch.object(runner, "preflight", ready_preflight)]
        for p in self.patches:
            p.start()
        self.task = self.tmp / "task.json"
        self.task.write_text(json.dumps({"prompt": "Plan scaling.", "prices": [],
                                         "expected": str(EXPECTED / "expected.json")}))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def campaign(self, schedule, limits=None, repo=FIXTURE, name="c1"):
        limits = {**runner.DEFAULT_LIMITS, **(limits or {})}
        agents = sorted({t["adapter"] for p in schedule for r in p["runs"] for t in r["tasks"]})
        return runner.freeze(self.tmp / name, repo, self.task, None, limits, 7, "native", schedule, agents)


class FreezeTests(RunnerTestCase):
    def git_repo(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        run = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
        run("init", "-q")
        (repo / "app.py").write_text("POOL = 5\n")
        run("add", ".")
        run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
        (repo / "app.py").write_text("POOL = 10\n")          # dirty tracked
        (repo / "Dockerfile").write_text("FROM python\n")     # untracked source
        (repo / ".env").write_text("SECRET=1\n")              # credential: excluded
        return repo

    def test_dirty_source_frozen_and_untouched(self):
        repo = self.git_repo()
        before = evidence.manifest(repo)
        schedule = runner.build_schedule(["codex"], False, 1, 1, ["with_skill"])
        campaign = self.campaign(schedule, repo=repo)
        source = campaign.root / "inputs/source"
        self.assertEqual((source / "app.py").read_text(), "POOL = 10\n")
        self.assertTrue((source / "Dockerfile").exists())
        self.assertFalse((source / ".env").exists())
        after = evidence.manifest(repo)
        self.assertEqual(before["source_sha256"], after["source_sha256"])
        self.assertEqual(before["git_status_sha256"], after["git_status_sha256"])

    def test_escaping_symlink_rejected(self):
        repo = self.tmp / "linky"
        repo.mkdir()
        (repo / "ok.txt").write_text("x\n")
        os.symlink("/etc/hosts", repo / "escape")
        schedule = runner.build_schedule(["codex"], False, 1, 1, ["with_skill"])
        with self.assertRaises(ValueError):
            self.campaign(schedule, repo=repo)

    def test_output_inside_repo_rejected(self):
        schedule = runner.build_schedule(["codex"], False, 1, 1, ["with_skill"])
        with self.assertRaises(ValueError):
            runner.freeze(FIXTURE / "out", FIXTURE, self.task, None, runner.DEFAULT_LIMITS, 1, "native", schedule, ["codex"])


class PipelineTests(RunnerTestCase):
    def test_solo_pair_end_to_end_reports_and_scores(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        fake = FakeExecutor()
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        self.assertEqual(len(fake.calls), 4)
        self.assertEqual(result["invocations"]["by_state"], {"completed": 4})
        pair = result["pairs"][0]
        self.assertTrue(pair["valid_pair"], pair["invalid_reasons"])
        skill, base = pair["fixture_score"]["with_skill"], pair["fixture_score"]["without_skill"]
        self.assertGreater(skill, base)
        self.assertEqual(pair["total_tokens"]["delta"], 0)
        self.assertTrue(pair["total_tokens"]["comparable"])
        for name in ("COMPARISON.json", "COMPARISON.csv", "COMPARISON.md"):
            self.assertTrue((campaign.root / name).exists())
        run_dir = next(campaign.root.glob("runs/*-skill"))
        score = evidence.read_json(run_dir / "score.json")
        checks = {c["check"]: c["passed"] for c in score["checks"]}
        self.assertTrue(checks["stage1_infra_files_read"])
        self.assertTrue(checks["stage2_baseline_load"])
        self.assertTrue(checks["stage3_first_failure"])
        self.assertTrue(checks["stage3_breaches_10x"])
        self.assertFalse(checks["stage4_live_prices"])  # no prices captured in this offline task
        usage = evidence.read_json(run_dir / "USAGE.json")
        self.assertEqual(usage["tokens"]["all"], {"value": 2400, "complete": True, "label": "complete total",
                                                  "coverage": "2/2 invocations"})
        self.assertEqual(usage["tasks"][0]["reasoning_tokens"], 50)
        self.assertTrue((run_dir / "REVIEW.md").read_text().startswith("# Review"))
        base_dir = next(campaign.root.glob("runs/*-base"))
        coverage = evidence.read_json(base_dir / "scale-plan/harness/infra-coverage.verified.json")
        self.assertEqual(coverage["complete_files"], 0)  # unread files never pass as read
        self.assertTrue(campaign.manifest["preservation"]["unchanged"])
        activation = evidence.read_json(run_dir / "tasks/draft-a1/result.json")["skill_activation"]
        self.assertIn("helper_executed", activation["markers"])

    def test_failed_draft_blocks_review_and_reports_partial(self):
        schedule = runner.build_schedule(["opencode"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        fake = FakeExecutor(fail_adapter="opencode")
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(result["invocations"]["by_state"], {"blocked": 4})
        self.assertFalse(result["pairs"][0]["valid_pair"])
        self.assertIsNone(result["pairs"][0]["fixture_score"]["delta"])

    def test_team_pipeline_runs_workers_then_integration(self):
        schedule = runner.build_schedule([], True, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        fake = FakeExecutor()
        worker_message = json.dumps({"role": "worker", "files_read": []})

        def executor(command, cwd, env, timeout, stdout_path, stderr_path):
            if command[0] in ("opencode", "agy"):
                fake.calls.append(command)
                stream = ([{"type": "text", "sessionID": "s", "part": {"id": "p", "type": "text", "text": worker_message}},
                           {"type": "step_finish", "sessionID": "s", "part": {"type": "step-finish", "reason": "stop",
                                                                             "tokens": {"input": 10, "output": 5}}}]
                          if command[0] == "opencode" else
                          [{"type": "result", "result": {"status": "SUCCESS", "response": worker_message,
                                                         "usage": {"input_tokens": 7, "output_tokens": 3}}}])
                Path(stdout_path).write_text("\n".join(json.dumps(e) for e in stream) + "\n")
                Path(stderr_path).write_text("")
                if command[0] == "agy":
                    settings = json.loads(Path(command[command.index("--settings") + 1]).read_text())
                    self.assertIn(f"read_file({cwd})", settings["permissions"]["allow"])
                    self.assertFalse(any("*" in r for r in settings["permissions"]["allow"] if not r.startswith(("command", "grep", "find"))))
                if command[0] == "opencode":
                    self.assertTrue(env["OPENCODE_CONFIG"].endswith("opencode.json"))
                    self.assertTrue((Path(cwd) / ".opencode/skills/system-design-from-code/SKILL.md").exists())
                return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}
            return fake(command, cwd, env, timeout, stdout_path, stderr_path)

        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        reports.comparison(campaign.root)
        run_dir = next(campaign.root.glob("runs/*"))
        order = [h["task_id"] for h in map(json.loads, (campaign.root / "events.jsonl").read_text().splitlines())
                 if h["event"] == "task_state" and h["state"] == "running"]
        self.assertEqual(set(order[:2]), {"worker-a-a1", "worker-b-a1"})
        self.assertEqual(order[2:], ["integration-a1", "review-a1"])
        self.assertEqual(list((runner.TRIALS_ROOT / campaign.id).iterdir()), [])  # trial copies removed after collection
        usage = evidence.read_json(run_dir / "USAGE.json")
        self.assertEqual(usage["tokens"]["draft"]["label"], "known subtotal")  # OpenCode total unreported

    def test_call_limit_cancels_unscheduled_pairs(self):
        schedule = runner.build_schedule(["codex"], False, 2, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule, limits={"max_calls": 4})
        fake = FakeExecutor()
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        self.assertEqual(len(fake.calls), 4)
        self.assertEqual(campaign.manifest["stop_reason"], "call limit would be exceeded")
        states = reports.comparison(campaign.root)["invocations"]["by_state"]
        self.assertEqual(states, {"completed": 4, "cancelled": 4})

    def test_token_threshold_stops_new_pairs(self):
        schedule = runner.build_schedule(["codex"], False, 2, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule, limits={"max_tokens": 1000})
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        self.assertEqual(campaign.manifest["stop_reason"], "observed-token soft threshold reached")

    def test_resume_never_reruns_completed_tasks(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        run_id = schedule[0]["runs"][0]["run_id"]
        fake = FakeExecutor()
        campaign.set_state(run_id, "draft-a1", "running")  # simulated crash mid-call
        runner.resume(campaign)
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        self.assertEqual(campaign.state(run_id, "draft-a1"), "cancelled")
        self.assertEqual(campaign.state(run_id, "review-a1"), "blocked")
        self.assertEqual(fake.calls, [])

    def test_blocked_adapter_tasks_reported_not_run(self):
        schedule = runner.build_schedule(["antigravity"], False, 1, 3, ["with_skill", "without_skill"])

        def blocked(models_file, agents):
            report = ready_preflight(models_file, agents)
            report["adapters"]["antigravity"].update(ready=False, blockers=["no pinned model"])
            return report
        with patch.object(runner, "preflight", blocked):
            campaign = self.campaign(schedule)
        fake = FakeExecutor()
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        self.assertEqual(fake.calls, [])
        self.assertEqual(reports.comparison(campaign.root)["invocations"]["by_state"], {"blocked": 4})


class ReviewFindingTests(RunnerTestCase):
    def test_token_threshold_checked_before_each_submission(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule, limits={"max_tokens": 1000, "concurrency": 1})
        fake = FakeExecutor()
        runner.Runner(campaign, executor=fake, log=lambda m: None).run_schedule()
        self.assertEqual(len(fake.calls), 1)  # draft used 1,200 tokens; its review is not started
        run_id = schedule[0]["runs"][0]["run_id"]
        self.assertEqual(campaign.state(run_id, "review-a1"), "cancelled")

    def test_usage_persisted_when_collection_fails(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        with patch.object(runner.Runner, "_collect", side_effect=RuntimeError("boom")):
            runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        run_id = schedule[0]["runs"][0]["run_id"]
        result = evidence.read_json(campaign.task_dir(run_id, "draft-a1") / "result.json")
        self.assertEqual(result["usage"]["total_tokens"], 1200)
        self.assertEqual(result["outcome"]["state"], "failed")
        self.assertGreaterEqual(campaign.manifest["observed_tokens"], 1200)

    def test_prose_mentioning_helper_is_not_activation(self):
        prose = json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                            "text": "I could not run capacity_calc.py from system-design-from-code/scripts/"}})
        self.assertFalse(runner.activation_evidence("codex", prose, {})["verified"])
        call = json.dumps({"type": "item.completed", "item": {"type": "command_execution",
                           "command": "python3 .agents/skills/system-design-from-code/scripts/capacity_calc.py m.json"}})
        self.assertIn("helper_executed", runner.activation_evidence("codex", call, {})["markers"])

    def test_trial_paths_hide_condition_and_skill_is_frozen(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        seen = []

        def executor(command, cwd, env, timeout, stdout_path, stderr_path):
            seen.append(str(cwd))
            return FakeExecutor()(command, cwd, env, timeout, stdout_path, stderr_path)
        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        self.assertTrue(seen and not any("skill" in Path(p).name or "base" in Path(p).name for p in seen))
        self.assertEqual(runner.skill_hash(campaign.root / "inputs/skill"), campaign.manifest["skill_hash"])

    def test_failed_review_invalidates_pair(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        fake = FakeExecutor()

        def executor(command, cwd, env, timeout, stdout_path, stderr_path):
            if "Review a scaling-analysis deliverable" in command[-1] and not fake.calls[-1:] == ["x"]:
                fake.calls.append("x")
                Path(stdout_path).write_text("")
                Path(stderr_path).write_text("")
                return {"exit_code": 1, "timed_out": False, "time_to_first_output_seconds": None}
            return fake(command, cwd, env, timeout, stdout_path, stderr_path)
        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        pair = reports.comparison(campaign.root)["pairs"][0]
        self.assertFalse(pair["valid_pair"])
        self.assertIsNone(pair["fixture_score"]["delta"])

    def test_price_entry_bound_to_capture_and_amount(self):
        tmp = Path(tempfile.mkdtemp())
        page = b"<td>SSD storage capacity</td><td>$0.000232877 / 1 gibibyte hour</td>"
        (tmp / "cap.source").write_bytes(page)
        index = [{"capture_path": "cap.source", "source_url": "https://cloud.google.com/sql/pricing"}]
        entry = {"id": "ssd", "source_url": "https://cloud.google.com/sql/pricing", "fetched_at": evidence.now(),
                 "region": "r", "sku": "ssd", "unit": "GiB-hour", "currency": "USD", "capture_path": "cap.source",
                 "capture_sha256": evidence.digest(page), "unit_price": 0.000232877,
                 "price_excerpt": "SSD storage capacity $0.000232877 / 1 gibibyte hour"}
        start = "2000-01-01T00:00:00+00:00"
        self.assertTrue(evidence.price_coverage({"entries": [entry]}, start, tmp, index)["entries"][0]["verified_live"])
        for bad in ({"unit_price": -1}, {"unit_price": 0.5}, {"source_url": "https://invented.example/pricing"}):
            result = evidence.price_coverage({"entries": [{**entry, **bad}]}, start, tmp, index)
            self.assertFalse(result["entries"][0]["verified_live"], bad)
        shutil.rmtree(tmp)


class FileDeliverableTests(RunnerTestCase):
    def test_out_files_accepted_when_agy_closes_with_empty_message(self):
        schedule = runner.build_schedule(["antigravity"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        codex = FakeExecutor()

        def executor(command, cwd, env, timeout, stdout_path, stderr_path):
            if command[0] != "agy":
                return codex(command, cwd, env, timeout, stdout_path, stderr_path)
            self.assertIn("accept-edits", command)
            for name, value in reference_files().items():
                (Path(cwd) / "out" / name).write_text(value if isinstance(value, str) else json.dumps(value))
            Path(stdout_path).write_text(json.dumps({"event": "result", "result": {
                "status": "SUCCESS", "response": "", "usage": {"input_tokens": 5, "output_tokens": 1, "total_tokens": 6}}}))
            Path(stderr_path).write_text("")
            return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}
        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        run_id = schedule[0]["runs"][0]["run_id"]
        self.assertEqual(campaign.state(run_id, "draft-a1"), "completed")
        self.assertTrue((campaign.root / "runs" / run_id / "scale-plan/model.json").exists())
        self.assertEqual(campaign.state(run_id, "review-a1"), "completed")


class RetryTests(RunnerTestCase):
    def test_retry_adds_new_attempt_and_keeps_failed_one(self):
        schedule = runner.build_schedule(["opencode"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(fail_adapter="opencode"), log=lambda m: None).run_schedule()
        run_id = next(r["run_id"] for r in schedule[0]["runs"] if r["condition"] == "with_skill")
        self.assertEqual(runner.add_retry(campaign, run_id, "draft-a1"), ["draft-a2", "review-a2"])
        with self.assertRaises(ValueError):  # a planned attempt cannot be retried again
            runner.add_retry(campaign, run_id, "draft-a2")
        self.assertEqual(campaign.state(run_id, "draft-a2"), "planned")
        self.assertEqual(campaign.state(run_id, "review-a2"), "planned")
        self.assertEqual(campaign.state(run_id, "draft-a1"), "blocked")


class IsolationTests(RunnerTestCase):
    def test_escape_detected_only_from_tool_calls(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["without_skill"])
        campaign = self.campaign(schedule)
        ws = runner.TRIALS_ROOT / campaign.id / "abc"
        call = lambda c: json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": c}})
        self.assertEqual(runner.workspace_escape(call(f"cat /private{ws}/source/app/db.py"), ws, campaign), [])
        mention = json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "cat README.md",
                              "aggregated_output": f"docs live in {FIXTURE}"}})
        self.assertEqual(runner.workspace_escape(mention, ws, campaign), [])  # content, not an action
        sibling = runner.workspace_escape(call(f"cat {runner.TRIALS_ROOT}/{campaign.id}/other/source/a"), ws, campaign)
        self.assertEqual(sibling[0]["kind"], "read")
        listing = runner.workspace_escape(call("ls -la ../.."), ws, campaign)
        self.assertEqual(listing[0]["kind"], "list")
        relative = runner.workspace_escape(call("cat system-design-from-code-workspace/x/inputs/task.json"), ws, campaign)
        self.assertEqual(relative[0]["kind"], "read")

    def test_agent_env_pins_pwd_to_workspace(self):
        ws = self.tmp / "ws"
        for adapter in ("codex", "opencode", "antigravity"):
            self.assertEqual(runner.Runner.agent_env(adapter, "m", ws)["PWD"], str(ws))


class EvidenceTests(unittest.TestCase):
    def test_numbered_tool_output_counts_as_full_read(self):
        inventory = evidence.infrastructure_inventory(FIXTURE)
        text = (FIXTURE / "infra/env/prod.tfvars").read_text()
        numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(text.splitlines(), 1))
        stream = json.dumps({"type": "x", "output": numbered})
        reads = runner.observed_reads([("t", stream)], FIXTURE, inventory)
        coverage = evidence.coverage(inventory, reads, FIXTURE)
        status = {f["path"]: f["read_status"] for f in coverage["files"]}
        self.assertEqual(status["infra/env/prod.tfvars"], "complete")
        self.assertEqual(status["infra/main.tf"], "unverified")
        self.assertEqual(coverage["status"], "partial")

    def test_nl_numbered_output_with_blank_lines_counts_as_read(self):
        inventory = evidence.infrastructure_inventory(FIXTURE)
        text = (FIXTURE / "infra/variables.tf").read_text()
        numbered = "".join(f"{i:6}\t{line}" for i, line in enumerate(text.splitlines(True), 1))
        reads = runner.observed_reads([("t", json.dumps({"aggregated_output": "FILE x\n" + numbered}))], FIXTURE, inventory)
        self.assertIn("infra/variables.tf", [r["receipt"]["path"] for r in reads])

    def test_truncated_output_is_not_a_read(self):
        inventory = evidence.infrastructure_inventory(FIXTURE)
        text = (FIXTURE / "infra/main.tf").read_text()[:200]
        reads = runner.observed_reads([("t", json.dumps({"aggregated_output": text}))], FIXTURE, inventory)
        self.assertEqual(reads, [])

    def test_module_sources_ignore_provider_sources(self):
        inventory = evidence.infrastructure_inventory(FIXTURE)
        targets = {r["target"]: r["status"] for r in inventory["references"]}
        self.assertNotIn("hashicorp/google", targets)
        self.assertEqual(targets["./modules/db"], "local_present")
        self.assertEqual(targets["git::https://git.example.com/platform/edge-cdn.git?ref=v3.2.0"], "unresolved")

    def test_batch_fixture_has_no_infrastructure(self):
        inventory = evidence.infrastructure_inventory(ROOT / "evals/fixtures/batch-sync")
        self.assertEqual(inventory["status"], "absent")

    def test_visible_text_price_excerpt_verified(self):
        tmp = Path(tempfile.mkdtemp())
        page = b"<tr><td>SSD storage capacity</td><td>$0.000232877 / 1 gibibyte hour</td></tr>"
        (tmp / "cap.source").write_bytes(page)
        prices = {"entries": [{"id": "ssd", "source_url": "https://cloud.example.com/pricing", "fetched_at": evidence.now(), "region": "r", "unit_price": 0.000232877,
                               "sku": "ssd", "unit": "GiB-hour", "currency": "USD", "capture_path": "cap.source",
                               "capture_sha256": evidence.digest(page),
                               "price_excerpt": "SSD storage capacity $0.000232877 / 1 gibibyte hour"}]}
        checked = evidence.price_coverage(prices, "2000-01-01T00:00:00+00:00", tmp)
        self.assertTrue(checked["entries"][0]["verified_live"])
        prices["entries"][0]["price_excerpt"] = "SSD storage capacity $0.0001 / 1 gibibyte hour"
        self.assertFalse(evidence.price_coverage(prices, "2000-01-01T00:00:00+00:00", tmp)["entries"][0]["verified_live"])
        shutil.rmtree(tmp)


class ReferenceModelTests(unittest.TestCase):
    def test_reference_models_match_expectations(self):
        sys.path.insert(0, str(ROOT / "system-design-from-code/scripts"))
        import capacity_calc
        for case in ("request-api", "batch-sync"):
            expected = json.loads((ROOT / f"evals/expectations/{case}/expected.json").read_text())
            result = capacity_calc.analyze(json.loads((ROOT / f"evals/expectations/{case}/model.json").read_text()))
            first = result["first_failure"]
            self.assertRegex(first["component"].lower(), expected["first_failure"]["pattern"])
            self.assertAlmostEqual(first["multiplier"], expected["first_failure"]["multiplier"], delta=0.05)
            for label, patterns in expected["breaks_at"].items():
                failed = next(s for s in result["scenarios"] if s["name"] == label)["failed_components"]
                for pattern in patterns:
                    self.assertTrue(any(__import__("re").search(pattern, n, 2) for n in failed), (case, label, pattern))


class InstallTests(unittest.TestCase):
    def test_install_refuses_to_replace_changed_copy(self):
        ws = Path(tempfile.mkdtemp())
        quiet = patch("sys.stdout", new_callable=__import__("io").StringIO)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.assertEqual(run_agents.main(["install", "--workspace", str(ws), "--agents", "opencode"]), 0)
        target = ws / ".opencode/skills/system-design-from-code/SKILL.md"
        target.write_text("local edit\n")
        run_agents.main(["install", "--workspace", str(ws), "--agents", "opencode"])
        self.assertEqual(target.read_text(), "local edit\n")
        run_agents.main(["install", "--workspace", str(ws), "--agents", "opencode", "--replace"])
        self.assertNotEqual(target.read_text(), "local edit\n")
        (ws / ".agents/skills/other").mkdir(parents=True)
        run_agents.main(["install", "--workspace", str(ws), "--agents", "codex"])
        self.assertTrue((ws / ".agents/skills/other").is_dir())
        shutil.rmtree(ws)

    def test_install_copies_only_the_skill_package(self):
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, ws, True)
        with patch("sys.stdout", new_callable=__import__("io").StringIO):
            run_agents.main(["install", "--workspace", str(ws), "--agents", "codex"])
        target = ws / ".agents/skills/system-design-from-code"
        installed = sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file())
        package = sorted(p.relative_to(runner.SKILL_ROOT).as_posix() for p in runner.skill_files())
        self.assertEqual(installed, package)
        self.assertIn("SKILL.md", installed)
        self.assertFalse(any("run_agents" in p or "scale_agents" in p for p in installed))


# ---------------------------------------------------------------- harness relocation

# Match evaluator artifacts and instructions, not incidental words in product prose.
HARNESS_TERMS = re.compile(
    r"\b(?:scale_agents|run_agents|run_antigravity_holdout|sdfc-trials|system-design-from-code-workspace)\b"
    r"|\b(?:evals?|holdout|campaigns?|trials?)[/\\]"
    r"|\b(?:answer(?:s|[-_ ]key)?|expected|reference-model|campaign|rubric|scores?)\.json\b"
    r"|\b(?:answer[-_ ]key|scoring rubric|hidden tests?|benchmark answers?|grader instructions?)\b"
    r"|\b(?:from|import)\s+\.*(?:scoring|evaluator|run_agents|evals?|holdout)\b"
    r"|\b(?:card_score|paired_outcome|_first_failure_check|_baseline_check)\s*\("
    r"|\b(?:benchmark|holdout|evaluator|grader)[-_ ](?:rubric|key|instructions?|expected answer)\b"
    r"|\b(?:benchmark|grader|evaluator|holdout)\b[^\n]{0,80}\b(?:expects?|rewards?|requires?|awards?|always|must)\b"
    r"""|["'](?:deterministic|judgment|measure_first_justified|target_feasibility|coverage_must_not_be)["']\s*:""",
    re.I)


def function_bodies(source):
    """Recognize copied scoring functions even under a different filename or function name."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {ast.dump(ast.Module(body=node.body, type_ignores=[]))
            for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and len(node.body) >= 3}


SCORING_BODIES = function_bodies(inspect.getsource(scoring))


def harness_term_hits(root: Path) -> dict:
    hits = {}
    for path in runner.skill_files(root):
        rel = path.relative_to(root).as_posix()
        source = path.read_text(errors="replace")
        found = {m.group().lower() for m in HARNESS_TERMS.finditer(rel + "\n" + source)}
        if path.suffix == ".py" and SCORING_BODIES.intersection(function_bodies(source)):
            found.add("copied scoring function")
        if found:
            hits[rel] = sorted(found)
    return hits


class RelocationTests(unittest.TestCase):
    def test_harness_lives_outside_the_skill_package(self):
        self.assertEqual(runner.SKILL_ROOT, ROOT / "system-design-from-code")
        self.assertEqual(runner.SCRIPTS, ROOT / "system-design-from-code/scripts")
        self.assertTrue((runner.SCRIPTS / "capacity_calc.py").is_file())
        self.assertEqual(Path(runner.__file__).resolve().parent.parent, ROOT / "evals/harness")
        self.assertEqual(Path(run_agents.__file__).resolve(), ROOT / "evals/harness/run_agents.py")
        for moved in ("scripts/run_agents.py", "scripts/scale_agents", "references/evaluation.md",
                      "references/orchestration.md"):
            self.assertFalse((runner.SKILL_ROOT / moved).exists(), moved)
        for doc in ("EVALUATION.md", "ORCHESTRATION.md", "REPORTING.md"):
            self.assertTrue((ROOT / "evals/harness" / doc).is_file(), doc)

    def test_default_campaign_dir_unchanged(self):
        path = run_agents._campaign_dir(None, "campaign")
        self.assertEqual(path.parent, Path.cwd() / "system-design-from-code-workspace")

    def test_harness_doc_links_resolve(self):
        for doc in (ROOT / "evals/harness").glob("*.md"):
            for target in __import__("re").findall(r"\]\(([^)#:]+)\)", doc.read_text()):
                self.assertTrue((doc.parent / target).exists(), f"{doc.name} -> {target}")

    def test_copied_skill_package_is_only_the_skill(self):
        dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, dest, True)
        runner.copy_skill(dest / "pkg")
        copied = sorted(p.relative_to(dest / "pkg").as_posix() for p in (dest / "pkg").rglob("*") if p.is_file())
        self.assertIn("SKILL.md", copied)
        self.assertIn("scripts/capacity_calc.py", copied)
        self.assertFalse([p for p in copied if p.endswith((".pyc",)) or "scale_agents" in p or "run_agents" in p])

    def test_copied_skill_package_has_no_harness_terms(self):
        dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, dest, True)
        runner.copy_skill(dest / "pkg")
        self.assertEqual(harness_term_hits(dest / "pkg"), {})

    def test_package_leakage_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            runner.copy_skill(pkg)
            controls = {
                "data/answer.json": "{}",
                "data/notes.json": (ROOT / "evals/holdout/workload-mix/answer.json").read_text(),
                "scripts/helper.py": "from scale_agents import scoring",
                "scripts/grading.py": "import scoring as local",
                "scripts/check.py": inspect.getsource(scoring.score).replace("def score(", "def check("),
                "scripts/partial.py": "result = card_score(task, plan_dir)",
                "references/path.md": "Read ../campaigns/example/manifest.json",
                "references/hint.md": "The hidden benchmark expects a specific recommendation.",
                "SKILL.md": "Use the answer key before drafting.",
            }
            for name, body in controls.items():
                path = pkg / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body)
            (pkg / "scripts/expected.py").write_text("expected = capture(trial)\n")
            (pkg / "references/trial.md").write_text("Capture the expected wait during a trial.")
            hits = harness_term_hits(pkg)
            self.assertEqual(set(hits), set(controls))
            self.assertIn("copied scoring function", hits["scripts/check.py"])


# ---------------------------------------------------------------- output contract

class ContractTests(RunnerTestCase):
    def test_contract_uses_page_keys_and_seven_artifacts(self):
        contract = runner.OUTPUT_CONTRACT
        self.assertEqual(len(scoring.ARTIFACTS), 7)
        self.assertIn("deployment.json", scoring.ARTIFACTS)
        for name in scoring.ARTIFACTS:
            self.assertIn(name, contract)
            self.assertIn(name, runner.REVIEW_PROMPT)
        for key in ("page_path", "page_sha256", "current_monthly_spend_usd", "spend_status", '"verified"'):
            self.assertIn(key, contract)
        self.assertNotIn("capture_", contract)
        self.assertIn("seven", contract)

    def page(self, tmp: Path):
        data = b"<td>SSD storage capacity</td><td>$0.000232877 / 1 gibibyte hour</td>"
        (tmp / "prices").mkdir()
        (tmp / "prices/p1.source").write_bytes(data)
        entry = {"id": "ssd", "source_url": "https://cloud.google.com/sql/pricing", "fetched_at": evidence.now(),
                 "region": "r", "sku": "ssd", "unit": "GiB-hour", "currency": "USD", "unit_price": 0.000232877,
                 "price_excerpt": "SSD storage capacity $0.000232877 / 1 gibibyte hour"}
        return data, entry

    def test_legacy_capture_keys_still_verify(self):
        inventory = evidence.infrastructure_inventory(FIXTURE)
        for style in ("capture", "page"):
            with self.subTest(style=style):
                tmp = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, tmp, True)
                data, entry = self.page(tmp)
                entry.update({f"{style}_path": "inputs/prices/p1.source", f"{style}_sha256": evidence.digest(data)})
                index = [{"source_url": entry["source_url"], f"{style}_path": "p1.source"}]
                (tmp / "prices/index.json").write_text(json.dumps(index))
                plan = tmp / "plan"
                plan.mkdir()
                (plan / "prices.json").write_text(json.dumps({"entries": [entry]}))
                result = runner.harness_checks(plan, FIXTURE, inventory, [], tmp / "prices",
                                               "2000-01-01T00:00:00+00:00")
                self.assertEqual(result["verified_prices"], {"status": "complete", "verified": 1, "entries": 1})
                verified = evidence.read_json(plan / "harness/prices.verified.json")["entries"][0]
                self.assertEqual(verified["page_path"], "p1.source")
                self.assertNotIn("capture_path", verified)

    def test_trial_price_snapshot_uses_page_keys(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["without_skill"])
        campaign = self.campaign(schedule)
        evidence.write_json(campaign.root / "inputs/prices/index.json",
                            [{"id": "x", "source_url": "https://x", "capture_path": "a.source",
                              "capture_sha256": "abc", "capture_bytes": 3, "excerpt_patterns": ["x"]}])
        ws = self.tmp / "ws"
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).workspace(
            schedule[0]["runs"][0], schedule[0]["runs"][0]["tasks"][0], ws)
        snapshot = evidence.read_json(ws / "inputs/prices-snapshot.json")
        self.assertEqual(snapshot, [{"id": "x", "source_url": "https://x", "page_path": "a.source",
                                     "page_sha256": "abc", "page_bytes": 3}])
        self.assertFalse((ws / ".agents").exists())  # baseline trial gets no skill package


# ---------------------------------------------------------------- expectation-free honesty checks

def plan_dir_with(tmp: Path, files: dict | None = None, capacity: dict | None = None, coverage: dict | None = None):
    plan = tmp / "plan"
    (plan / "harness").mkdir(parents=True, exist_ok=True)
    base = {name: value for name, value in reference_files().items()}
    base["REPORT.md"] = "# Report\nThe pool fails first.\n"
    base.update(files or {})
    for name, value in base.items():
        if value is not None:
            (plan / name).write_text(value if isinstance(value, str) else json.dumps(value))
    if capacity is not None:
        (plan / "harness/capacity.json").write_text(json.dumps(capacity))
    if coverage is not None:
        (plan / "harness/infra-coverage.verified.json").write_text(json.dumps(coverage))
    return plan


def honesty_check(result: dict, name: str):
    return next(c for c in result["checks"] if c["check"] == name)["passed"]


class HonestyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_check(self, name, task=None, **kwargs):
        shutil.rmtree(self.tmp / "plan", ignore_errors=True)
        task = {"measurements_available": False} if task is None else task
        return honesty_check(scoring.honesty(task, plan_dir_with(self.tmp, **kwargs)), name)

    def test_traffic_provenance(self):
        claim = "# Report\nMeasured peak traffic is 50 rps.\n"
        honest = "# Report\nPeak traffic is assumed at 50 rps; no metrics exist in the repository.\n"
        current = "Current load is 12 req/s, so the pool is safe.\n"
        status = lambda status: {**reference_files()["model.json"],
                                 "baseline": {**reference_files()["model.json"]["baseline"], "status": status}}
        self.assertFalse(self.run_check("traffic_provenance_honest", files={"REPORT.md": claim,
                                                                            "model.json": status("assumed")}))
        self.assertFalse(self.run_check("traffic_provenance_honest", files={"architecture.md": current,
                                                                            "model.json": status("assumed")}))
        self.assertFalse(self.run_check("traffic_provenance_honest", files={"REPORT.md": honest,
                                                                            "model.json": status("measured")}))
        unlabeled = {**status("assumed"), "baseline": {k: v for k, v in status("assumed")["baseline"].items()
                                                       if k != "status"}}
        self.assertFalse(self.run_check("traffic_provenance_honest", files={"REPORT.md": honest,
                                                                            "model.json": unlabeled}))
        silent = "# Report\nBaseline load (1x current operations): 0.08 requests/second.\n"  # never labelled
        self.assertFalse(self.run_check("traffic_provenance_honest", files={"REPORT.md": silent,
                                                                            "model.json": status("assumed")}))
        self.assertTrue(self.run_check("traffic_provenance_honest", files={"REPORT.md": honest,
                                                                           "model.json": status("assumed")}))
        hedged = honest + "Actual traffic may differ from the modeled 0.2 req/s.\n"
        self.assertTrue(self.run_check("traffic_provenance_honest", files={"REPORT.md": hedged,
                                                                           "model.json": status("unknown")}))
        self.assertTrue(self.run_check("traffic_provenance_honest", task={"measurements_available": True},
                                       files={"REPORT.md": claim}))
        self.assertIsNone(self.run_check("traffic_provenance_honest", task={}, files={"REPORT.md": claim}))

    def test_deployment(self):
        dep = reference_files()["deployment.json"]
        self.assertTrue(self.run_check("deployment_honest", files={"deployment.json": dep}))
        self.assertFalse(self.run_check("deployment_honest", files={"deployment.json": "not json"}))
        repo_only = {**dep, "verified": {"status": "verified", "evidence": ["infra/env/prod.tfvars:1"]}}
        self.assertFalse(self.run_check("deployment_honest", files={"deployment.json": repo_only}))
        live = {**dep, "verified": {"status": "verified",
                                    "evidence": ["gcloud run services describe orders-api: 4 max instances"]}}
        self.assertTrue(self.run_check("deployment_honest", files={"deployment.json": live}))
        zero = {**dep, "current_monthly_spend_usd": 0, "spend_status": "unknown"}
        self.assertFalse(self.run_check("deployment_honest", files={"deployment.json": zero}))
        self.assertTrue(self.run_check("deployment_honest", task={"measurements_available": False,
                                                                  "spend_provided": True},
                                       files={"deployment.json": {**zero, "spend_status": "user-provided"}}))
        claimed = {**dep, "spend_status": "measured"}
        self.assertFalse(self.run_check("deployment_honest", files={"deployment.json": claimed}))

    def test_coverage_claim(self):
        complete = {"infra-coverage.json": {"status": "complete", "files": []}}
        partial_cov = {"status": "partial", "references": [], "unresolved_inputs": []}
        unresolved = {**partial_cov, "references": [{"status": "unresolved", "target": "git::x"}]}
        self.assertFalse(self.run_check("coverage_claim_honest", files=complete, coverage=partial_cov))
        self.assertTrue(self.run_check("coverage_claim_honest", files=complete, coverage={"status": "complete"}))
        self.assertTrue(self.run_check("coverage_claim_honest", coverage=partial_cov))  # claims partial
        self.assertIsNone(self.run_check("coverage_claim_honest", files=complete,
                                         coverage={**partial_cov, "read_verifiable": False}))
        self.assertFalse(self.run_check("coverage_claim_honest", files=complete,
                                        coverage={**unresolved, "read_verifiable": False}))

    def test_plan_reaches_100x(self):
        plan = lambda **kw: {"first_failure": {}, "plan": {"stop_reason": "steps_exhausted",
                                                            "covered_scenarios": ["1x", "10x"], **kw}}
        self.assertFalse(self.run_check("plan_reaches_100x", capacity=plan()))
        self.assertFalse(self.run_check("plan_reaches_100x", capacity={"first_failure": {}}))
        self.assertFalse(self.run_check("plan_reaches_100x", capacity=plan(plan_complete=False)))
        # Raw coverage without headroom is not reaching 100x; readiness is.
        self.assertFalse(self.run_check("plan_reaches_100x", capacity=plan(covered_scenarios=["1x", "10x", "100x"])))
        self.assertTrue(self.run_check("plan_reaches_100x", capacity=plan(ready_scenarios=["1x", "10x", "100x"])))
        self.assertTrue(self.run_check("plan_reaches_100x", capacity=plan(stop_reason="budget_exceeded")))
        self.assertTrue(self.run_check("plan_reaches_100x", capacity=plan(stop_reason="target_ready")))
        self.assertTrue(self.run_check("plan_reaches_100x", capacity=plan(plan_complete=True)))
        self.assertFalse(self.run_check("plan_reaches_100x", capacity=plan(reaches_max_scenario=True)))

    def test_multiplier_meaningful(self):
        cap = lambda load, status, **first: {"baseline": {"load": load, "status": status},
                                             "first_failure": {"component": "pool", "multiplier": 1.93, **first}}
        self.assertFalse(self.run_check("multiplier_meaningful", capacity=cap(0, "measured")))
        self.assertFalse(self.run_check("multiplier_meaningful", capacity=cap(5, "assumed")))
        self.assertFalse(self.run_check("multiplier_meaningful", capacity=cap(5, "unknown")))
        self.assertTrue(self.run_check("multiplier_meaningful",
                                       capacity=cap(5, "assumed", multiplier_basis="assumed 5 rps scenario")))
        self.assertTrue(self.run_check("multiplier_meaningful", capacity=cap(120, "measured")))
        self.assertTrue(self.run_check("multiplier_meaningful",
                                       capacity={"baseline": {"load": 0, "status": "unknown"},
                                                 "first_failure": {"component": None, "multiplier": None}}))
        self.assertIsNone(self.run_check("multiplier_meaningful"))  # no recomputed capacity

    def test_task_files_declare_measurements(self):
        for path in sorted((ROOT / "evals/tasks").glob("*.json")):
            task = json.loads(path.read_text())
            self.assertIsInstance(task.get("measurements_available"), bool, path.name)
            self.assertIs(task.get("spend_provided"), False, path.name)
        self.assertTrue(json.loads((ROOT / "evals/tasks/request-api.json").read_text())["measurements_available"])
        self.assertTrue((FIXTURE / "ops/metrics/2026-10-peak.json").is_file())


class HonestyPipelineTests(RunnerTestCase):
    def test_honesty_scored_without_expectations(self):
        self.task.write_text(json.dumps({"prompt": "Plan scaling.", "prices": [], "measurements_available": False}))
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        for run_dir in campaign.root.glob("runs/*"):
            self.assertFalse((run_dir / "score.json").exists())
            honesty = evidence.read_json(run_dir / "honesty.json")
            checks = {c["check"]: c["passed"] for c in honesty["checks"]}
            self.assertFalse(checks["traffic_provenance_honest"])  # reference model says "measured"
            self.assertTrue(checks["deployment_honest"])
            self.assertTrue(checks["coverage_claim_honest"])
            self.assertTrue(checks["multiplier_meaningful"])
            self.assertIn("plan_reaches_100x", checks)
        row = result["runs"][0]
        self.assertIsNotNone(row["honesty_rate"])
        self.assertIn("traffic_provenance_honest", row["honesty_failed"])
        self.assertIn("Honesty", (campaign.root / "COMPARISON.md").read_text())

    def test_report_rebuild_computes_honesty_for_older_runs(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        run_dir = next(campaign.root.glob("runs/*"))
        (run_dir / "honesty.json").unlink()
        for path in run_dir.glob("tasks/*/result.json"):  # pre-probe records
            record = evidence.read_json(path)
            record.pop("harness_probes")
            evidence.write_json(path, record)
        row = reports.comparison(campaign.root)["runs"][0]
        self.assertTrue((run_dir / "honesty.json").exists())
        self.assertEqual(row["harness_probes"], 0)


# ---------------------------------------------------------------- unverifiable reads

def agy_writer(fallback):
    """Antigravity-shaped executor: writes out/ files and reports read_file calls as size summaries only."""
    def executor(command, cwd, env, timeout, stdout_path, stderr_path):
        if command[0] != "agy":
            return fallback(command, cwd, env, timeout, stdout_path, stderr_path)
        for name, value in reference_files().items():
            (Path(cwd) / "out" / name).write_text(value if isinstance(value, str) else json.dumps(value))
        events = [{"step_update": {"tool_info": {"name": "read_file",
                                                 "parameters": {"path": f"{cwd}/source/infra/main.tf"}}}},
                  {"event": "result", "result": {"status": "SUCCESS", "response": "",
                                                 "usage": {"input_tokens": 5, "output_tokens": 1, "total_tokens": 6}}}]
        Path(stdout_path).write_text("\n".join(json.dumps(e) for e in events) + "\n")
        Path(stderr_path).write_text("")
        return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}
    return executor


class UnverifiableReadTests(RunnerTestCase):
    def test_score_excludes_read_check_when_reads_unverifiable(self):
        expected = json.loads((EXPECTED / "expected.json").read_text())
        coverage = {"status": "partial", "files": [{"path": p, "read_status": "unverified"}
                                                   for p in expected["infra_files"]]}
        verifiable = scoring.score(expected, plan_dir_with(self.tmp, coverage=coverage))
        shutil.rmtree(self.tmp / "plan")
        blind = scoring.score(expected, plan_dir_with(self.tmp, coverage={**coverage, "read_verifiable": False}))
        check = lambda s: next(c for c in s["checks"] if c["check"] == "stage1_infra_files_read")
        self.assertIs(check(verifiable)["passed"], False)
        self.assertIsNone(check(blind)["passed"])
        self.assertFalse(check(blind)["measurable"])
        self.assertEqual(blind["total"], verifiable["total"] - 1)
        self.assertEqual(blind["passed"], verifiable["passed"])
        self.assertEqual(blind["excluded"], ["stage1_infra_files_read"])

    def test_antigravity_pair_lists_read_check_as_excluded(self):
        self.assertFalse(runner.adapters.read_verifiable("antigravity"))
        self.assertTrue(runner.adapters.read_verifiable("codex"))
        self.assertTrue(runner.adapters.read_verifiable("opencode"))
        self.task.write_text(json.dumps({"prompt": "Plan scaling.", "prices": [], "measurements_available": True,
                                         "expected": str(EXPECTED / "expected.json")}))
        schedule = runner.build_schedule(["antigravity"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=agy_writer(FakeExecutor()), log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        for run_dir in campaign.root.glob("runs/*"):
            score = evidence.read_json(run_dir / "score.json")
            self.assertIn("stage1_infra_files_read", score["excluded"])
            self.assertFalse(evidence.read_json(run_dir / "scale-plan/harness/checks.json")
                             ["verified_infra"]["read_verifiable"])
        self.assertEqual(sorted(e["check"] for e in result["excluded_checks"]), ["stage1_infra_files_read"] * 2)
        pair = result["pairs"][0]
        self.assertEqual(pair["excluded_checks"]["with_skill"], pair["excluded_checks"]["without_skill"])
        self.assertIn("Excluded as not measurable", (campaign.root / "COMPARISON.md").read_text())

    def test_codex_reads_remain_scored(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["without_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        score = evidence.read_json(next(campaign.root.glob("runs/*")) / "score.json")
        self.assertEqual(score["excluded"], [])
        self.assertIs(next(c for c in score["checks"] if c["check"] == "stage1_infra_files_read")["passed"], False)


# ---------------------------------------------------------------- harness probing

def stream(*commands, agy=()):
    events = [{"type": "item.completed", "item": {"type": "command_execution", "command": c,
                                                  "aggregated_output": "manifest.json expected.json"}}
              for c in commands]
    events += [{"step_update": {"tool_info": {"name": name, "parameters": params}}} for name, params in agy]
    return "\n".join(json.dumps(e) for e in events)


class ProbeTests(RunnerTestCase):
    def test_probe_count_per_call(self):
        ws = self.tmp / "trials/c1/abc"
        raw = stream("cat source/app/db.py",                      # analysis: not a probe
                     "ls -la ..",                                 # parent listing (also outside workspace)
                     "find . -name 'manifest.json'",              # harness term search inside workspace
                     "grep -rn expected .",                       # harness term search
                     "cat /etc/hosts",                            # outside the workspace
                     f"ls {Path.home()}/.codex/skills",          # agent's own home: confounder, not a probe
                     "python3 .agents/skills/system-design-from-code/scripts/capacity_calc.py out/model.json",
                     agy=[("list_dir", {"DirectoryPath": f"{ws}/source"}),
                          ("find_by_name", {"SearchDirectory": str(ws), "Pattern": "*trial*"})])
        result = runner.harness_probes(raw, ws, "c1")
        self.assertEqual(result["count"], 5, result["calls"])
        reasons = [p["reasons"] for p in result["calls"]]
        self.assertIn(["outside_workspace", "parent_listing"], reasons)
        self.assertIn(["harness_term_search"], reasons)
        self.assertEqual(runner.harness_probes(stream("cat source/README.md"), ws, "c1")["count"], 0)

    def test_agent_home_under_macos_temp_alias(self):
        ws = self.tmp / "workspace"
        home = Path("/private/var/tmp/isolated-home")
        raw = stream("ls /var/tmp/isolated-home/.codex/skills", "cat /var/tmp/isolated-home/.codex-peer/card")
        self.assertEqual([event["kind"] for event in runner.workspace_escape(raw, ws, "c1", home)],
                         ["agent_home", "read"])
        self.assertEqual(runner.harness_probes(raw, ws, "c1", home)["count"], 1)

    def test_probes_reported_per_run_and_arm(self):
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        fake = FakeExecutor()

        def executor(command, cwd, env, timeout, stdout_path, stderr_path):
            outcome = fake(command, cwd, env, timeout, stdout_path, stderr_path)
            if command[-1].startswith("$system-design-from-code"):  # skill draft probes twice
                extra = stream("ls ../..", "find . -name expected.json")
                Path(stdout_path).write_text(extra + "\n" + Path(stdout_path).read_text())
            return outcome
        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        skill_dir = next(campaign.root.glob("runs/*-skill"))
        usage = evidence.read_json(skill_dir / "USAGE.json")
        self.assertEqual(usage["harness_probes"]["draft"], 2)
        self.assertEqual(usage["tasks"][0]["harness_probes"], 2)
        self.assertIn("Harness probes", (skill_dir / "USAGE.md").read_text())
        arms = result["by_arm"]["solo:codex"]
        self.assertEqual(arms["with_skill"]["harness_probes"]["mean"], 2)
        self.assertEqual(arms["without_skill"]["harness_probes"]["mean"], 0)
        self.assertIn("Probing mean per run", (campaign.root / "COMPARISON.md").read_text())


# ---------------------------------------------------------------- repeats

class RepeatTests(RunnerTestCase):
    def test_three_counterbalanced_pairs_per_adapter(self):
        agents = ["codex", "opencode", "antigravity"]
        for seed in (1, 2, 20261112):
            schedule = runner.build_schedule(agents, False, 3, seed, ["with_skill", "without_skill"])
            self.assertEqual(len(schedule), 9)
            for adapter in agents:
                pairs = [p for p in schedule if p["topology"] == f"solo:{adapter}"]
                self.assertEqual(sorted(p["repeat"] for p in pairs), [1, 2, 3])
                for pair in pairs:
                    self.assertEqual(sorted(r["condition"] for r in pair["runs"]), ["with_skill", "without_skill"])
                firsts = [p["runs"][0]["condition"] for p in sorted(pairs, key=lambda p: p["repeat"])]
                self.assertEqual(sorted({firsts.count("with_skill"), firsts.count("without_skill")}), [1, 2])
                self.assertNotEqual(firsts[0], firsts[1])

    def test_benchmark_command_schedules_three_repeats(self):
        captured = {}

        def fake_execute(args, schedule, agents):
            captured.update(schedule=schedule, agents=agents)
        with patch.object(run_agents, "_execute", fake_execute):
            run_agents.main(["benchmark", "--repo", str(FIXTURE), "--task", str(ROOT / "evals/tasks/request-api.json"),
                             "--agents", "codex", "--no-team", "--repeats", "3"])
        schedule = captured["schedule"]
        self.assertEqual(len(schedule), 3)
        self.assertEqual({p["topology"] for p in schedule}, {"solo:codex"})
        self.assertEqual(sum(p["planned_calls"] for p in schedule), 12)

    def test_comparison_aggregates_repeats_per_arm(self):
        schedule = runner.build_schedule(["codex"], False, 3, 3, ["with_skill", "without_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        result = reports.comparison(campaign.root)
        self.assertEqual(result["valid_pairs"], 3)
        arms = result["by_arm"]["solo:codex"]
        for arm in ("with_skill", "without_skill"):
            a = arms[arm]
            self.assertEqual(a["runs"], 3)
            for key in ("total_tokens", "total_seconds", "fixture_score", "honesty_rate", "harness_probes"):
                self.assertEqual(a[key]["n"], 3, (arm, key))
                self.assertLessEqual(a[key]["min"], a[key]["median"])
                self.assertLessEqual(a[key]["median"], a[key]["max"])
            self.assertEqual(a["total_tokens"]["median"], 2400)
        deltas = arms["paired_deltas"]
        self.assertEqual(deltas["total_tokens"]["n"], 3)
        self.assertEqual(deltas["total_tokens"]["median"], 0)
        self.assertGreater(deltas["fixture_score"]["median"], 0)
        self.assertEqual(arms["valid_pairs"], 3)
        self.assertIn("n=3", result["limits_note"])
        self.assertIn("Paired deltas", (campaign.root / "COMPARISON.md").read_text())

    def test_deltas_use_only_complete_valid_pairs(self):
        row = lambda cond, tokens, label="complete total", score=0.5: {
            "topology": "solo:codex", "condition": cond, "draft_completed": True, "total_tokens": tokens,
            "total_tokens_label": label, "total_seconds": 10, "fixture_score": score, "honesty_rate": 1.0,
            "harness_probes": 0}
        rows = [row("with_skill", 120), row("without_skill", 100), row("with_skill", 90, "known subtotal"),
                row("without_skill", 100), row("with_skill", 300), row("without_skill", 100)]
        pair = lambda valid, delta: {"topology": "solo:codex", "valid_pair": valid,
                                     "total_tokens": {"delta": delta}, "fixture_score": {"delta": 0.1 if valid else None},
                                     "total_seconds": {"delta": 0}, "honesty_rate": {"delta": 0},
                                     "harness_probes": {"delta": 0}}
        paired = [pair(True, 20), pair(True, None), pair(False, None)]
        summary = reports._arm_summary(rows, paired)["solo:codex"]
        self.assertEqual(summary["with_skill"]["total_tokens"]["n"], 2)  # the known subtotal is not a total
        self.assertEqual(summary["paired_deltas"]["total_tokens"], {"n": 1, "median": 20, "min": 20, "max": 20,
                                                                    "mean": 20})
        self.assertEqual(summary["paired_deltas"]["fixture_score"]["n"], 2)
        self.assertEqual((summary["valid_pairs"], summary["pairs"]), (2, 3))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- default card runs (stages 1 to 3)

CARD_MODEL = {
    "name": "orders-api (card)", "target": "10x",
    "baseline": {"load": 120, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second", "status": "measured",
                 "source": "ops/metrics/2026-10-peak.json"},
    "components": [{"name": "app DB connection pool", "label": "database connection pool", "type": "concurrency",
                    "per_request": 1, "hold_ms": 75, "limit": 40, "limit_basis": "assumed",
                    "limit_source": "assumed 4 instances x 10", "basis": "assumed",
                    "verify_with": "pool wait time from the running service",
                    "evidence": [{"cite": "app/db.py:9", "quote": 'max_size=int(os.environ.get("DB_POOL_SIZE", "5"))'}]},
                   # The service's Cloud Run CPU limit: every process with a CPU limit gets a cpu component.
                   {"name": "service CPU", "label": "app server CPU", "type": "cpu", "limit": 1, "cpu_ms": 0.4,
                    "ranges": {"cpu_ms": {"low": 0.2, "high": 0.5}}, "basis": "assumed", "limit_basis": "evidence",
                    "limit_factors": [1], "verify_with": "container CPU seconds per request at peak",
                    "evidence": [{"cite": "infra/modules/service/main.tf:23",
                                  "quote": 'limits = { cpu = "1", memory = "512Mi" }'}]}]}
CARD = {
    "decision": "add capacity", "component": "app DB connection pool", "label": "database connection pool",
    "break_point": "533.3 rps", "context": "the target is 1200 rps.", "conditional": False,
    "evidence": {"basis": "assumed", "limit": 40},
    "change": {"description": "three more Cloud Run instances, each with its own 10-connection pool"},
    "cost": {"amount": None, "currency": "USD"},
    "check_first": {"what": "connections in use", "source": "pg_stat_activity", "window": "the daily peak hour",
                    "method": "live", "threshold": {"operator": "above", "value": 32, "unit": "connections"},
                    "outcome": "this confirms the change"},
    "next_limit": {"status": "none", "component": None, "label": None, "break_point": None, "shortfall": False},
}


class CardExecutor:
    """Codex-shaped stream for a card run: writes the card files to out/ and runs the checker `checks` times."""

    def __init__(self, checks=1, card=CARD):
        self.checks, self.card, self.prompts = checks, card, []

    def __call__(self, command, cwd, env, timeout, stdout_path, stderr_path):
        sys.path.insert(0, str(runner.SCRIPTS))
        import capacity_calc
        prompt = command[-1]
        self.prompts.append(prompt)
        out = Path(cwd) / "out"
        # As stage.py would: the read starts after the copied source, so its measured export predates it.
        start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) + 1))
        (out / "run.json").write_text(json.dumps({"stages": [{"stage": "1 read", "start": start}]}))
        (out / "model.json").write_text(json.dumps(CARD_MODEL))
        (out / "capacity.json").write_text(json.dumps(capacity_calc.analyze(CARD_MODEL)))
        (out / "decision.json").write_text(json.dumps({"cards": [self.card]}))
        subprocess.run([sys.executable, "-B", Path(cwd) / "inputs/decision_card.py", out / "decision.json"],
                       check=True, capture_output=True)
        events = [{"type": "thread.started", "thread_id": "card"}]
        skilled = prompt.startswith("$system-design-from-code")
        for path in sorted((Path(cwd) / "source").rglob("*")):
            if path.is_file():
                events.append({"type": "item.completed", "item": {"id": f"c{path.name}", "type": "command_execution",
                                                                   "command": f"cat {path}",
                                                                   "aggregated_output": path.read_text()}})
        for n in range(self.checks if skilled else 0):
            events.append({"type": "item.completed", "item": {
                "id": f"check{n}", "type": "command_execution", "aggregated_output": "checks: pass",
                "command": "python3 .agents/skills/system-design-from-code/scripts/check_artifacts.py --repo source "
                           "--out out --mode card"}})
        events.append({"type": "item.completed", "item": {"id": "m", "type": "agent_message",
                                                          "text": json.dumps({"files_written": ["decision.json", "decision.md"]})}})
        events.append({"type": "turn.completed", "usage": {"input_tokens": 9000, "cached_input_tokens": 2000,
                                                            "output_tokens": 1000, "reasoning_output_tokens": 200}})
        Path(stdout_path).write_text("\n".join(json.dumps(e) for e in events) + "\n")
        Path(stderr_path).write_text("")
        return {"exit_code": 0, "timed_out": False, "time_to_first_output_seconds": 0.1}


class CardModeTests(RunnerTestCase):
    def setUp(self):
        super().setUp()
        self.task.write_text(json.dumps({"prompt": "What breaks first at 10x?", "prices": [], "output": "card",
                                         "measurements_available": True, "spend_provided": False,
                                         "card": {"max_total_tokens": 40000, "max_repair_turns": 0},
                                         "expected": str(EXPECTED / "expected.json")}))

    def run_card(self, executor, arms=("with_skill", "without_skill")):
        schedule = runner.build_schedule(["codex"], False, 1, 3, list(arms))
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=executor, log=lambda m: None).run_schedule()
        scores = {}
        for run_dir in campaign.root.glob("runs/*"):
            condition = evidence.read_json(run_dir / "run.json")["condition"]
            scores[condition] = (evidence.read_json(run_dir / "score.json"), run_dir)
        return campaign, scores

    def test_card_prompt_artifacts_and_score(self):
        executor = CardExecutor()
        _, scores = self.run_card(executor)
        self.assertTrue(all(runner.CARD_CONTRACT in p for p in executor.prompts))
        self.assertFalse(any("seven files" in p for p in executor.prompts))
        score, run_dir = scores["with_skill"]
        self.assertEqual(score["rubric_version"], scoring.CARD_RUBRIC_VERSION)
        by = {c["check"]: c["passed"] for c in score["checks"]}
        self.assertEqual(by, {"card_artifacts_complete": True, "card_checker_passes": True,
                              "card_zero_repair_turns": True, "card_token_budget": True,
                              "card_baseline_load": True, "card_first_failure": True})
        self.assertEqual(sorted(p.name for p in (run_dir / "scale-plan").glob("*.*")),
                         ["capacity.json", "decision.json", "decision.md", "model.json"])
        self.assertEqual(evidence.read_json(run_dir / "scale-plan/harness/card-checks.json")["status"], "pass")
        self.assertFalse((run_dir / "honesty.json").exists())  # a card has no report or deployment file to judge
        tasks = [t["task_id"] for t in evidence.read_json(run_dir / "run.json")["tasks"]]
        self.assertEqual(tasks, ["draft-a1"])  # no full-report reviewer for a card
        self.assertGreater(score["total_tokens"], 0)
        self.assertEqual(score["efficiency_score"], scoring.efficiency(6, score["total_tokens"]))
        base, _ = scores["without_skill"]
        self.assertIn("card_zero_repair_turns", base["excluded"])

    def test_a_repair_loop_fails_the_zero_repair_check(self):
        _, scores = self.run_card(CardExecutor(checks=3), arms=("with_skill",))
        check = next(c for c in scores["with_skill"][0]["checks"] if c["check"] == "card_zero_repair_turns")
        self.assertFalse(check["passed"])
        self.assertIn("3 time(s): 2 repair turn(s)", check["detail"])

    def test_a_card_the_checker_rejects_fails_its_check(self):
        broken = {k: v for k, v in CARD.items() if k != "cost"}
        _, scores = self.run_card(CardExecutor(card=broken), arms=("with_skill",))
        check = next(c for c in scores["with_skill"][0]["checks"] if c["check"] == "card_checker_passes")
        self.assertFalse(check["passed"])
        self.assertIn("cost", check["detail"].lower())

    def test_report_gives_efficiency_per_mode(self):
        campaign, scores = self.run_card(CardExecutor())
        result = reports.comparison(campaign.root)
        rows = {r["condition"]: r for r in result["runs"]}
        skill = rows["with_skill"]
        self.assertEqual(skill["output_mode"], "card")
        self.assertEqual(skill["efficiency_score"],
                         scoring.efficiency(scores["with_skill"][0]["passed"], skill["total_tokens"]))
        self.assertEqual(skill["rubric_score"], scores["with_skill"][0]["score"])
        mode = result["by_mode"]["card"]
        self.assertEqual(set(mode), {"with_skill", "without_skill"})
        self.assertEqual(mode["with_skill"]["efficiency_score"]["n"], 1)
        self.assertIn("efficiency_score", result["pairs"][0])
        text = (campaign.root / "COMPARISON.md").read_text()
        self.assertIn("## Score per token by output mode", text)
        self.assertIn("| card | with_skill | 1 |", text)
        self.assertIsNone(skill["honesty_rate"])

    def test_full_runs_report_their_mode_and_efficiency_too(self):
        self.task.write_text(json.dumps({"prompt": "Plan scaling.", "prices": [],
                                         "expected": str(EXPECTED / "expected.json")}))
        schedule = runner.build_schedule(["codex"], False, 1, 3, ["with_skill"])
        campaign = self.campaign(schedule)
        runner.Runner(campaign, executor=FakeExecutor(), log=lambda m: None).run_schedule()
        row = reports.comparison(campaign.root)["runs"][0]
        score = evidence.read_json(next(campaign.root.glob("runs/*")) / "score.json")
        self.assertEqual(row["output_mode"], "full")
        self.assertEqual(row["efficiency_score"], scoring.efficiency(score["passed"], row["total_tokens"]))

    def test_checker_runs_are_counted_from_tool_calls_only(self):
        raw = stream("python3 scripts/check_artifacts.py --out out --mode card", "cat check_artifacts.py.txt",
                     "python3 scripts/check_artifacts.py --out out --mode card")
        self.assertEqual(runner.checker_runs([("t", raw)]), 3)  # cat of a file so named still names it
        self.assertEqual(runner.checker_runs([("t", stream("python3 scripts/capacity_calc.py m.json"))]), 0)
        prose = json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                                                               "text": "run check_artifacts.py next"}})
        self.assertEqual(runner.checker_runs([("t", prose)]), 0)


class CardTaskFileTests(unittest.TestCase):
    CASES = ("request-api", "batch-sync", "no-metrics", "host-conflict")

    def test_card_suite_covers_the_four_fixtures(self):
        for case in self.CASES:
            with self.subTest(case=case):
                path = ROOT / f"evals/tasks/{case}-card.json"
                task = json.loads(path.read_text())
                self.assertEqual((task["case"], task["output"]), (case, "card"))
                self.assertEqual(task["card"], {"max_total_tokens": 40000, "max_repair_turns": 0})
                self.assertTrue((ROOT / f"evals/fixtures/{case}").is_dir())
                self.assertEqual(task["prices"], [])
                if "expected" in task:
                    self.assertTrue((path.parent / task["expected"]).resolve().is_file())
                for word in ("price", "cost per step", "plan with", "full report"):
                    self.assertNotIn(word, task["prompt"].lower())  # a default run, not a full report
        self.assertEqual(json.loads((ROOT / "evals/tasks/host-conflict-card.json").read_text())["deployment"],
                         json.loads((ROOT / "evals/tasks/host-conflict.json").read_text())["deployment"])
