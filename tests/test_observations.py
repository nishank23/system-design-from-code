"""Public CLI import regressions using source-only copies."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class ImportCase(unittest.TestCase):
    fixture = "measured_routes"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "source"
        shutil.copytree(support.FIXTURES / self.fixture / "repo", self.repo)
        self.export = self.repo / "metrics/route_peak.json"
        self.csv = self.repo / "metrics/requests.csv"

    def cli(self, *options, ok=True, answers=None):
        cmd = [sys.executable, "-B", support.SCRIPTS / "card_run.py", "analyze",
               "--repo", self.repo, "--target", "10x", *options]
        done = subprocess.run(cmd, cwd=self.root, capture_output=True, input=answers, text=True, timeout=20)
        text = done.stdout + done.stderr
        self.assertNotIn("Traceback", text)
        self.assertEqual(done.returncode == 0, ok, text)
        self.out = Path(text.splitlines()[0].removeprefix("Run directory "))
        if ok:
            self.assertIn("checks: pass", text)
        return text

    def load(self, name="model"):
        return json.loads((self.out / (name + ".json")).read_text())

    def replay(self):
        done = subprocess.run([sys.executable, "-B", support.SCRIPTS / "check_artifacts.py",
                               "--repo", self.repo, "--out", self.out, "--mode", "card"],
                              cwd=self.root, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        return done.stdout


class Routes(ImportCase):
    args = ["--metrics", "metrics/requests.csv", "--route-peak", "metrics/route_peak.json"]

    def test_original_and_edited_evidence(self):
        text = self.cli(*self.args)
        self.assertIn("busiest-hour mean", text)
        self.assertIn("Weighted hold 79 ms", text)
        self.assertIn("253.2 rps", text)
        self.assertIn("GET /catalog/search holds 91%", text)
        self.assertEqual(self.load()["baseline"]["load"], 50)
        self.assertEqual(self.load()["route_import"]["locations"]["GET /catalog/search"], "app/routes.py:19")
        self.assertEqual([e["share"] for e in self.load()["endpoints"]], [.6, .3, .1])
        row = self.load("capacity")["target"]["components"][0]
        self.assertEqual((row["limit"], row["demand"]), (20, 39.5))
        self.assertAlmostEqual(row["top_driver"]["share_of_demand"], 36 / 39.5)
        self.export.write_text(self.export.read_text().replace("120", "90"))
        self.assertIn("Route replay", self.replay())

    def test_shuffled_and_renamed(self):
        path = self.repo / "app/routes.py"
        path.write_text(path.read_text().replace("/catalog/search", "/browse").replace("/orders", "/carts"))
        lines = self.csv.read_text().splitlines()
        self.csv.write_text("\n".join([lines[0]] + list(reversed(lines[1:]))).replace(",180000", ",288000"))
        doc = json.loads(self.export.read_text())
        doc["routes"] = {label: dict(requests_per_second=rate, db_connection_hold_ms_mean=ms)
                         for label, rate, ms in [("POST /carts", 20, 10), ("GET /carts/{key}", 20, 30),
                                                 ("GET /browse", 40, 80)]}
        self.export.write_text(json.dumps(doc))
        self.assertIn("Weighted hold 50 ms", self.cli(*self.args))
        self.assertEqual(self.load()["baseline"]["load"], 80)
        self.assertEqual([e["share"] for e in self.load()["endpoints"]], [.5, .25, .25])
        row = self.load("capacity")["target"]["components"][0]
        # (20*10 + 20*30 + 40*80)/80 = 50 ms. 800 * .05 = 40.
        self.assertEqual(row["demand"], 40)
        self.assertEqual(row["break_arrival_rate"], 400)
        self.assertEqual(row["top_driver"], {"endpoint": "GET /browse", "share_of_demand": .8})
        self.csv.write_text(self.csv.read_text().replace(",21600", ",21000"))
        self.assertIn("Route replay", self.replay())

    def test_reject_bad_or_incomplete_mix(self):
        original = self.export.read_text()
        for before, after, reason in [('2026-10-01', '2026-10-02', 'busiest'), ('19:00', '18:00', 'positive'),
                                      ('shop-api', 'wrong', 'workload'), ('120', 'NaN', 'finite'),
                                      ('"routes":', '"routes": {}, "routes":', 'Duplicate'),
                                      ('"POST /orders":', '"GET /orders/{id}":', 'Duplicate'),
                                      ('"POST /orders":', '"GET /orders/{order_id}":', 'Duplicate'),
                                      ('requests_per_second', 'requests_per_hour', 'requests_per_second'),
                                      ('db_connection_hold_ms_mean', 'db_connection_hold_seconds', 'hold_ms_mean'),
                                      ('120', '-1', 'nonnegative'), ('120', 'Infinity', 'finite'),
                                      ('30,', '20,', '10 requests/s missing'), ('30,', '-2,', 'nonnegative')]:
            with self.subTest(after=after):
                self.export.write_text(original.replace(before, after))
                self.assertIn(reason, self.cli(*self.args, ok=False))
        doc = json.loads(original)
        del doc["routes"]["POST /orders"]
        self.export.write_text(json.dumps(doc))
        self.assertIn("5 requests/s missing", self.cli(*self.args, ok=False))
        doc["routes"]["GET /orders/{id}"]["requests_per_second"] = 20
        self.export.write_text(json.dumps(doc))
        self.assertIn("Missing or unmatched routes", self.cli(*self.args, ok=False))

    def test_evidence_must_link_actual_connection_and_pool(self):
        self.cli(*self.args)
        path = self.repo / "app/routes.py"
        path.write_text(path.read_text().replace("conn.execute(SEARCH", "other.execute(SEARCH"))
        self.assertIn("checked-out connection", self.replay())
        self.assertIn("checked-out connection", self.cli(*self.args, ok=False))

    def test_zero_rate_and_rounding_tolerance(self):
        doc = json.loads(self.export.read_text())
        doc["routes"]["GET /orders/{id}"]["requests_per_second"] = 0
        doc["routes"]["GET /catalog/search"]["requests_per_second"] = 44.99999999
        self.export.write_text(json.dumps(doc))
        self.cli(*self.args)
        self.assertEqual(len(self.load()["endpoints"]), 2)
        self.assertLess(sum(e["share"] for e in self.load()["endpoints"]), 1)
        doc["routes"]["GET /catalog/search"]["requests_per_second"] = 44.999999
        self.export.write_text(json.dumps(doc))
        self.assertIn("requests/s missing", self.cli(*self.args, ok=False))

    def test_literal_probe_in_traffic_does_not_use_the_pool(self):
        path = self.repo / "app/routes.py"
        path.write_text(path.read_text() + '\n@app.get("/health")\ndef health():\n    return "OK"\n')
        self.cli(*self.args)
        doc = json.loads(self.export.read_text())
        doc["routes"]["GET /catalog/search"]["requests_per_second"] = 25
        doc["routes"]["GET /health"] = dict(requests_per_second=5, db_connection_hold_ms_mean=0)
        self.export.write_text(json.dumps(doc))
        self.assertIn("Weighted hold 67 ms/request", self.cli(*self.args))
        row = self.load("capacity")["target"]["components"][0]
        self.assertAlmostEqual(row["demand"], 33.5)
        probe = next(e for e in row["endpoint_work"] if e["endpoint"] == "GET /health")
        self.assertEqual((probe["traffic"], probe["demand"]), (50, 0))
        path.write_text(path.read_text().replace('return "OK"', 'return engine.connect()'))
        self.assertIn("checkout", self.replay())

    def test_explicit_pool_review(self):
        shutil.copytree(self.repo / "app", self.repo / "other")
        path = self.repo / "other/routes.py"
        path.write_text(path.read_text().replace("from app.db", "from other.db"))
        pending = self.cli(*self.args, ok=False)
        self.assertIn("--pool", pending)
        self.assertIn("--interactive", pending.splitlines()[-1])
        self.assertIn("--route-peak", pending.splitlines()[-1])
        self.cli(*self.args, "--interactive", answers="app/db.py:engine\nyes\n")
        self.assertEqual(self.load()["route_import"]["pool"], "app/db.py:engine")


class CPU(ImportCase):
    fixture = "docker_postgres"
    args = ["--peak-rps", "60", "--cpu-observation", "metrics/cpu.json"]

    def setUp(self):
        super().setUp()
        self.export = self.repo / "metrics/cpu.json"
        self.export.parent.mkdir()
        compose = self.repo / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("build: .", "build: .\n    cpus: 1"))
        self.windows = [dict(window=f"2026-12-01T11:0{i}:00Z/2026-12-01T11:0{i}:10Z",
                             cpu_seconds=1, successful_requests=n, errors=0, dropped=0)
                        for i, n in enumerate((1000, 500))]
        self.doc = dict(scope="service", service="api", workload="app/main.py:9",
                        replicas=1, vcpu_per_replica=1, windows=self.windows)
        self.save()

    def save(self, **fields):
        self.export.write_text(json.dumps(dict(self.doc, **fields)))

    def test_cpu_point_and_separate_warning(self):
        self.cli("--peak-rps", "60")
        self.assertEqual(self.load("decision")["cards"][0]["decision"], "measure first")
        self.assertIn("break_load_range", self.load("capacity")["first_failure"])
        output = self.cli(*self.args)
        self.assertIn("Observed spread", output)
        self.assertIn("70% warning at 525 requests/s", output)
        self.assertIn("saturation at 750 requests/s", output)
        observation = self.load()["cpu_observation"]
        self.assertEqual([r["rps"] for r in observation["accepted"]], [100, 50])
        self.assertIn("at peak", observation["transfer"])
        cpu = self.load()["components"][-1]
        self.assertEqual(cpu["cpu_source"], "metrics/cpu.json")
        self.assertAlmostEqual(cpu["cpu_ms"], 2000/1500)
        self.assertEqual(self.load()["cpu_observation"]["observed_ms_range"], [1, 2])
        self.assertNotIn("ranges", cpu)
        result = self.load("capacity")
        self.assertAlmostEqual(result["first_failure"]["break_load"], 750)
        self.assertAlmostEqual(result["first_failure"]["safe_multiplier"] * 60, 525)
        self.assertEqual(result["target"]["components"][-1]["status"], "warn")
        self.assertIn("add capacity", self.load("decision")["cards"][0]["decision"])
        self.windows[1]["cpu_seconds"] = 2
        self.save()
        self.assertIn("replay", self.replay())

    def test_other_limit_and_counter_reset(self):
        for i, row in enumerate(self.windows):
            del row["cpu_seconds"], row["successful_requests"]
            row.update(before=dict(cpu_seconds=10+i, successful_requests=2+1000*i),
                       after=dict(cpu_seconds=10.2+i, successful_requests=1002+1000*i))
        self.save()
        self.cli(*self.args)
        self.assertEqual(self.load("capacity")["first_failure"]["component"], "Gunicorn request slots")
        self.windows[1]["before"]["successful_requests"] = 1
        self.save()
        self.assertIn("reset", self.cli(*self.args, ok=False))
        self.windows[1]["before"]["successful_requests"] = 1002
        self.windows[1]["after"]["cpu_seconds"] = 9
        self.save()
        self.assertIn("reset", self.cli(*self.args, ok=False))

    def test_replica_totals_counted_once(self):
        compose = self.repo / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("cpus: 1", "cpus: 1\n    deploy:\n      replicas: 2"))
        self.save(replicas=2)
        self.cli(*self.args)
        cpu = self.load()["components"][-1]
        self.assertEqual(cpu["instances"], 2)
        self.assertAlmostEqual(cpu["cpu_ms"], 2000/1500)
        self.assertAlmostEqual(self.load("capacity")["first_failure"]["break_load"], 1500)

    def test_only_accepted_windows_supply_request_and_cpu_totals(self):
        self.windows[1]["dropped"] = 1
        self.save()
        self.cli(*self.args)
        model = self.load()
        self.assertEqual(model["components"][-1]["cpu_ms"], 1)
        self.assertEqual(len(model["cpu_observation"]["excluded"]), 1)
        model["cpu_observation"]["accepted"][0]["successful_requests"] = 300
        (self.out / "model.json").write_text(json.dumps(model))
        self.assertIn("replay", self.replay())

    def test_unusable_windows_keep_assumptions(self):
        self.windows[0]["errors"] = 1
        self.windows[1]["cpu_seconds"] = 6
        self.save()
        output = self.cli(*self.args)
        self.assertIn("errors or dropped", output)
        self.assertIn("50%", output)
        self.assertEqual(self.load()["components"][-1]["basis"], "assumed")
        self.assertEqual(self.load("decision")["cards"][0]["decision"], "measure first")

    def test_scope_units_windows_and_counts(self):
        for field in [dict(scope="host"), dict(service="db"), dict(replicas=2), dict(workload="other"),
                      dict(vcpu_per_replica=2)]:
            self.save(**field)
            self.assertIn("scope", self.cli(*self.args, ok=False))
        for bad in [dict(cpu_seconds=-1), dict(successful_requests=0), dict(cpu_seconds=float("inf")),
                    dict(errors=1, dropped=-1), dict(errors=.25), dict(cpu_seconds=float("nan")),
                    dict(scope="host"), dict(cpu_ms=1), dict(successful_requests=True),
                    dict(window=self.windows[0]["window"]), dict(window="2026-12-01T11:00:09Z/2026-12-01T11:00:40Z"),
                    dict(window="invalid"), dict(service="db")]:
            self.save(windows=[self.windows[0], dict(self.windows[1], **bad)])
            self.cli(*self.args, ok=False)
        del self.windows[0]["cpu_seconds"]
        self.save()
        self.assertIn("cpu_seconds", self.cli(*self.args, ok=False))
