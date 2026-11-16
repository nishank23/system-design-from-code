"""Tests for the skill's artifact and price checkers."""
import hashlib
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "system-design-from-code/scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checks = _load("check_artifacts")
prices_mod = _load("check_prices")

PAGE = b"<html><body><h1>Pricing</h1><p>Standard tier: <b>$10.00</b> per month</p></body></html>"
NOW = datetime.now(timezone.utc)
SINCE = (NOW - timedelta(hours=1)).isoformat()


def price_entry(**extra):
    entry = {"id": "p1", "source_url": "https://example.com/pricing", "fetched_at": NOW.isoformat(),
             "region": "us", "sku": "standard", "unit": "month", "currency": "USD", "unit_price": 10.0,
             "price_excerpt": "Standard tier: $10.00 per month", "page_path": "p1.html",
             "page_sha256": hashlib.sha256(PAGE).hexdigest(), "status": "verified_live"}
    entry.update(extra)
    return entry


class Workspace:
    """A tiny repo and output directory whose artifacts pass every check."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo, self.out = base / "repo", base / "out"
        (self.repo / "infra").mkdir(parents=True)
        (self.out / "pages").mkdir(parents=True)
        (self.repo / "app.py").write_text("def handler():\n    return 1\n\n")
        (self.repo / "infra/main.tf").write_text('resource "x" "y" {\n  size = 1\n}\n')
        (self.out / "pages/p1.html").write_bytes(PAGE)
        self.art = {
            "model.json": {"baseline": {"rps": 1, "status": "assumed", "source": "scenario"},
                           "scenarios": [1, 10],
                           "components": [{"name": "api", "type": "throughput", "per_request": 1, "limit": 10,
                                           "limit_source": "test", "limit_basis": "assumed",
                                           "evidence": [{"cite": "app.py:1-2", "quote": "def handler():"}],
                                           "basis": "documented"}]},
            "plan.json": {"steps": [{"title": "Raise API ceiling", "changes": {"api": {"limit": 1000}},
                                     "monthly_cost_delta_usd": 10, "price_refs": ["p1"]}]},
            "deployment.json": {"configured": [{"host": "examplehost", "plan_tier": "free", "region": "us",
                                                "evidence": ["infra/main.tf:1-3"]}],
                                "verified": {"status": "unverified", "evidence": []},
                                "current_monthly_spend_usd": None, "spend_status": "unknown"},
            "infra-coverage.json": {"status": "complete", "unresolved": [],
                                    "files": [{"path": "infra/main.tf", "read_status": "complete"}]},
            "prices.json": {"entries": [price_entry()]},
            "REPORT.md": "# Report\n\nInfrastructure coverage: complete (computed by check_artifacts.py).\n"
                         "Baseline traffic is assumed; no measured traffic was available.\n"
                         "First modeled failure: api at 10 rps.\n",
            "architecture.md": "API on one host.\n",
        }

    def run(self, since=SINCE):
        if "capacity.json" not in self.art:  # as if capacity_calc.py had just been rerun on the model
            try:
                (self.out / "capacity.json").write_text(json.dumps(checks.capacity_calc.analyze(self.art["model.json"])))
            except (ValueError, KeyError, TypeError, AttributeError):
                (self.out / "capacity.json").unlink(missing_ok=True)
        for name, value in self.art.items():
            path = self.out / name
            if value is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(value if isinstance(value, str) else json.dumps(value))
        argv = ["--repo", str(self.repo), "--out", str(self.out)] + (["--since", since] if since else [])
        with mock.patch("sys.stdout"):
            code = checks.main(argv)
        return code, json.loads((self.out / "checks.json").read_text())

    def failures(self, needle, **kw):
        code, result = self.run(**kw)
        return code, [f for f in result["failures"] if needle in f]


class ArtifactChecks(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.tmp.cleanup)
        self.model = self.ws.art["model.json"]
        self.plan = self.ws.art["plan.json"]
        self.dep = self.ws.art["deployment.json"]

    def assertFails(self, needle, **kw):
        code, hits = self.ws.failures(needle, **kw)
        self.assertEqual(code, 1)
        self.assertTrue(hits, f"no failure containing {needle!r}")

    def test_baseline_passes(self):
        code, result = self.ws.run()
        self.assertEqual(result["failures"], [])
        self.assertEqual(code, 0)
        coverage = json.loads((self.ws.out / "infra-coverage.json").read_text())
        self.assertEqual(coverage["status"], "complete")
        self.assertEqual(coverage["computed_by"], "check_artifacts.py")

    def test_uncited_component(self):
        self.model["components"][0]["evidence"] = []
        self.assertFails("no evidence citation")

    def test_citation_out_of_range(self):
        self.model["components"][0]["evidence"] = [{"cite": "app.py:2-40", "quote": "return 1"}]
        self.assertFails("outside lines")

    def test_citation_without_matching_quote(self):
        self.model["components"][0]["evidence"] = [{"cite": "app.py:2", "quote": "def handler():"}]
        self.assertFails("quote is not in the cited lines")
        self.model["components"][0]["evidence"] = ["app.py:1-2"]
        self.assertFails("must be an object with 'cite' and 'quote'")

    def test_stale_or_missing_capacity_file(self):
        self.ws.art["capacity.json"] = checks.capacity_calc.analyze(self.model)
        self.assertEqual(self.ws.run()[0], 0)
        self.model["components"][0]["limit"] = 20
        self.assertFails("capacity.json first_failure differs from a fresh capacity_calc.py run")
        self.ws.art["capacity.json"] = None
        self.assertFails("capacity.json is missing")

    def test_report_must_match_the_calculator(self):
        self.ws.art["REPORT.md"] = self.ws.art["REPORT.md"].replace("api at 10 rps", "the database at 500 rps")
        self.assertFails("does not name the first modeled failure 'api'")
        self.assertFails("as capacity_calc.py prints it: '10 rps'")
        self.ws.art["REPORT.md"] += "First modeled failure: api at 10 rps. It serves 5,000 users.\n"
        self.assertFails("states a number of users ('5,000 users') but model.json has no baseline.users")

    def test_citation_escape(self):
        self.model["components"][0]["evidence"] = [{"cite": "../out/model.json:1", "quote": "baseline"}]
        self.assertFails("does not resolve")

    def test_measured_claim_without_measured_input(self):
        self.ws.art["REPORT.md"] += "Current traffic peaks at 40 rps.\n"
        self.assertFails("REPORT.md:6 describes traffic as measured")

    def test_measured_input_allows_claim(self):
        self.model["baseline"].update(status="measured", source="app.py:1")
        self.ws.art["REPORT.md"] += "Current traffic peaks at 40 rps (app.py).\n"
        self.assertEqual(self.ws.run()[0], 0)

    def test_measured_claim_must_name_a_measured_source(self):
        self.model["baseline"].update(status="measured", source="app.py:1")
        self.ws.art["REPORT.md"] += "Current traffic peaks at 40 rps.\n"
        self.assertFails("without naming a measured input")

    def test_measured_without_source(self):
        self.model["baseline"].update(status="measured", source="dashboard")
        self.assertFails("source is not a repo path")

    def test_missing_baseline_status(self):
        del self.model["baseline"]["status"]
        self.assertFails("baseline.status is missing")

    def test_missing_deployment(self):
        self.ws.art["deployment.json"] = None
        self.assertFails("deployment.json is missing")

    def test_verified_by_repo_config_only(self):
        self.dep["verified"] = {"status": "verified", "evidence": ["infra/main.tf:1"]}
        self.assertFails("configured intent")

    def test_verified_by_unresolvable_evidence(self):
        self.dep["verified"] = {"status": "verified", "evidence": ["invented-console-export.txt"]}
        self.assertFails("does not resolve")

    def test_verified_with_external_evidence(self):
        self.dep["verified"] = {"status": "verified", "evidence": ["https://console.example.com/svc"]}
        self.assertEqual(self.ws.run()[0], 0)

    def test_spend_number_with_unknown_status(self):
        self.dep["current_monthly_spend_usd"] = 0
        self.assertFails("spend number but spend_status is unknown")

    def test_spend_status_without_source(self):
        self.dep.update(current_monthly_spend_usd=25, spend_status="user-provided")
        self.assertFails("has no spend_source")

    def test_plan_spend_mismatch(self):
        self.dep.update(current_monthly_spend_usd=25, spend_status="user-provided", spend_source="user")
        self.plan["baseline_monthly_cost_usd"] = 0
        self.assertFails("differs from deployment spend")

    def test_plan_spend_without_deployment_spend(self):
        self.plan["baseline_monthly_cost_usd"] = 0
        self.assertFails("deployment spend is unknown")

    def test_unread_file_blocks_complete_claim(self):
        (self.ws.repo / "Dockerfile").write_text("FROM python:3.12\n")
        code, result = self.ws.run()
        self.assertEqual(code, 1)
        self.assertEqual(result["computed"]["coverage"]["missing_files"], ["Dockerfile"])
        self.assertTrue(any("claims complete infrastructure coverage" in f for f in result["failures"]))
        coverage = json.loads((self.ws.out / "infra-coverage.json").read_text())
        self.assertEqual((coverage["status"], coverage["declared_status"]), ("partial", "complete"))

    def test_external_module_is_partial(self):
        (self.ws.repo / "infra/main.tf").write_text(
            'module "net" {\n  source = "git::https://example.com/net.git"\n}\n')
        self.ws.art["REPORT.md"] = ("Infrastructure coverage: partial (external module).\n"
                                    "First modeled failure: api at 10 rps.\n")
        code, result = self.ws.run()
        self.assertEqual(result["computed"]["coverage"]["status"], "partial")
        self.assertTrue(result["computed"]["coverage"]["external_references"])
        self.assertEqual(code, 0, result["failures"])

    def test_report_must_state_computed_coverage(self):
        self.ws.art["REPORT.md"] = "Baseline traffic is assumed.\n"
        self.assertFails("does not state the computed coverage status")

    def test_skips_output_and_dependency_dirs(self):
        (self.ws.repo / "node_modules/x").mkdir(parents=True)
        (self.ws.repo / "node_modules/x/Dockerfile").write_text("FROM x\n")
        self.assertEqual(self.ws.run()[0], 0)

    def test_empty_plan_still_validates_model(self):
        self.ws.art["model.json"] = {"baseline": {"status": "assumed"}}
        self.ws.art["plan.json"] = {}
        self.assertFails("capacity_calc rejected")

    def test_no_steps_needed_when_already_ready(self):
        self.model["components"][0]["limit"] = 10000
        self.ws.art["REPORT.md"] = self.ws.art["REPORT.md"].replace("at 10 rps", "at 10,000 rps")
        self.ws.art["plan.json"] = {"steps": []}
        self.assertEqual(self.ws.run()[0], 0)

    def test_step_adding_uncited_component(self):
        self.plan["steps"][0]["add_components"] = [{"name": "cache", "type": "throughput", "per_request": 1,
                                                    "limit": 5000}]
        self.assertFails("add_components component 'cache' has no evidence citation")
        self.plan["steps"][0].update(status="conditional", condition="cache hit rate measured above 80%")
        self.assertEqual(self.ws.failures("has no evidence citation")[1], [])

    def test_step_adding_unverified_concurrency(self):
        self.plan["steps"][0].update(status="conditional", condition="pool test")
        self.plan["steps"][0]["add_components"] = [{"name": "pool", "type": "concurrency", "per_request": 1,
                                                    "hold_ms": 10, "limit": 500, "basis": "theoretical"}]
        self.assertFails("step 1 add_components concurrency component 'pool' is not measured")

    def test_incomplete_plan(self):
        result = {"plan": {"plan_complete": False, "stop_reason": "steps_exhausted"}}
        with mock.patch.object(checks.capacity_calc, "analyze", return_value=result):
            self.assertFails("does not reach the largest scenario")

    def test_incomplete_plan_fallback(self):
        result = {"plan": {"stop_reason": "steps_exhausted", "scenarios": [{"covered": True}, {"covered": False}]}}
        with mock.patch.object(checks.capacity_calc, "analyze", return_value=result):
            self.assertFails("does not reach the largest scenario")

    def test_conditional_step_without_condition(self):
        self.plan["steps"][0]["status"] = "conditional"
        self.assertFails("conditional without a condition")

    def test_concurrency_without_verify_with(self):
        self.model["baseline"]["load_kind"] = "rate"
        self.model["baseline"]["rate_basis"] = "second"
        self.model["components"].append({"name": "pool", "type": "concurrency", "per_request": 1, "hold_ms": 50,
                                         "limit": 100, "limit_source": "test", "limit_basis": "assumed",
                                         "evidence": [{"cite": "app.py:1", "quote": "def handler():"}],
                                         "basis": "theoretical"})
        self.assertFails("no verify_with load test")
        self.model["components"][-1]["verify_with"] = "k6 ramp to 100 concurrent requests"
        self.assertEqual(self.ws.run()[0], 0)

    def test_cost_without_verified_price(self):
        self.ws.art["prices.json"] = {"entries": [price_entry(page_sha256="0" * 64)]}
        self.assertFails("cites no verified price")
        self.plan["steps"][0]["cost_status"] = "unverified"
        self.assertEqual(self.ws.run()[0], 0)

    def test_no_since_skips_freshness(self):
        self.ws.art["prices.json"] = {"entries": [price_entry(fetched_at="2001-01-01T00:00:00Z")]}
        code, result = self.ws.run(since=None)
        self.assertEqual(code, 0)
        self.assertIn("not checked", result["computed"]["prices"]["freshness"])

    def test_cli_exit_codes(self):
        script = str(SCRIPTS / "check_artifacts.py")
        self.ws.run()
        args = [sys.executable, script, "--repo", str(self.ws.repo), "--out", str(self.ws.out), "--since", SINCE]
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 0)
        (self.ws.out / "REPORT.md").write_text("We measured 40 rps of current traffic. Coverage: complete.\n")
        failed = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("FAIL", failed.stdout)
        (self.ws.out / "model.json").write_text("{not json")
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)


class PriceChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pages = Path(self.tmp.name) / "pages"
        self.pages.mkdir()
        (self.pages / "p1.html").write_bytes(PAGE)

    def verify(self, page_index=None, **extra):
        return prices_mod.verify_prices({"entries": [price_entry(**extra)]}, SINCE, self.pages, page_index)

    def test_pass(self):
        result = self.verify()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["entries"][0]["status"], "verified_live")

    def test_negative_or_missing_price_never_verified(self):
        for bad in ({"unit_price": -10.0}, {"unit_price": None}, {"unit_price": float("inf")}, {"unit_price": 99.0}):
            self.assertFalse(self.verify(**bad)["entries"][0]["verified_live"], bad)

    def test_invalid_source_url_never_verified(self):
        self.assertFalse(self.verify(source_url="not a url")["entries"][0]["verified_live"])

    def test_excerpt_from_visible_text(self):
        self.assertEqual(self.verify(price_excerpt="Standard tier: $10.00 per month")["status"], "complete")

    def test_hash_mismatch(self):
        result = self.verify(page_sha256="0" * 64)
        self.assertEqual(result["status"], "partial")
        self.assertIn("page hash mismatch", result["entries"][0]["evidence_errors"])

    def test_stale_fetch(self):
        result = self.verify(fetched_at="2001-01-01T00:00:00Z")
        self.assertIn("price not fetched during this analysis", result["entries"][0]["evidence_errors"])

    def test_excerpt_absent(self):
        result = self.verify(price_excerpt="Premium tier: $99")
        self.assertIn("price excerpt absent from saved page", result["entries"][0]["evidence_errors"])

    def test_page_outside_dir(self):
        (Path(self.tmp.name) / "outside.html").write_bytes(PAGE)
        result = self.verify(page_path="../outside.html")
        self.assertIn("missing saved pricing page", result["entries"][0]["evidence_errors"])

    def test_synthetic_never_verified(self):
        self.assertEqual(self.verify(status="synthetic")["entries"][0]["status"], "synthetic")

    def test_page_index(self):
        index = [{"page_path": "p1.html", "source_url": "https://example.com/pricing"}]
        self.assertEqual(self.verify(page_index=index)["status"], "complete")
        errors = self.verify(page_index=index, unit_price=12.0)["entries"][0]["evidence_errors"]
        self.assertIn("unit_price does not appear in the quoted excerpt", errors)
        errors = self.verify(page_index=index, source_url="https://other.example.com")["entries"][0]["evidence_errors"]
        self.assertIn("source_url differs from the saved page", errors)

    def test_cli(self):
        prices = Path(self.tmp.name) / "prices.json"
        prices.write_text(json.dumps({"entries": [price_entry()]}))
        args = [sys.executable, str(SCRIPTS / "check_prices.py"), str(prices), "--since", SINCE]
        ok = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertIn("overall: complete", ok.stdout)
        prices.write_text(json.dumps({"entries": [price_entry(page_sha256="bad")]}))
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 1)
        prices.write_text("{")
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
