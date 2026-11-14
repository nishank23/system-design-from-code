"""check_artifacts.main on copies of the fixtures: pass, partial and bad-input cases."""
import hashlib
import json
import unittest

import support
import check_artifacts


class ArtifactCase(unittest.TestCase):
    def check(self, name, change=None, since=support.SINCE):
        """Copy a fixture, apply change(repo, out), run the checker; return (exit code, checks.json, out)."""
        repo, out = support.workspace(self, name)
        if change:
            change(repo, out)
        argv = ["--repo", str(repo), "--out", str(out)] + (["--since", since] if since else [])
        code, stdout, stderr = support.run_main(check_artifacts.main, argv)
        path = out / "checks.json"
        self.stdout, self.stderr = stdout, stderr
        return code, json.loads(path.read_text()) if path.exists() else None, out

    def assert_fails_with(self, name, change, fragment, **kwargs):
        code, checks, out = self.check(name, change, **kwargs)
        self.assertEqual(code, 1)
        self.assertEqual(checks["status"], "fail")
        self.assertTrue(any(fragment in f for f in checks["failures"]),
                        f"no failure contains {fragment!r}: {checks['failures']}")
        return checks, out


class PassTests(ArtifactCase):
    def test_every_fixture_passes(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                code, checks, out = self.check(name)
                self.assertEqual(checks["failures"], [])
                self.assertEqual(code, 0)
                self.assertEqual(checks["status"], "pass")
                computed = checks["computed"]
                self.assertEqual(computed["coverage"]["status"], "complete")
                self.assertEqual(computed["coverage"]["missing_files"], [])
                self.assertTrue(computed["plan"]["plan_complete"])
                self.assertEqual(computed["prices"], {"freshness": "checked", "status": "complete", "unverified": []})
                self.assertIn("checks: pass (0 failures); coverage: complete", self.stdout)

    def test_discovered_infra_files_match_the_fixture_listing(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                listed = sorted(f["path"] for f in support.artifact(name, "infra-coverage.json")["files"])
                _, checks, _ = self.check(name)
                self.assertEqual(sorted(checks["computed"]["coverage"]["discovered_files"]), listed)

    def test_coverage_file_is_rewritten_with_the_computed_status(self):
        _, _, out = self.check("terraform_lambda")
        coverage = json.loads((out / "infra-coverage.json").read_text())
        self.assertEqual(coverage["status"], "complete")
        self.assertEqual(coverage["declared_status"], "complete")
        self.assertEqual(coverage["computed_by"], "check_artifacts.py")

    def test_without_since_freshness_is_reported_as_not_checked(self):
        code, checks, _ = self.check("docker_postgres", since=None)
        self.assertEqual(code, 0)
        self.assertEqual(checks["computed"]["prices"]["freshness"], "not checked (no --since)")


class PartialTests(ArtifactCase):
    def test_unlisted_infra_file_makes_coverage_partial(self):
        def drop_listing(repo, out):
            support.edit_json(out / "infra-coverage.json", lambda c: c["files"].pop())

        checks, out = self.assert_fails_with("docker_postgres", drop_listing,
                                             "claims complete infrastructure coverage; computed status is partial")
        coverage = checks["computed"]["coverage"]
        self.assertEqual(coverage["status"], "partial")
        self.assertEqual(coverage["missing_files"], ["docker-compose.yml"])
        written = json.loads((out / "infra-coverage.json").read_text())
        self.assertEqual((written["status"], written["declared_status"]), ("partial", "complete"))

    def test_infra_file_not_fully_read_makes_coverage_partial(self):
        def mark_partial(repo, out):
            support.edit_json(out / "infra-coverage.json", lambda c: c["files"][0].update(read_status="partial"))

        checks, _ = self.assert_fails_with("terraform_lambda", mark_partial,
                                           "does not state the computed coverage status 'partial'")
        self.assertEqual(checks["computed"]["coverage"]["unread_files"], ["infra/main.tf"])

    def test_remote_terraform_module_makes_coverage_partial(self):
        def add_module(repo, out):
            with open(repo / "infra/main.tf", "a") as f:
                f.write('\nmodule "vpc" {\n  source = "terraform-aws-modules/vpc/aws"\n}\n')

        checks, _ = self.assert_fails_with("terraform_lambda", add_module, "computed status is partial")
        self.assertEqual(checks["computed"]["coverage"]["external_references"],
                         ["infra/main.tf:35 terraform-aws-modules/vpc/aws"])

    def test_truncated_plan_does_not_reach_the_largest_scenario(self):
        def drop_step(repo, out):
            support.edit_json(out / "plan.json", lambda p: p["steps"].pop())

        checks, _ = self.assert_fails_with("docker_postgres", drop_step,
                                           "plan does not reach the largest scenario (stop_reason: steps_exhausted)")
        self.assertEqual(checks["computed"]["plan"], {"plan_complete": False, "stop_reason": "steps_exhausted"})

    def test_cost_without_a_verified_price(self):
        def break_hash(repo, out):
            support.edit_json(out / "prices.json", lambda p: p["entries"][0].update(page_sha256="0" * 64))

        checks, _ = self.assert_fails_with("firebase_functions", break_hash,
                                           "plan.json step 1 costs 25 but cites no verified price")
        self.assertEqual(checks["computed"]["prices"]["status"], "partial")
        self.assertEqual(checks["computed"]["prices"]["unverified"], ["sms-plan-pro"])

    def test_stale_price_fails_only_with_since(self):
        self.assert_fails_with("terraform_lambda", None, "cites no verified price", since="2026-11-02T00:00:00Z")

    def test_unverified_price_is_allowed_when_the_step_says_so(self):
        def declare(repo, out):
            support.edit_json(out / "prices.json", lambda p: p["entries"][0].update(page_sha256="0" * 64))
            support.edit_json(out / "plan.json", lambda p: p["steps"][0].update(cost_status="unverified"))

        code, checks, _ = self.check("firebase_functions", declare)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertEqual(checks["computed"]["prices"]["status"], "partial")

    def test_citation_defects(self):
        cases = (("functions/index.js:999", "is outside lines 1-26"),
                 ("functions/missing.js:1", "does not resolve to a file under the repo"),
                 ("../out/model.json:1", "does not resolve to a file under the repo"),
                 ("functions/index.js", "is not path:line or path:start-end"))
        for cite, fragment in cases:
            with self.subTest(cite=cite):
                def set_cite(repo, out, cite=cite):
                    support.edit_json(out / "model.json", lambda m: m["components"][0].update(evidence=[cite]))

                self.assert_fails_with("firebase_functions", set_cite, fragment)

    def test_component_without_evidence(self):
        def strip(repo, out):
            support.edit_json(out / "model.json", lambda m: m["components"][1].pop("evidence"))

        self.assert_fails_with("terraform_lambda", strip,
                               "component 'DynamoDB write capacity' has no evidence citation")

    def test_concurrency_without_a_verification_test(self):
        def strip(repo, out):
            support.edit_json(out / "model.json", lambda m: m["components"][0].pop("verify_with"))

        self.assert_fails_with("docker_postgres", strip,
                               "concurrency component 'app DB connection pool' is not measured and has no verify_with")

    def test_report_claims_measured_traffic_without_a_measured_input(self):
        def claim(repo, out):
            with open(out / "REPORT.md", "a") as f:
                f.write("Current traffic peaks at 20 rps.\n")

        self.assert_fails_with("docker_postgres", claim, "REPORT.md:6 describes traffic as measured")

    def test_missing_optional_artifacts_are_failures(self):
        for artifact in ("deployment.json", "infra-coverage.json", "prices.json", "architecture.md"):
            with self.subTest(artifact=artifact):
                self.assert_fails_with("terraform_lambda", lambda repo, out, a=artifact: (out / a).unlink(),
                                       f"{artifact} is missing")

    def test_plan_baseline_cost_needs_known_deployment_spend(self):
        def add_cost(repo, out):
            support.edit_json(out / "plan.json", lambda p: p.update(baseline_monthly_cost=100))

        self.assert_fails_with("terraform_lambda", add_cost,
                               "plan baseline_monthly_cost is set but deployment spend is unknown (null)")


class CurrencyTests(ArtifactCase):
    @staticmethod
    def add_euro_price(out, step_ref="db-host-eu"):
        """Add a verified EUR price and cite it from the plan's second step."""
        page = "<p>Pool add-on: 5,00 \u20ac per month</p>".encode()
        (out / "pages/eu-pricing.html").write_bytes(page)

        def add(prices):
            prices["entries"].append({**prices["entries"][0], "id": "db-host-eu", "currency": "EUR",
                                      "unit_price": 5.0, "price_excerpt": "Pool add-on: 5,00 \u20ac per month",
                                      "page_path": "eu-pricing.html",
                                      "page_sha256": hashlib.sha256(page).hexdigest()})

        support.edit_json(out / "prices.json", add)
        if step_ref:
            support.edit_json(out / "plan.json", lambda p: p["steps"][1].update(
                monthly_cost_delta=5, price_refs=[step_ref]))

    def test_plan_citing_two_currencies_fails(self):
        checks, _ = self.assert_fails_with(
            "docker_postgres", lambda repo, out: self.add_euro_price(out),
            "plan.json cites prices in mixed currencies (EUR, USD); step costs cannot be summed and are never converted")
        self.assertIn("plan.json currency USD differs from cited price currency EUR; costs are never converted",
                      checks["failures"])
        self.assertEqual(len(checks["failures"]), 2)
        self.assertEqual(checks["computed"]["prices"]["status"], "complete")

    def test_uncited_price_in_another_currency_is_allowed(self):
        code, checks, _ = self.check("docker_postgres", lambda repo, out: self.add_euro_price(out, step_ref=None))
        self.assertEqual((code, checks["failures"]), (0, []))

    def all_euro(self, currency):
        def change(repo, out):
            self.add_euro_price(out)
            support.edit_json(out / "plan.json", lambda p: (p["steps"][0].update(price_refs=["db-host-eu"]),
                                                            p.update(currency=currency)))
        return change

    def test_plan_in_one_other_currency_passes(self):
        for currency in ("EUR", "eur"):
            with self.subTest(currency=currency):
                code, checks, _ = self.check("docker_postgres", self.all_euro(currency))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_plan_currency_must_match_the_cited_prices(self):
        checks, _ = self.assert_fails_with(
            "docker_postgres", self.all_euro("USD"),
            "plan.json currency USD differs from cited price currency EUR; costs are never converted")
        self.assertEqual(len(checks["failures"]), 1)

        def euro_plan_with_dollar_prices(repo, out):
            support.edit_json(out / "plan.json", lambda p: p.update(currency="EUR"))

        self.assert_fails_with("docker_postgres", euro_plan_with_dollar_prices,
                               "plan.json currency EUR differs from cited price currency USD")

    def test_plan_without_currency_defaults_to_usd(self):
        def drop(repo, out):
            support.edit_json(out / "plan.json", lambda p: p.pop("currency"))

        code, checks, _ = self.check("docker_postgres", drop)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_legacy_usd_names_still_pass(self):
        def legacy(repo, out):
            def rename(plan):
                del plan["currency"]
                for step in plan["steps"]:
                    step["monthly_cost_delta_usd"] = step.pop("monthly_cost_delta")
            support.edit_json(out / "plan.json", rename)

        code, checks, _ = self.check("docker_postgres", legacy)
        self.assertEqual((code, checks["failures"]), (0, []))

        def unpriced(repo, out):
            legacy(repo, out)
            support.edit_json(out / "plan.json", lambda p: p["steps"][0].pop("price_refs"))

        self.assert_fails_with("docker_postgres", unpriced, "plan.json step 1 costs 40 but cites no verified price")

    def test_both_name_forms_with_different_values_fail(self):
        def conflict(repo, out):
            support.edit_json(out / "plan.json", lambda p: p["steps"][0].update(monthly_cost_delta_usd=41))

        self.assert_fails_with(
            "docker_postgres", conflict,
            "capacity_calc rejected model/plan: step 1.monthly_cost_delta and monthly_cost_delta_usd conflict")

    def test_currency_codes_compare_without_case(self):
        def lower(repo, out):
            support.edit_json(out / "prices.json", lambda p: p["entries"][0].update(currency="usd"))

        code, checks, _ = self.check("docker_postgres", lower)
        self.assertEqual((code, checks["failures"]), (0, []))


class BadInputTests(ArtifactCase):
    def test_invalid_json_exits_two_without_writing_checks(self):
        for artifact in ("model.json", "plan.json", "prices.json"):
            with self.subTest(artifact=artifact):
                code, checks, _ = self.check("firebase_functions",
                                             lambda repo, out, a=artifact: (out / a).write_text("{not json"))
                self.assertEqual(code, 2)
                self.assertIsNone(checks)
                self.assertTrue(self.stderr.startswith("error: unreadable input:"))

    def test_missing_directories_exit_two(self):
        repo, out = support.workspace(self, "firebase_functions")
        for argv in (["--repo", str(repo / "nope"), "--out", str(out)],
                     ["--repo", str(repo), "--out", str(out / "nope")],
                     ["--repo", str(repo), "--out", str(out / "model.json")]):
            with self.subTest(argv=argv):
                code, _, err = support.run_main(check_artifacts.main, argv)
                self.assertEqual(code, 2)
                self.assertIn("--repo and --out must be directories", err)
        self.assertFalse((out / "checks.json").exists())

    def test_required_arguments(self):
        with self.assertRaises(SystemExit) as raised:
            support.run_main(check_artifacts.main, ["--repo", "."])
        self.assertEqual(raised.exception.code, 2)

    def test_missing_model_and_plan_fail(self):
        def remove(repo, out):
            (out / "model.json").unlink()
            (out / "plan.json").unlink()

        checks, _ = self.assert_fails_with("docker_postgres", remove, "model.json is missing")
        self.assertIn("plan.json is missing", checks["failures"])
        self.assertEqual(checks["computed"]["plan"], {})

    def test_artifact_that_is_not_an_object(self):
        for artifact in ("model.json", "plan.json", "prices.json"):
            with self.subTest(artifact=artifact):
                self.assert_fails_with("docker_postgres",
                                       lambda repo, out, a=artifact: (out / a).write_text("[]"),
                                       f"{artifact} must be a JSON object")

    def test_deployment_that_is_not_an_object(self):
        for text in ("[]", '["configured"]', '"unverified"', "3"):
            with self.subTest(text=text):
                checks, _ = self.assert_fails_with(
                    "docker_postgres", lambda repo, out, t=text: (out / "deployment.json").write_text(t),
                    "deployment.json must be a JSON object")
                self.assertNotIn("deployment.json is missing", checks["failures"])

    def test_coverage_that_is_not_an_object(self):
        for text in ("[]", '[{"path": "Dockerfile"}]', '"complete"', "3"):
            with self.subTest(text=text):
                checks, out = self.assert_fails_with(
                    "docker_postgres", lambda repo, out, t=text: (out / "infra-coverage.json").write_text(t),
                    "infra-coverage.json must be a JSON object")
                self.assertNotIn("infra-coverage.json is missing", checks["failures"])
                self.assertEqual(checks["computed"]["coverage"]["status"], "partial")
                self.assertEqual((out / "infra-coverage.json").read_text(), text)  # not overwritten

    def test_model_the_calculator_rejects(self):
        def negative_limit(repo, out):
            support.edit_json(out / "model.json", lambda m: m["components"][0].update(limit=-1))

        self.assert_fails_with("terraform_lambda", negative_limit, "capacity_calc rejected model/plan:")

    def test_empty_plan_for_a_model_that_is_not_ready(self):
        def empty(repo, out):
            (out / "plan.json").write_text('{"steps": []}')

        self.assert_fails_with("terraform_lambda", empty,
                               "capacity_calc rejected model/plan: plan needs a non-empty steps list")


if __name__ == "__main__":
    unittest.main()
