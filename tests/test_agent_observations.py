"""Developer verification. Replay raw inputs through the public agent commands."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class AgentObservations(unittest.TestCase):
    exports = ["--metrics", "metrics/requests.csv", "--route-peak", "metrics/route_peak.json"]
    mix = {"GET /catalog/search": .1, "GET /orders/{id}": .8, "POST /orders": .1}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "source"
        shutil.copytree(support.FIXTURES / "measured_routes/repo", self.repo)

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, "-B", support.SCRIPTS / args[0], *args[1:]], cwd=self.root,
                           stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
        result = p.stdout + p.stderr
        self.assertNotIn("Traceback", result)
        self.assertEqual(p.returncode == 0, ok, result)
        return result

    def stage(self, stage, *args, ok=True):
        cmd = ["check_artifacts.py", "--mode", "card"] if stage == "check" else ["card_run.py", stage]
        return self.cli(*cmd, "--repo", self.repo, "--out", self.out, *args, ok=ok)

    def turn(self, name, *args, service="catalog", env="prod", workload="shop-api", ok=True):
        self.out = self.repo / ".scale-plan" / name
        self.stage("start")
        result = self.stage("traffic", "--service", service, "--environment", env,
                            "--workload", workload, *args, ok=ok)
        if not ok:
            return result
        self.stage("draft")
        result += self.stage("finish")
        self.stage("check")
        return result

    def read(self, file):
        return json.loads((self.out / (file + ".json")).read_text())

    def test_followup_uses_matching_card_and_preserves_exports(self):
        snapshots = lambda: {p: hashlib.sha256(p.read_bytes()).digest() for p in self.repo.rglob("*")
                             if p.is_file() and ".scale-plan" not in p.parts}
        before = snapshots()
        self.turn("01", "--target", "10x", "--handler", "app/routes.py:15", "--proposal", "shorten search checkouts")
        first = self.out
        self.assertIsNone(self.read("capacity")["target_ready"])
        self.assertNotIn("previous", self.read("model")["conversation"])
        self.turn("02", "--handler", "app/routes.py:15", service="another")
        other = self.out
        self.assertNotIn("previous", self.read("model")["conversation"])
        self.turn("03", "--handler", "app/routes.py:15", env="staging")
        text = self.turn("04", *self.exports)
        measured = self.out
        model = self.read("model")
        self.assertEqual(model["conversation"]["previous"]["run"], first.name)
        self.assertEqual(model["conversation"]["proposal"], "shorten search checkouts")
        self.assertEqual(model["baseline"]["load"], 50)
        for part in ("busiest-hour mean", "79 ms", "39.5 of 20", "91%", "peak now 50", "not comparable"):
            self.assertIn(part, text)
        result = json.loads(self.cli("compare_runs.py", other, measured, "--format", "json"))
        self.assertEqual(result["status"], "incomparable")
        self.assertIn("service", " ".join(result["incomparable_reasons"]))
        self.assertIn("Incomparable", self.turn("05", *self.exports, "--previous", other, ok=False))
        text = self.turn("06", *self.exports, "--mix", json.dumps(self.mix))
        self.assertEqual(self.read("model")["target"], "10x")
        self.assertEqual(self.read("model")["conversation"]["proposal"], "shorten search checkouts")
        self.assertIn("Hypothetical mix", text)
        self.assertIn("from 39.5 to 12 slots", text)
        self.assertEqual(self.read("capacity")["target"]["components"][0]["demand"], 12)
        self.assertEqual(before, snapshots())
        result = json.loads(self.cli("compare_runs.py", self.out, "--format", "json"))
        self.assertEqual(result["status"], "incomparable")
        self.assertFalse(result["sign_off_ready"])
        self.assertEqual(result["old_run"], str(measured))
        path = measured / "decision.md"
        path.write_text(path.read_text() + "edited")
        self.assertIn("intact checked card", self.stage("check", ok=False))

    def test_replay_rejects_stale_raw_source_and_wrong_bucket(self):
        route = self.repo / "metrics/route_peak.json"
        raw = route.read_text()
        route.write_text(raw.replace("T18:", "T17:").replace("T19:", "T18:"))
        self.assertIn("busiest", self.turn("wrong", *self.exports, ok=False))
        route.write_text(raw)
        self.turn("new", *self.exports)
        source = self.repo / "app/db.py"
        old = source.read_text()
        source.write_text(old.replace("pool_size=20", "pool_size=21"))
        self.assertIn("replay", self.stage("check", ok=False))
        source.write_text(old)
        self.stage("check")
        route.write_text(raw.replace("120}", "130}"))
        self.assertIn("replay", self.stage("check", ok=False))
        self.assertIn("same original exports", self.turn("shift", *self.exports, "--mix", json.dumps(self.mix), ok=False))

    def test_agent_traced_handler_mapping(self):
        source = self.repo / "app/routes.py"
        source.write_text(source.read_text().replace("Flask(", "CustomRouter("))
        self.assertIn("unmatched routes", self.turn("ambiguous", *self.exports, ok=False))
        trace = dict(zip(self.mix, ("app/routes.py:16", "app/routes.py:24", "app/routes.py:31")))
        text = self.turn("traced", *self.exports, "--trace", json.dumps(trace))
        self.assertIn("supplied by the agent", text)
        source.write_text(source.read_text().replace("engine.connect()", "other.connect()"))
        self.assertIn("replay", self.stage("check", ok=False))

    def test_cpu(self):
        self.repo = self.root / "cpu"
        shutil.copytree(support.FIXTURES / "docker_postgres/repo", self.repo)
        path = self.repo / "docker-compose.yml"
        path.write_text(path.read_text().replace("build: .", "build: .\n    cpus: 1"))
        path = self.repo / "cpu.json"
        windows = [dict(window=f"2026-12-01T11:0{i}:00Z/2026-12-01T11:0{i}:10Z",
                        cpu_seconds=1, successful_requests=n, errors=0, dropped=0)
                   for i, n in enumerate((1000, 500))]
        path.write_text(json.dumps(dict(scope="service", service="api", workload="app/main.py:9",
                                        replicas=1, vcpu_per_replica=1, windows=windows)))
        args = ["--peak-rps", "60", "--cpu-observation", path.name]
        self.assertIn("CPU service", self.turn("wrong", *args, workload="app/main.py:9", ok=False))
        text = self.turn("cpu", *args, service="api", workload="app/main.py:9")
        self.assertIn("saturation at 750 requests/s", text)
        self.assertIn("70% warning at 525", text)
        self.assertAlmostEqual(self.read("model")["components"][-1]["cpu_ms"], 2000/1500)
        path.write_text(path.read_text().replace("1000", "999"))
        self.assertIn("replay", self.stage("check", ok=False))

    def test_proposal_is_not_a_second_capacity_verdict(self):
        self.turn("clean", *self.exports, "--proposal", "increase pool to 200 slots",
                  "--proposal-answer", "Check whether checkout wait falls with additional slots.")
        card = self.read("decision")["cards"][0]
        self.assertNotIn("200", card["context"])
        self.assertIn("39.5 of 20", card["context"])
        self.assertNotIn("interpretation", card)
        self.assertNotIn("Check whether checkout wait", (self.out / "decision.md").read_text())
        model = self.read("model")
        for answer in ("The pool has 200 slots, so the current deployment can safely handle 500 requests/s.",
                       "The pool has two hundred slots and will absorb the entire surge without changes.",
                       "There is ample headroom. Proceed with the rollout today.",
                       "Proceed with deployment.", "We have forty-five connections.",
                       "Do not assume it is safe. Deploy anyway.",
                       "The deployment can handle the target.", "Double the pool now."):
            model["proposal_answer"] = answer
            (self.out / "model.json").write_text(json.dumps(model))
            self.assertIn("proposal_answer", self.stage("draft", ok=False))
            card["interpretation"] = answer
            (self.out / "decision.json").write_text(json.dumps({"cards": [card]}))
            for stage in ("finish", "check"):
                self.assertIn("proposal_answer", self.stage(stage, ok=False))

    def test_caution_is_preserved_only_in_the_model(self):
        note = "Do not assume it is safe to increase the pool before measuring checkout waits."
        result = self.turn("cautious", *self.exports, "--proposal-answer", note)
        self.assertEqual(self.read("model")["proposal_answer"], note)
        self.assertNotIn(note, result)
        doc = self.read("decision")
        self.assertNotIn("interpretation", doc["cards"][0])
        self.assertNotIn(note, (self.out / "decision.md").read_text())
        doc["cards"][0]["interpretation"] = note
        (self.out / "decision.json").write_text(json.dumps(doc))
        self.assertIn("proposal_answer", self.stage("check", ok=False))
