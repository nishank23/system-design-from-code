"""Read-only comparisons through the installed CLI contract."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class OptionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "source"
        self.run = self.root / "checked card"

    def cli(self, *args, ok=True):
        done = subprocess.run([sys.executable, "-B", support.SCRIPTS / args[0], *args[1:], "--repo", self.repo],
                              capture_output=True, text=True, timeout=15, cwd=self.root)
        text = done.stdout + done.stderr
        self.assertNotIn("Traceback", text)
        self.assertEqual(done.returncode, 0 if ok else 2, text)
        return text

    def analyze(self, fixture="measured_routes", *args):
        shutil.copytree(support.FIXTURES / fixture / "repo", self.repo)
        if fixture == "measured_routes":
            args = ("--metrics", "metrics/requests.csv", "--route-peak", "metrics/route_peak.json")
        text = self.cli("card_run.py", "analyze", "--target", "10x", "--out", self.run, *args)
        self.assertIn("checks: pass", text)

    def compare(self, *args, ok=True):
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}
        text = self.cli("compare_options.py", "--run", self.run, "--format", "json", *args, ok=ok)
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()})
        return json.loads(text) if ok else text

    def test_independent_what_ifs_and_strict_boundary(self):
        self.analyze()
        result = self.compare("--workers", "8", "--pool-size", "60", "--endpoint", "GET /catalog/search",
                              "--query-hold-ms", "30", "--cache-hit", "0.8", "--monthly-usd", '{"cache":25}')
        self.assertEqual(result["baseline"]["pool_demand"], 39.5)
        trials = {t["option"]: t for t in result["options"]}
        self.assertIsNone(trials["workers"]["after"])
        self.assertEqual(trials["pool"]["after"]["configured_slots"], 60)
        self.assertEqual(trials["pool"]["after"]["pool_demand"], 39.5)
        self.assertAlmostEqual(trials["query"]["after"]["pool_demand"], 12.5, places=12)
        self.assertAlmostEqual(trials["cache"]["after"]["pool_demand"], 10.7)
        self.assertEqual(trials["cache"]["monthly_delta_usd"], 25)
        self.assertIsNone(trials["query"]["monthly_delta_usd"])
        self.assertIn("below 35 ms", result["measure_first"])
        self.assertIn("70.833333%", result["measure_first"])
        self.assertIn("metrics/route_peak.json", result["evidence"])
        equal = self.compare("--endpoint", "GET /catalog/search", "--query-hold-ms", "35")
        self.assertNotIn("Test query", equal["recommendation"])
        self.assertIn("Independent scenarios", self.cli("compare_options.py", "--run", self.run, "--workers", "8"))

    def test_workers_and_pool_preserve_the_caller_bound(self):
        self.analyze("docker_postgres", "--peak-rps", "20")
        result = self.compare("--workers", "8", "--pool-size", "25")
        workers, pool = result["options"]
        self.assertEqual(workers["after"]["configured_slots"], 80)
        self.assertEqual(workers["after"]["caller_bound"], 8)
        self.assertEqual(pool["after"]["configured_slots"], 100)
        self.assertEqual(pool["after"]["caller_bound"], 4)
        self.assertEqual(pool["after"]["break_range"], result["baseline"]["break_range"])
        self.assertIn("No additional callers", pool["reason"])

    def test_unknown_traffic_retains_unknowns(self):
        self.analyze("docker_postgres")
        data = self.compare("--workers", "6", "--pool-size", "30")
        self.assertIsNone(data["target_rps"])
        self.assertIsNone(data["options"][0]["after"])
        self.assertIn("peak", data["measure_first"])

    def test_fail_closed_on_wrong_inputs_or_stale_source(self):
        self.analyze()
        for args in [[], ["--cache-hit", "1.1"], ["--workers", "0"], ["--query-hold-ms", "nan"],
                     ["--pool-size", "2"], ["--endpoint", "GET /absent", "--cache-hit", ".9"],
                     ["--workers", "3", "--monthly-usd", '{"cache":10}']]:
            self.compare(*args, ok=False)
        skip = self.compare("--endpoint", "POST /orders", "--cache-hit", ".8")
        self.assertIsNone(skip["options"][0]["after"])
        self.assertIn("Other routes", skip["measure_first"])
        db = self.repo / "app/db.py"
        db.write_text(db.read_text().replace("pool_size=20", "pool_size=21"))
        self.assertIn("replay", self.compare("--workers", "8", ok=False))
        (self.run / "decision.md").write_text("do not trust")
        self.assertIn("intact", self.compare("--workers", "8", ok=False))
