"""Developer verification of the agent's card workflow on synthetic observations."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support
import capacity_calc
import check_artifacts


PEAK = dict(endpoint="POST /orders", component="receipt workers",
            window="2026-12-01T16:00:00Z/2026-12-01T17:00:00Z", requests=72000,
            successful_requests=72000, jobs_enqueued=18000, mean_request_worker_occupancy_ms=6,
            mean_receipt_task_execution_ms=250, retries=0)


class InterventionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.out = self.root / "repo", self.root / "run"
        shutil.copytree(support.FIXTURES / "django_celery/repo", self.repo)
        (self.repo / "ops").mkdir()
        path = "ops/orders-peak.json"
        (self.repo / path).write_text(json.dumps(PEAK))

        def component(name, label, limit, lines):
            evidence = [dict(cite=f"{file}:{i}", quote=(self.repo / file).read_text().splitlines()[i-1].strip())
                        for file, i in lines]
            return dict(name=name, label=label, limit=limit, limit_factors=[limit],
                        type="concurrency", basis="measured", evidence=evidence)

        self.web = component("web", "web worker pool", 3, [("gunicorn.conf.py", 2), ("docker-compose.yml", 4),
                                                           ("orders/views.py", 8)])
        self.receipts = component(PEAK["component"], "receipt queue", 8, [
            ("shop/settings.py", 13), ("docker-compose.yml", 7), ("shop/celery.py", 4),
            ("orders/views.py", 9), ("orders/views.py", 10), ("orders/tasks.py", 9)])
        self.jobs = dict(value=PEAK["jobs_enqueued"] / PEAK["successful_requests"], basis="measured", source=path)
        self.use = dict(hold_ms=PEAK["mean_receipt_task_execution_ms"], jobs_per_success=self.jobs)
        self.model = dict(name="orders", target="10x", baseline=dict(load=20, load_unit="rps",
                          status="user-provided", source="user: 20 successful orders/s on one Compose deployment"),
                          proposal_answer="No. Doubling Gunicorn from 3 to 6 leaves receipt capacity unchanged. "
                                          "Revisit if web dispatch queues.",
                          components=[self.web, self.receipts],
                          inputs=[dict(name="mean worker durations", status="measured", source=path)],
                          endpoints=[dict(name=PEAK["endpoint"], share=1, success_rate=1,
                                          components={"web": dict(hold_ms=PEAK["mean_request_worker_occupancy_ms"]),
                                                      PEAK["component"]: self.use})])

    def cli(self, stage, ok=True):
        args = ["check_artifacts.py", "--mode", "card"] if stage == "check" else ["card_run.py", stage]
        args[0] = support.SCRIPTS / args[0]
        p = subprocess.run([sys.executable, "-B", *args, "--repo", self.repo, "--out", self.out],
                           cwd=self.root, text=True, capture_output=True, timeout=20)
        self.assertEqual(p.returncode, 0 if ok else 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return p.stdout + p.stderr

    def draft(self):
        self.cli("start")
        self.cli("traffic")
        coverage = self.out / "infra-coverage.json"
        doc = json.loads(coverage.read_text())
        for entry in doc["files"]:
            (self.repo / entry["path"]).read_text()
            entry["read_status"] = "complete"
        coverage.write_text(json.dumps(doc))
        (self.out / "model.json").write_text(json.dumps(self.model))
        self.cli("draft")
        return json.loads((self.out / "decision.draft.json").read_text())["cards"][0]

    def finish(self, card, ok=True):
        (self.out / "decision.json").write_text(json.dumps({"cards": [card]}))
        return self.cli("finish", ok)

    def test_queue_and_misleading_fix(self):
        card = self.draft()
        self.assertEqual((card["decision"], card["component"], card["break_point"]),
                         ("measure first", "receipt workers", "128 rps"))
        self.assertIsNone(card["cost"]["amount"])
        self.assertIsNone(card["change"])
        self.assertEqual(card["next_limit"]["status"], "unknown")
        self.assertEqual(card["queue"], dict(arrivals=50, service=32, growth=18, saturation_ms=160, headroom_ms=112, slots=18))
        self.assertEqual(card["check_first"]["threshold"], dict(operator="below", value=112, unit="ms/job"))
        text = self.finish(card)
        for part in ("50 jobs/s", "Backlog grows by 18 jobs/s", "Below 112 ms/job", "18 slots"):
            self.assertIn(part, text)
        self.cli("check")
        self.assertIn("Gunicorn", json.loads((self.out / "model.json").read_text())["proposal_answer"])
        self.assertNotIn(self.model["proposal_answer"], text)
        self.assertFalse((self.out / "next.json").exists())
        wrong = dict(card, decision="change a setting",
                     change=dict(setting="workers", old=3, new=6, path="gunicorn.conf.py:2"))
        self.assertIn("measure first", self.finish(wrong, False))
        wrong = dict(card, decision="change the code",
                     change=dict(path="orders/tasks.py:9", description="make receipt processing faster"))
        self.assertIn("measure first", self.finish(wrong, False))
        for field, value in [("operator", "at most"), ("value", 160)]:
            wrong = copy.deepcopy(card)
            wrong["check_first"]["threshold"][field] = value
            self.assertIn("threshold", self.finish(wrong, False))
        self.assertIn("queue balance", self.finish(dict(card, queue=dict(card["queue"], growth=0)), False))
        self.assertIn("unknown cost", self.finish(dict(card, cost=dict(amount=0, currency="USD")), False))
        self.assertIn("unknown cost", self.finish(dict(card, next_limit=check_artifacts.next_limit("none")), False))
        self.plan(100)
        self.assertIn("no next.json", self.finish(card, False))

    def test_scenarios_and_strict_headroom(self):
        for workers in (3, 6):
            self.web.update(limit=workers, limit_factors=[workers])
            for ms, status, ready in [(250, "fail", False), (160, "fail", False), (112, "warn", False),
                                      (111.99, "ok", True), (100, "ok", True)]:
                self.use["hold_ms"] = ms
                result = capacity_calc.analyze(copy.deepcopy(self.model))
                web, queue = result["target"]["components"]
                self.assertAlmostEqual(web["demand"], 1.2)
                self.assertEqual((queue["status"], result["target_ready"]), (status, ready))
                self.assertAlmostEqual(queue["demand"], 50 * ms / 1000)
                if ms == 250:
                    self.assertEqual(queue["break_arrival_rate"], 128)
                if ms == 100:
                    self.assertEqual(queue["break_arrival_rate"], 320)

    def test_shared_queue_weights_duration_by_successful_job_count(self):
        def producer(route, share, success, jobs, ms):
            fanout = dict(value=jobs, basis="measured", source="synthetic queue counters")
            return dict(name=route, share=share, success_rate=success, components={
                "web": dict(hold_ms=6), "receipt workers": dict(hold_ms=ms, jobs_per_success=fanout)})

        self.model["endpoints"] = [producer("POST /orders", 0.6, 0.75, 1, 40),
                                   producer("POST /bulk", 0.4, 0.5, 2, 80)]
        for workers in (3, 6):
            self.web.update(limit=workers, limit_factors=[workers])
            _, queue = capacity_calc.analyze(self.model)["target"]["components"]
            # 90 jobs/s at 40 ms and 80 jobs/s at 80 ms occupy ten slots.
            self.assertAlmostEqual(queue["demand"], 10)
            balance = queue["queue_balance"]
            self.assertEqual(balance["slots"], 15)
            for key, value in (("arrivals", 170), ("service", 136), ("growth", 34)):
                self.assertAlmostEqual(balance[key], value)

    def test_dispatch_evidence_supports_capacity_even_for_one_route(self):
        # Isolate the request-serving tier. Its single producer is not evidence of wasted work.
        self.model.update(target=20, components=[self.web])
        del self.model["endpoints"][0]["components"]["receipt workers"]
        del self.model["proposal_answer"]
        sample = dict(window=PEAK["window"], workers=3, rps=400, mean_worker_ms=6, dispatch_queue_ms=4,
                      downstream_queue_ms=0, cpu_utilization=.35, database_utilization=.4)
        (self.repo / "ops/dispatch.json").write_text(json.dumps(sample))
        self.web["worker_dispatch"] = dict(cite="ops/dispatch.json:1", quote=json.dumps(sample))
        card = self.draft()
        self.assertEqual((card["decision"], card["change"]["new"]), ("change a setting", 4))
        step = dict(title="trial four request workers", changes={"web": dict(limit=4)},
                    monthly_cost_delta=None, cost_status="unknown")
        (self.out / "next.json").write_text(json.dumps({"steps": [step]}))
        self.assertIn("666.7 rps", self.finish(card))
        self.cli("check")

    def test_fanout_sensitivity_never_invents_removable_work(self):
        self.jobs.clear()
        self.jobs.update(value=.25, basis="assumed", range=dict(low=.2, high=.4))
        result = capacity_calc.analyze(copy.deepcopy(self.model))
        self.assertEqual({case["action"] for case in result["robustness"]["cases"]}, {"measure first"})
        self.jobs["range"]["low"] = .05
        result = capacity_calc.analyze(copy.deepcopy(self.model))
        self.assertEqual(result["robustness"]["deciding_input"]["outcome"], {"action": "keep"})
        self.jobs["value"] = .05
        card = self.draft()
        self.assertEqual(card["check_first"]["outcome"]["action"], "measure first")
        card["check_first"].update(source="enqueue counts and access logs", window="peak hour")
        self.assertIn("removable work", self.finish(card))

    def plan(self, ms):
        step = dict(title="remove redundant rendering", changes={"receipt workers": dict(hold_ms=ms)},
                    monthly_cost_delta=None, cost_status="unknown")
        (self.out / "next.json").write_text(json.dumps({"steps": [step]}))

    def evidence(self):
        path = self.repo / "orders/tasks.py"
        path.write_text(path.read_text().replace("    render_and_send(", "    render_preview(order_id)  # unused preview\n    render_and_send("))
        self.receipts["evidence"][-1]["cite"] = "orders/tasks.py:10"
        proof = dict(cite="orders/tasks.py:9", quote="render_preview(order_id)  # unused preview",
                     endpoint=PEAK["endpoint"], description="remove the unused receipt preview")
        self.receipts["avoidable_work"] = proof
        return proof

    def test_source_supports_change_but_no_numeric_gain(self):
        self.evidence()
        card = self.draft()
        self.assertIn("remove the unused receipt preview", self.finish(card))
        self.plan(100)
        self.assertIn("measured avoidable_work comparison", self.finish(card, False))

    def test_measured_intervention_and_projection_replay(self):
        proof = self.evidence()
        record = dict(endpoint=PEAK["endpoint"], component=PEAK["component"], change=proof["description"],
                      window="2026-12-02T16:00:00Z/PT1H", before_ms=250, after_ms=100)
        path = self.repo / "ops/comparison.json"
        path.write_text(json.dumps(record))
        proof["comparison"] = dict(cite="ops/comparison.json:1", quote=path.read_text())
        card = self.draft()
        self.assertEqual(card["decision"], "change the code")
        self.plan(100)
        rendered = self.finish(card)
        self.assertIn("320 rps", rendered)
        self.assertIn("250 → 100 ms/job", rendered)
        self.cli("check")
        support.edit_json(self.out / "decision.json", lambda d: d["cards"][0]["next_limit"].update(break_point="800 rps"))
        self.assertIn("next limit differs", self.cli("check", False))
        self.plan(75)
        self.assertIn("only the measured change", self.finish(card, False))
        self.plan(100)
        self.finish(card)
        path.write_text(json.dumps(dict(record, after_ms=75)))
        self.assertIn("quote is not in", self.cli("check", False))
