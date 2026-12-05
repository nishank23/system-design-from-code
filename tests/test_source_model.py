"""Developer verification on isolated, source-only deployments."""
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


class SourceModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "renamed deployment"
        self.out = self.root / "new run"

    def copy(self, fixture="docker_postgres", into=None):
        shutil.copytree(support.FIXTURES / fixture / "repo", into or self.repo, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("*.json", ".scale-plan", "artifacts", "__pycache__"))

    def change(self, path, old, new):
        source = self.repo / path
        text = source.read_text()
        self.assertIn(old, text)
        source.write_text(text.replace(old, new))

    def load(self, name="model"):
        return json.loads((self.out / (name + ".json")).read_text())

    def analyze(self, status=0):
        done = subprocess.run([sys.executable, "-B", str(support.SCRIPTS / "card_run.py"), "analyze",
                               "--repo", str(self.repo), "--target", "10x", "--out", str(self.out)],
                              cwd=self.root, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, status, done.stdout + done.stderr)
        if status:
            self.assertNotIn("checks: pass", done.stdout)
            self.assertFalse((self.out / "decision.md").exists())
        else:
            self.assertIn("checks: pass", done.stdout)
            self.assertEqual(self.load("decision")["cards"][0]["decision"], "measure first")
            model = self.load()
            self.assertIsNone(model["baseline"]["load"])
            self.assertIsNone(self.load("capacity")["target"]["ready"])
            self.assertEqual(self.load("capacity")["target"]["name"], "10x")
            for row in model["components"] + model["unmodeled_limits"]:
                for entry in row["evidence"]:
                    self.assertIsNone(check_artifacts.evidence_error(self.repo, entry))
        return done.stdout + done.stderr

    def test_sync_caller_bound_and_inspection(self):
        self.copy()
        self.analyze()
        rows = self.load()["components"]
        self.assertEqual([c["limit"] for c in rows], [4, 50, 40])
        pool = rows[-1]
        self.assertEqual(pool["caller_bound"], 4)
        self.assertIsNone(pool["checkout_pool"]["reserved_connections"])
        self.assertNotIn("contention", pool["checkout_pool"])
        self.assertNotIn("app:app@", json.dumps(rows))
        self.assertEqual(pool["ranges"]["hold_ms"], {"low": 0.63, "high": 2.5})
        self.assertTrue(pool["verify_with"])
        inspection = self.load("infra-coverage")["inspection"]
        self.assertFalse(inspection["human_review"])
        self.assertIn("app/main.py", inspection["source_files"])

    def test_renamed_module_replica_overflow_and_instance_reservations(self):
        self.copy()
        self.change("Dockerfile", '"4"', '"3"')
        self.change("Dockerfile", "app.main", "backend.main")
        self.change("Dockerfile", "COPY app app", "COPY backend backend")
        self.change("app/db.py", "pool_size=10, max_overflow=0", "pool_size=7, max_overflow=3")
        (self.repo / "app").rename(self.repo / "backend")
        self.change("docker-compose.yml", "build: .", "build: .\n    deploy:\n      replicas: 2")
        self.change("docker-compose.yml", "max_connections=50", "max_connections=97 -c superuser_reserved_connections=7")
        self.analyze()
        rows = self.load()["components"]
        self.assertEqual([c["limit"] for c in rows], [6, 97, 60])
        pool = rows[-1]
        self.assertEqual(pool["caller_bound"], 6)
        self.assertEqual(capacity_calc.database_budget(pool, {c["name"]: c for c in rows})["pool_size_ceiling"], 12)
        self.assertIsNone(capacity_calc.shared_limit(rows, pool["name"]))
        pool["evidence"] = [e for e in pool["evidence"] if "max_overflow" not in e["quote"]]
        self.assertTrue(check_artifacts.limit_error(pool))

    def test_threaded_has_no_sync_assumption_or_observed_waiters(self):
        self.copy()
        self.copy("threaded_postgres")
        self.change("Dockerfile", '"50"', '"17"')
        output = self.analyze()
        self.assertIn("gthread", output)
        self.assertIn("68 potential callers. At most 40 simultaneous checkouts", output)
        self.assertEqual(self.load()["components"], [])
        rows = self.load()["unmodeled_limits"]
        self.assertEqual([c["limit"] for c in rows], [68, 250, 40])
        self.assertEqual(rows[-1]["checkout_pool"]["reserved_connections"], 10)
        self.assertEqual(rows[-1]["caller_bound"], 68)
        self.assertNotIn("contention", rows[-1]["checkout_pool"])
        self.assertIsNone(self.load("decision")["cards"][0]["break_point"])

    def test_lambda_write_units_and_replay(self):
        self.copy("terraform_lambda")
        output = self.analyze()
        self.assertIn("duration", output)
        self.assertIn("item sizes", output)
        self.assertEqual(self.load()["components"], [])
        self.assertEqual([c["limit"] for c in self.load()["unmodeled_limits"]], [50, 25])
        self.assertIsNone(self.load("decision")["cards"][0]["check_first"]["threshold"])
        self.assertEqual(self.load("infra-coverage")["unread_files"], ["infra/variables.tf"])
        self.change("infra/main.tf", "= 25\n", "= 29\n")
        status, stdout, _ = support.run_main(check_artifacts.main, [
            "--repo", str(self.repo), "--out", str(self.out), "--mode", "card"])
        self.assertNotEqual(status, 0)
        self.assertIn("infra/main.tf:25", stdout)

    def test_lambda_matches_table_by_name_and_ignores_unrelated_service(self):
        self.copy("terraform_lambda")
        self.change("infra/main.tf", "= 50", "= 31")
        self.change("infra/main.tf", "= 25\n", "= 42\n")
        self.change("infra/main.tf", '"events"', '"archive"')
        self.change("src/handler.py", '"events"', '"archive"')
        (self.repo / "src").rename(self.repo / "lib")
        with (self.repo / "infra/main.tf").open("a") as f:
            f.write('resource "aws_dynamodb_table" "other" {\n  name = "events"\n'
                    '  billing_mode = "PROVISIONED"\n  write_capacity = 999\n}\n')
        self.analyze()
        self.assertEqual([c["limit"] for c in self.load()["unmodeled_limits"]], [31, 42])
        self.assertEqual(self.load()["workload_evidence"]["cite"], "lib/handler.py:9")

    def test_missing_limits_never_become_defaults(self):
        self.copy("terraform_lambda")
        self.change("infra/main.tf", "reserved_concurrent_executions = 50", "")
        self.change("infra/main.tf", "write_capacity = 25", "")
        output = self.analyze()
        self.assertIn("write_capacity", output)
        self.assertEqual(self.load()["unmodeled_limits"], [])
        self.assertEqual(self.load()["components"], [])

    def test_unlimited_pool_not_finite(self):
        self.copy()
        self.change("app/db.py", "max_overflow=0", "max_overflow=-1")
        self.assertIn("Omitted pool", self.analyze())
        self.assertFalse(any("checkout_pool" in r for r in self.load()["components"]))

    def test_independent_deployments_require_selection(self):
        self.copy(into=self.repo / "one")
        self.copy(into=self.repo / "two")
        output = self.analyze(2)
        self.assertIn("one/docker-compose.yml", output)
        self.assertIn("two/docker-compose.yml", output)
        self.assertFalse((self.out / "model.json").exists())

    def test_override_requires_review(self):
        self.copy()
        self.change("docker-compose.yml", "build: .", "build: .\n    command: gunicorn --workers 27 app.main:app")
        self.assertIn("docker-compose.yml:4", self.analyze(2))
        self.assertEqual(self.load()["components"], [])
        self.assertIn("docker-compose.yml", self.load("infra-coverage")["unread_files"])

    def test_coverage_blocks_unreviewed_candidate(self):
        self.copy()
        (self.repo / "gunicorn.conf.py").write_text("workers = 100\n")
        self.assertIn("gunicorn.conf.py", self.analyze(2))
        self.assertNotIn("gunicorn.conf.py", self.load("infra-coverage")["inspection"]["source_files"])

    def test_unrelated_config_remains_unread_and_blocks_card(self):
        self.copy()
        (self.repo / "alternate").mkdir()
        (self.repo / "alternate/Dockerfile").write_text('CMD ["gunicorn", "--workers", "32", "other:app"]\n')
        self.assertIn("alternate/Dockerfile", self.analyze(2))
        self.assertEqual(self.load()["components"][0]["limit"], 4)
        self.assertIn("alternate/Dockerfile", self.load("infra-coverage")["unread_files"])

    def test_shared_instance_needs_overlap_evidence(self):
        self.copy()
        self.change("docker-compose.yml", "  db:\n", "  jobs:\n    environment:\n"
                    "      DATABASE_URL: postgresql://role@db:5432/other\n  db:\n")
        self.assertIn("overlapping sessions", self.analyze(2))
        self.assertEqual(self.load()["components"], [])

    def test_nonmatching_query_has_no_calibrated_hold(self):
        self.copy()
        self.change("app/main.py", "WHERE id", "WHERE name")
        self.assertIn("Measure the actual queries", self.analyze(2))
        self.assertEqual(self.load()["components"], [])

    def test_checker_replays_the_bound_and_launch(self):
        self.copy()
        self.analyze()
        support.edit_json(self.out / "model.json", lambda m: m["components"][-1].update(caller_bound=40))
        args = ["--repo", str(self.repo), "--out", str(self.out), "--mode", "card"]
        status, stdout, _ = support.run_main(check_artifacts.main, args)
        self.assertNotEqual(status, 0)
        self.assertIn("caller bounds", stdout)
        self.change("docker-compose.yml", "build: .", "build: .\n    command: gunicorn --workers 40 app.main:app")
        status, stdout, _ = support.run_main(check_artifacts.main, args)
        self.assertNotEqual(status, 0)
        self.assertIn("review pending", stdout)

    def test_unmatched_table_is_not_borrowed(self):
        self.copy("terraform_lambda")
        self.change("src/handler.py", '"events"', '"unrelated"')
        self.assertIn("Match unrelated", self.analyze())
        self.assertEqual([c["limit"] for c in self.load()["unmodeled_limits"]], [50])

    def test_unknown_project(self):
        self.repo.mkdir()
        self.assertIn("Point --repo", self.analyze(2))
