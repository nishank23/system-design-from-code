"""Runner, scoring and report regressions with a fake executor. No model calls."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "system-design-from-code/scripts"))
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
    if model_override:
        model = model_override(model)
    plan = {"baseline_monthly_cost_usd": None, "steps": [
        {"title": "Commit the order before calling the payment provider (shorter DB connection hold)",
         "changes": {"app DB connection pool": {"hold_ms": 25}, "Cloud SQL max_connections": {"hold_ms": 25}},
         "monthly_cost_delta_usd": 0}]}
    return {"architecture.md": "# Architecture\n", "REPORT.md": "# Report\n", "model.json": model, "plan.json": plan,
            "prices.json": {"entries": []},
            "infra-coverage.json": {"status": "partial", "files": [], "external_references": ["edge module"]}}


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
        prices = {"entries": [{"id": "ssd", "source_url": "https://x", "fetched_at": evidence.now(), "region": "r",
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


if __name__ == "__main__":
    unittest.main()
