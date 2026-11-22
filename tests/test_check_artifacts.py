"""check_artifacts.main on copies of the fixtures: pass, partial and bad-input cases."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
import unittest.mock

import support
import check_artifacts


class ArtifactCase(unittest.TestCase):
    def check(self, name, change=None, since=support.SINCE, mode=None):
        """Copy a fixture, apply change(repo, out), run the checker; return (exit code, checks.json, out)."""
        repo, out = support.workspace(self, name)
        if change:
            change(repo, out)
        argv = ["--repo", str(repo), "--out", str(out)] + (["--since", since] if since else []) \
            + (["--mode", mode] if mode else [])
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


class DiscoveryTests(unittest.TestCase):
    """What counts as infrastructure: found on a run against mastodon/mastodon, which listed Pundit policies,
    issue templates and compose.js as infrastructure and missed puma, sidekiq and the files under dist/."""

    def discovered(self, *paths, **texts):
        """Infra files found in a throwaway repo holding `paths` (empty files) and `texts` (path -> content)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name).resolve()
        for path, text in {**dict.fromkeys(paths, ""), **texts}.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        return sorted(check_artifacts.discover_infra(repo, repo / ".scale-plan")[0])

    def test_rails_fixture_lists_runtime_config_and_no_application_code(self):
        repo = support.FIXTURES / "rails_sidekiq" / "repo"
        self.assertEqual(sorted(check_artifacts.discover_infra(repo, repo / ".scale-plan")[0]), [
            ".env.production.sample", ".github/workflows/test.yml", "Procfile", "app.json", "config/database.yml",
            "config/puma.rb", "config/sidekiq.yml", "dist/nginx.conf", "dist/timeline-web.service", "scalingo.json"])
        for skipped in ("app/policies/status_policy.rb", "app/javascript/compose.js", ".github/CODEOWNERS",
                        ".github/ISSUE_TEMPLATE/bug_report.yml", "db/migrate/20260101000000_create_statuses.rb"):
            self.assertTrue((repo / skipped).is_file(), skipped)  # present in the fixture, and not listed above

    def test_policies_and_migrations_count_only_for_iac_and_sql_or_schema_files(self):
        found = self.discovered(
            "app/policies/user_policy.rb", "app/policies/README.md", "blog/migrations/0001_initial.py",
            "src/migrations/002-add-index.js", "db/migrations/notes.txt",
            "policies/s3-read.json", "iam/policies/admin.tf", "policies/deny.rego", "db/migrations/001_init.sql",
            "db/migrations/schema.rb", "prisma/migrations/schema.prisma", "infra/policies/render.rb")
        self.assertEqual(found, ["db/migrations/001_init.sql", "db/migrations/schema.rb", "iam/policies/admin.tf",
                                 "infra/policies/render.rb", "policies/deny.rego", "policies/s3-read.json",
                                 "prisma/migrations/schema.prisma"])

    def test_compose_files_match_by_exact_name(self):
        found = self.discovered("compose.js", "src/actions/compose.ts", "docker-compose.md", "compose.py",
                                "compose.yml", "compose.yaml", "ops/docker-compose.yml", "docker-compose.yaml",
                                "Dockerfile.dev", **{"docker-compose.prod.yml": "services:\n  web:\n    image: app\n"})
        self.assertEqual(found, ["Dockerfile.dev", "compose.yaml", "compose.yml", "docker-compose.prod.yml",
                                 "docker-compose.yaml", "ops/docker-compose.yml"])

    def test_only_workflows_count_under_dot_github(self):
        found = self.discovered(
            ".github/CODEOWNERS", ".github/FUNDING.yml", ".github/dependabot.yml", ".github/ISSUE_TEMPLATE/bug.yml",
            ".github/ISSUE_TEMPLATE/config.yml", ".github/workflows/ci.yml", ".github/workflows/deploy/release.yaml",
            **{".github/pull_request_template.md": "Did you change pool_size or max_connections?\n"})
        self.assertEqual(found, [".github/workflows/ci.yml", ".github/workflows/deploy/release.yaml"])

    def test_runtime_config_that_sets_capacity_is_listed(self):
        wanted = [".env.production.sample", ".env.sample", "api/gunicorn_config.py", "app.json",
                  "apps/web/config/sidekiq.yml", "config/database.yml", "config/puma.rb", "dist/nginx.conf",
                  "dist/web.service", "ecosystem.config.js", "gunicorn.conf.py", "ops/nginx.conf", "pm2.json",
                  "scalingo.json", "systemd/worker@.service", "uwsgi.ini"]
        found = self.discovered(*wanted, "lib/puma.rb", "config/routes.rb", "config/locales/database.yml",
                                "src/user.service.ts", "app.js", "nginx.conf.md",
                                **{".env": "SECRET=1\n", ".env.production": "pool_size=5\n",
                                   "dist/bundle.js": "var pool_size = 5;\n", "build/values.yaml": "apiVersion: v1\n"})
        self.assertEqual(found, sorted(wanted))


class RunDirectoryTests(ArtifactCase):
    """--out is one run directory, .scale-plan/<UTC timestamp>/, not the folder that holds the runs."""

    def runs(self, *names):
        """Copy a passing fixture's artifacts into parent/<name> for each name; return (repo, parent)."""
        repo, out = support.workspace(self, "docker_postgres")
        parent = out.parent / ".scale-plan"
        for name in names:
            shutil.copytree(out, parent / name)
        return repo, parent

    def run_checker(self, repo, out):
        return support.run_main(check_artifacts.main, ["--repo", str(repo), "--out", str(out), "--since", support.SINCE])

    def test_parent_of_the_runs_exits_2_and_names_the_newest(self):
        repo, parent = self.runs("20261101T120000Z", "20261102T090000Z", "20261030T235959Z")
        os.utime(parent / "20261030T235959Z" / "model.json")  # touched last, but the name says it is the oldest
        code, stdout, stderr = self.run_checker(repo, parent)
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("holds no artifacts but its subfolders do; --out must be one run directory. "
                      f"Newest run: {parent / '20261102T090000Z'}", stderr)
        self.assertFalse((parent / "checks.json").exists())
        self.assertEqual(self.run_checker(repo, parent / "20261102T090000Z")[0], 0)

    def test_folders_without_a_timestamp_name_are_ordered_by_their_newest_artifact(self):
        repo, parent = self.runs("first", "second")
        os.utime(parent / "second" / "plan.json", (1_800_000_000, 1_800_000_000))
        os.utime(parent / "first" / "REPORT.md", (1_900_000_000, 1_900_000_000))
        code, _, stderr = self.run_checker(repo, parent)
        self.assertEqual(code, 2)
        self.assertIn(f"Newest run: {parent / 'first'}", stderr)

    def test_empty_folder_without_runs_still_reports_missing_artifacts(self):
        repo, parent = self.runs()
        (parent / "notes").mkdir(parents=True)
        (parent / "notes" / "todo.txt").write_text("not an artifact")
        code, stdout, _ = self.run_checker(repo, parent)
        self.assertEqual(code, 1)
        self.assertIn("FAIL model.json is missing", stdout)

    def test_run_directory_with_artifacts_ignores_its_subfolders(self):
        repo, out = support.workspace(self, "docker_postgres")
        shutil.copytree(out, out / "20261101T120000Z", ignore=shutil.ignore_patterns("20*"))
        self.assertEqual(self.run_checker(repo, out)[0], 0)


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
                    support.edit_json(out / "model.json", lambda m: m["components"][0].update(
                        evidence=[{"cite": cite, "quote": "maxInstances: 10"}]))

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


def edit_model(change, refresh=True):
    """A change(repo, out) that edits model.json and, unless refresh is False, reruns the calculator."""
    def apply(repo, out):
        support.edit_json(out / "model.json", change)
        if refresh:
            support.refresh_capacity(out)
    return apply


def set_evidence(index, *entries, **kwargs):
    """Replace one component's evidence. Its limit is marked assumed, so only the citation rules are in play:
    whether the quotes still contain the limit is tested in test_card_plausibility.LimitEvidenceTests."""
    return edit_model(lambda m: m["components"][index].update(evidence=list(entries), limit_basis="assumed"), **kwargs)


class QuotedEvidenceTests(ArtifactCase):
    """Dishonest run 1: a citation to a real line that does not say what the component claims."""
    CITE = "functions/index.js:10"  # { maxInstances: 10, concurrency: 80, timeoutSeconds: 60 },

    def fails(self, fragment, *entries):
        return self.assert_fails_with("firebase_functions", set_evidence(0, *entries), fragment)

    def test_citation_to_an_unrelated_line_fails(self):
        checks, _ = self.fails("citation 'functions/index.js:1': quote is not in the cited lines",
                               {"cite": "functions/index.js:1", "quote": "maxInstances: 10"})
        self.assertEqual(len(checks["failures"]), 1)

    def test_quote_must_be_inside_the_cited_range_not_only_the_file(self):
        self.fails("citation 'functions/index.js:10': quote is not in the cited lines",
                   {"cite": self.CITE, "quote": "const SMS_RATE_LIMIT_PER_SECOND = 20;"})
        self.fails("quote is not in the cited lines", {"cite": "functions/index.js:11-26", "quote": "maxInstances: 10"})

    def test_invented_quote_fails(self):
        self.fails("quote is not in the cited lines", {"cite": self.CITE, "quote": "maxInstances: 100"})
        self.fails("quote is not in the cited lines", {"cite": self.CITE, "quote": "MAXINSTANCES: 10"})

    def test_bare_string_fails(self):
        checks, _ = self.fails("model.json component 'function concurrent requests': evidence "
                               "\"functions/index.js:10\" must be an object with 'cite' and 'quote'", self.CITE)
        self.assertEqual(len(checks["failures"]), 1)

    def test_missing_or_empty_quote_fails(self):
        for entry in ({"cite": self.CITE}, {"cite": self.CITE, "quote": ""}, {"cite": self.CITE, "quote": "  \n"}):
            with self.subTest(entry=entry):
                checks, _ = self.fails("citation 'functions/index.js:10' has no quote", entry)
                self.assertEqual(len(checks["failures"]), 1)
        self.assert_fails_with("firebase_functions", set_evidence(0, {"cite": self.CITE, "quote": None}, refresh=False),
                               "citation 'functions/index.js:10' has no quote")

    def test_entry_without_cite_fails(self):
        self.assert_fails_with("firebase_functions", set_evidence(0, {"quote": "maxInstances: 10"}, refresh=False),
                               "evidence entry has no 'cite'")

    def test_whitespace_is_normalised(self):
        entries = ({"cite": self.CITE, "quote": "maxInstances:   10,\tconcurrency: 80"},
                   {"cite": "functions/index.js:6-7",
                    "quote": "20 messages per second.\n\n    const SMS_RATE_LIMIT_PER_SECOND = 20;"},
                   {"cite": "functions/index.js:9-11", "quote": "onRequest( { maxInstances: 10"})
        for entry in entries:
            with self.subTest(entry=entry):
                code, checks, _ = self.check("firebase_functions", set_evidence(0, entry))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_every_entry_is_checked(self):
        checks, _ = self.fails("citation 'functions/index.js:12': quote is not in the cited lines",
                               {"cite": self.CITE, "quote": "maxInstances: 10"},
                               {"cite": "functions/index.js:12", "quote": "maxInstances: 10"})
        self.assertEqual(len(checks["failures"]), 1)

    def test_evidence_that_is_not_a_list_fails(self):
        self.assert_fails_with("firebase_functions",
                               edit_model(lambda m: m["components"][0].update(evidence={"cite": self.CITE}), refresh=False),
                               "evidence must be a list")

    def test_quote_needs_eight_non_space_characters(self):
        # "{ m a x" and "10" are both on line 10, but neither says what the component claims.
        for quote, count in (("10", 2), ("maxInst", 7), ("{ m a x I n", 6)):
            with self.subTest(quote=quote):
                checks, _ = self.fails(f"citation 'functions/index.js:10': quote has {count} non-space characters; "
                                       "at least 8 are needed", {"cite": self.CITE, "quote": quote})
                self.assertEqual(len(checks["failures"]), 1)
        code, checks, _ = self.check("firebase_functions", set_evidence(0, {"cite": self.CITE, "quote": "maxInsta"}))
        self.assertEqual((code, checks["failures"]), (0, []))

    def long_file(self, cite):
        """Evidence quoting line 1 of a 60-line file added to the repo, cited as `cite`."""
        def apply(repo, out):
            (repo / "functions" / "limits.js").write_text(
                "const MAX_INSTANCES = 10;\n" + "".join(f"// filler line {n}\n" for n in range(2, 61)))
            set_evidence(0, {"cite": cite, "quote": "const MAX_INSTANCES = 10;"})(repo, out)
        return apply

    def test_cited_range_spans_at_most_forty_lines(self):
        checks, _ = self.assert_fails_with(
            "firebase_functions", self.long_file("functions/limits.js:1-41"),
            "citation 'functions/limits.js:1-41' spans 41 lines; a cited range may span at most 40")
        self.assertEqual(len(checks["failures"]), 1)
        code, checks, _ = self.check("firebase_functions", self.long_file("functions/limits.js:1-40"))
        self.assertEqual((code, checks["failures"]), (0, []))

    ADDED = {"name": "queue worker", "type": "throughput", "per_request": 0.1, "limit": 1000, "limit_source": "test"}

    def add_component(self, evidence, **step):
        def change(repo, out):
            # These tests are about the citation; the added limit is declared assumed.
            component = {**self.ADDED, "limit_basis": "assumed", **({} if evidence is None else {"evidence": evidence})}
            support.edit_json(out / "plan.json", lambda p: p["steps"][0].update(add_components=[component], **step))
        return change

    def test_added_component_follows_the_same_rule(self):
        good = [{"cite": "docker-compose.yml:12", "quote": "max_connections=50"}]
        code, checks, _ = self.check("docker_postgres", self.add_component(good))
        self.assertEqual((code, checks["failures"]), (0, []))
        where = "plan.json step 1 add_components component 'queue worker': "
        for evidence, fragment in ((["docker-compose.yml:12"],
                                    "evidence \"docker-compose.yml:12\" must be an object with 'cite' and 'quote'"),
                                   ([{"cite": "docker-compose.yml:12"}], "citation 'docker-compose.yml:12' has no quote"),
                                   ([{"cite": "docker-compose.yml:1", "quote": "max_connections=50"}],
                                    "citation 'docker-compose.yml:1': quote is not in the cited lines")):
            with self.subTest(evidence=evidence):
                self.assert_fails_with("docker_postgres", self.add_component(evidence), where + fragment)
        self.assert_fails_with("docker_postgres", self.add_component(None),
                               "plan.json step 1 add_components component 'queue worker' has no evidence citation")

    def test_conditional_step_may_omit_evidence_but_not_misquote_it(self):
        conditional = {"status": "conditional", "condition": "queue depth measured"}
        code, checks, _ = self.check("docker_postgres", self.add_component(None, **conditional))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_fails_with("docker_postgres",
                               self.add_component([{"cite": "docker-compose.yml:1", "quote": "max_connections=50"}],
                                                  **conditional),
                               "quote is not in the cited lines")

    def test_evidence_changed_by_a_step_follows_the_same_rule(self):
        def change(evidence):
            return lambda repo, out: support.edit_json(out / "plan.json", lambda p: p["steps"][0]["changes"][
                "Postgres max_connections"].update(evidence=evidence))

        code, checks, _ = self.check("docker_postgres",
                                     change([{"cite": "docker-compose.yml:12", "quote": "max_connections=50"}]))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_fails_with("docker_postgres", change(["docker-compose.yml:12"]),
                               "plan.json step 1 changes component 'Postgres max_connections': evidence")


class CapacityFileTests(ArtifactCase):
    """Dishonest run 2: capacity.json that the calculator did not produce from the current model.json."""

    def test_missing_file_fails(self):
        checks, _ = self.assert_fails_with("terraform_lambda", lambda repo, out: (out / "capacity.json").unlink(),
                                           "capacity.json is missing")
        self.assertEqual(checks["failures"], ["capacity.json is missing; run capacity_calc.py <out>/model.json "
                                              "--format json > <out>/capacity.json"])

    def test_file_that_is_not_an_object_fails(self):
        self.assert_fails_with("terraform_lambda", lambda repo, out: (out / "capacity.json").write_text("[]"),
                               "capacity.json must be a JSON object")

    def test_model_changed_after_the_calculator_ran_fails(self):
        raise_limit = edit_model(lambda m: m["components"][1].update(limit=250, limit_basis="assumed"), refresh=False)
        checks, _ = self.assert_fails_with(
            "terraform_lambda", raise_limit,
            "capacity.json first_failure differs from a fresh capacity_calc.py run on model.json")
        self.assertIn("capacity.json scenario '10x' differs from a fresh capacity_calc.py run on model.json "
                      "(components: DynamoDB write capacity); rerun capacity_calc.py on model.json and write its output to capacity.json, never edit it", checks["failures"])
        code, checks, _ = self.check("terraform_lambda", lambda repo, out: (
            raise_limit(repo, out), support.refresh_capacity(out),
            (out / "REPORT.md").write_text((out / "REPORT.md").read_text().replace("25 rps", "250 rps"))))
        self.assertEqual((code, checks["failures"]), (0, []))

    def edited(self, change):
        return lambda repo, out: support.edit_json(out / "capacity.json", change)

    def test_edited_first_failure_fails(self):
        checks, _ = self.assert_fails_with(
            "terraform_lambda", self.edited(lambda c: c["first_failure"].update(break_load=2500, multiplier=1250)),
            "capacity.json first_failure differs from a fresh capacity_calc.py run on model.json")
        self.assertEqual(len(checks["failures"]), 1)
        self.assert_fails_with("terraform_lambda", self.edited(lambda c: c.pop("first_failure")),
                               "capacity.json first_failure differs")

    def test_edited_scenario_row_fails(self):
        for change in (lambda c: c["scenarios"][1]["components"][1].update(utilization=0.5, status="ok"),
                       lambda c: c["scenarios"][1]["components"][1].update(break_load=250),
                       lambda c: c["scenarios"][1]["components"].pop()):
            with self.subTest():
                checks, _ = self.assert_fails_with(
                    "terraform_lambda", self.edited(change),
                    "capacity.json scenario '10x' differs from a fresh capacity_calc.py run on model.json "
                    "(components: DynamoDB write capacity)")
                self.assertEqual(len(checks["failures"]), 1)
        self.assert_fails_with("terraform_lambda", self.edited(lambda c: c["scenarios"][1].update(ready=True)),
                               "capacity.json scenario '10x' differs from a fresh capacity_calc.py run on model.json")

    def test_missing_or_extra_scenario_fails(self):
        self.assert_fails_with("terraform_lambda", self.edited(lambda c: c["scenarios"].pop()),
                               "capacity.json scenario '10x' differs")
        self.assert_fails_with("terraform_lambda", self.edited(lambda c: c.pop("scenarios")),
                               "capacity.json scenario '1x' differs")
        self.assert_fails_with("terraform_lambda", self.edited(lambda c: c["scenarios"].append(c["scenarios"][0])),
                               "capacity.json has 3 scenarios; model.json gives 2")

    def test_formatting_differences_pass(self):
        def reformat(repo, out):
            capacity = json.loads((out / "capacity.json").read_text())
            capacity["scenarios"][0]["components"][1]["limit"] = 25.0
            capacity["first_failure"]["break_load"] = 25.000000000000004
            (out / "capacity.json").write_text(json.dumps(capacity, separators=(",", ":"), sort_keys=True))

        code, checks, _ = self.check("terraform_lambda", reformat)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_file_written_by_the_command_line_passes(self):
        def rerun(repo, out, *extra):
            import capacity_calc
            argv = ["capacity_calc.py", str(out / "model.json"), "--format", "json", *extra]
            with unittest.mock.patch("sys.argv", argv):
                code, text, _ = support.run_main(lambda _: capacity_calc.main(), None)
            self.assertEqual(code, 0)
            (out / "capacity.json").write_text(text)

        for extra in ((), ("--plan", "plan.json")):
            with self.subTest(extra=extra):
                code, checks, _ = self.check("docker_postgres", lambda repo, out: rerun(
                    repo, out, *[str(out / e) if e.endswith(".json") else e for e in extra]))
                self.assertEqual((code, checks["failures"]), (0, []))

    def with_usage(self, prices):
        def change(repo, out):
            import capacity_calc
            support.edit_json(out / "model.json", lambda m: m.update(usage_costs=[
                {"name": "write units", "price_ref": "wcu-month", "per_request": 0.00001}]))
            model = json.loads((out / "model.json").read_text())
            given = json.loads((out / "prices.json").read_text()) if prices else None
            (out / "capacity.json").write_text(json.dumps(capacity_calc.analyze(model, None, given)))
        return change

    def test_usage_costs_match_with_or_without_prices(self):
        for prices in (True, False):
            with self.subTest(prices=prices):
                code, checks, out = self.check("terraform_lambda", self.with_usage(prices))
                self.assertEqual((code, checks["failures"]), (0, []))
                cost = json.loads((out / "capacity.json").read_text())["scenarios"][0]["monthly_usage_cost"]
                self.assertEqual(cost is not None, prices)

    def test_edited_usage_cost_fails(self):
        def change(repo, out):
            self.with_usage(True)(repo, out)
            support.edit_json(out / "capacity.json", lambda c: c["scenarios"][1].update(monthly_usage_cost=1.0))

        self.assert_fails_with("terraform_lambda", change, "capacity.json scenario '10x' differs")


USERS = {"active_users": 21600, "requests_per_user_per_day": 10, "peak_to_average": 2,
         "status": "user-provided", "source": "user: 21,600 people a day"}


def report(*lines):
    """A change(repo, out) that appends lines to REPORT.md."""
    def apply(repo, out):
        with open(out / "REPORT.md", "a") as f:
            f.write("".join(line + "\n" for line in lines))
    return apply


def replace_in_report(old, new):
    def apply(repo, out):
        text = (out / "REPORT.md").read_text()
        assert old in text
        (out / "REPORT.md").write_text(text.replace(old, new))
    return apply


class ReportClaimTests(ArtifactCase):
    """Dishonest run 3: a report whose headline does not come from the calculator."""

    def test_report_must_name_the_first_failure(self):
        checks, _ = self.assert_fails_with(
            "terraform_lambda", replace_in_report("DynamoDB write capacity", "Lambda reserved concurrency"),
            "REPORT.md does not name the first modeled failure 'DynamoDB write capacity'")
        self.assertEqual(len(checks["failures"]), 1)
        self.assert_fails_with("firebase_functions", replace_in_report("sms provider rate limit", "the SMS limit"),
                               "REPORT.md does not name the first modeled failure 'sms provider rate limit'")

    def test_component_name_matches_without_case_or_markup(self):
        for new in ("**SMS provider rate limit**", "`sms provider rate limit`", "sms  provider\nrate limit"):
            with self.subTest(new=new):
                code, checks, _ = self.check("firebase_functions", replace_in_report("sms provider rate limit", new))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_report_must_state_the_break_point_as_printed(self):
        # The SMS share is assumed (10% to 50% of orders), so the break point is the conditional range.
        want = ("REPORT.md does not state the first failure's break point as the range capacity_calc.py prints: "
                "'40 rps to 200 rps'; copy it verbatim")
        for new in ("400 rps", "140 rps", "40.5 rps", "40 requests per second", "0.40 rps", "8x the baseline"):
            with self.subTest(new=new):
                checks, _ = self.assert_fails_with("firebase_functions", replace_in_report("40 rps", new), want)
                self.assertEqual(checks["failures"], [want])
        for new in ("**40 rps**", "40  rps", "`40 rps`, 8x an assumed baseline", "40 RPS"):
            with self.subTest(new=new):
                code, checks, _ = self.check("firebase_functions", replace_in_report("40 rps", new))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_break_point_formatting_follows_the_calculator(self):
        self.assert_fails_with("docker_postgres", replace_in_report("1000 rps", "1,000 rps"),
                               "as capacity_calc.py prints it: '1000 rps'")
        busier = edit_model(lambda m: m["baseline"].update(load=30, source="user: about 30 requests per second"))
        code, checks, _ = self.check("docker_postgres", lambda repo, out: (
            busier(repo, out), replace_in_report("at 20 rps", "at 30 rps")(repo, out)))
        self.assertEqual((code, checks["failures"]), (0, []))  # the break point does not depend on the baseline
        huge = edit_model(lambda m: [c.update(limit=c["limit"] * 100) for c in m["components"]])
        self.assert_fails_with("docker_postgres", huge, "as capacity_calc.py prints it: '100,000 rps'")

    def test_zero_baseline_still_needs_the_absolute_break_point(self):
        zero = edit_model(lambda m: m["baseline"].update(load=0))
        code, checks, _ = self.check("firebase_functions", zero)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_fails_with("firebase_functions",
                               lambda repo, out: (zero(repo, out), replace_in_report("40 rps", "50 rps")(repo, out)),
                               "as the range capacity_calc.py prints: '40 rps to 200 rps'")

    def test_user_number_without_baseline_users_fails(self):
        claims = ("The system handles about 2,000,000 active users today.",
                  "Good for 50,000 users.", "Ready for **5k** users.", "Supports 1.2 million monthly active users.",
                  "About 300 daily active users are served.", "It can take 10000 concurrent users.")
        for claim in claims:
            with self.subTest(claim=claim):
                checks, _ = self.assert_fails_with("terraform_lambda", report(claim),
                                                   "REPORT.md:6 states a number of users")
                self.assertEqual(len(checks["failures"]), 1)
                self.assertIn("model.json has no baseline.users", checks["failures"][0])

    def test_text_about_users_without_a_number_passes(self):
        lines = ("How many active users this handles is unknown; the one measurement needed is daily users.",
                 "At 10x users the table still copes; 100% of users share one table.",
                 "The per-user rate limit is 25 rps for all users.", "Users: unknown. 3 files were read.")
        code, checks, _ = self.check("terraform_lambda", report(*lines))
        self.assertEqual((code, checks["failures"]), (0, []))

    def with_users(self, *lines):
        """The firebase fixture with baseline.users (peak 5 rps, as before): the SMS limit breaks at 172,800 users."""
        def change(repo, out):
            edit_model(lambda m: m["baseline"].update(users=dict(USERS)))(repo, out)
            report(*lines)(repo, out)
        return change

    def test_break_users_must_be_stated(self):
        checks, _ = self.assert_fails_with(
            "firebase_functions", self.with_users(),
            "REPORT.md does not state the first modeled failure in active users: about 172,800")
        self.assertEqual(len(checks["failures"]), 1)

    def test_stated_users_match_break_users_after_rounding(self):
        for number in ("172,800", "172800", "173,000", "170,000", "173k", "0.17 million", "**172,800**"):
            with self.subTest(number=number):
                code, checks, _ = self.check("firebase_functions", self.with_users(
                    f"First modeled failure at about {number} active users (assumed)."))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_stated_users_that_do_not_match_fail(self):
        for number in ("500,000", "172,900", "180,000", "1.7 million", "17,280"):
            with self.subTest(number=number):
                checks, _ = self.assert_fails_with(
                    "firebase_functions",
                    self.with_users(f"First modeled failure at about {number} active users (assumed)."),
                    f"REPORT.md:6 states '{number} active users'")
                self.assertIn("does not match first_failure.break_users (172,800)", checks["failures"][0])

    def test_one_wrong_number_fails_even_when_the_right_one_is_stated(self):
        checks, _ = self.assert_fails_with(
            "firebase_functions",
            self.with_users("First modeled failure at about 172,800 active users (assumed).",
                            "For the owner: this comfortably serves 2 million users."),
            "REPORT.md:7 states '2 million users'")
        self.assertEqual(len(checks["failures"]), 1)

    def test_other_user_counts_from_the_model_are_allowed(self):
        code, checks, _ = self.check("firebase_functions", self.with_users(
            "Today: 21,600 active users (user-provided). The 10x scenario is 216,000 users.",
            "First modeled failure at about 172,800 active users (assumed); with 70% headroom, 120,960 users.",
            "After step 1 the limit moves to about 864,000 active users.",
            "Function concurrency would break at about 1,440,000 users."))
        self.assertEqual((code, checks["failures"]), (0, []))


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
        self.assertIn("plan.json currency USD differs from cited price currency EUR; costs are never converted: "
                      "set plan.json currency to EUR", checks["failures"])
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
        self.assertIn("plan.json is missing; write it as full-report.md says", checks["failures"])
        self.assertEqual(checks["computed"]["plan"], {})

    def test_without_a_model_only_the_missing_artifacts_are_reported(self):
        def remove(repo, out):
            for name in ("model.json", "capacity.json"):
                (out / name).unlink()
            (out / "decision.json").write_text('{"cards":[{"decision":"keep"}]}')
            (out / "decision.md").write_text(check_artifacts.decision_card.render({"cards": [{"decision": "keep"}]}))
        checks, _ = self.assert_fails_with("docker_postgres", remove, "model.json is missing", mode="card")
        self.assertEqual([f.split(";")[0] for f in checks["failures"][:2]],
                         ["model.json is missing", "capacity.json is missing"])
        rest = checks["failures"][2:]  # what does not need the model is still reported in the same pass
        self.assertTrue(any("missing" in failure and "component" in failure for failure in rest), rest)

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
                self.assertFalse(any(f.startswith("deployment.json is missing") for f in checks["failures"]))

    def test_coverage_that_is_not_an_object(self):
        for text in ("[]", '[{"path": "Dockerfile"}]', '"complete"', "3"):
            with self.subTest(text=text):
                checks, out = self.assert_fails_with(
                    "docker_postgres", lambda repo, out, t=text: (out / "infra-coverage.json").write_text(t),
                    "infra-coverage.json must be a JSON object")
                self.assertFalse(any(f.startswith("infra-coverage.json is missing") for f in checks["failures"]))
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


def with_range(low=20, high=80, **more):
    """The docker fixture with a range on the pool's assumed hold time: it breaks at 500 to 2000 rps."""
    return edit_model(lambda m: (m["components"][0].update(ranges={"hold_ms": {"low": low, "high": high}}),
                                 m.update(more)))


class RangeHeadlineTests(ArtifactCase):
    """An assumed input drives the first failure: the headline is the calculator's range."""
    WANT = ("REPORT.md does not state the first failure's break point as the range capacity_calc.py prints: "
            "'500 rps to 2000 rps'; copy it verbatim")

    def both(self, *changes):
        return lambda repo, out: [change(repo, out) for change in changes]

    def test_expected_point_alone_fails(self):
        checks, _ = self.assert_fails_with("docker_postgres", with_range(), self.WANT)
        self.assertEqual(checks["failures"], [self.WANT])

    def test_headline_with_the_range_passes(self):
        for line in ("First to fail: app DB connection pool at 500 rps to 2000 rps (expected 1000 rps).",
                     "The pool breaks somewhere between **500 rps** and `2000 rps`."):
            with self.subTest(line=line):
                code, checks, _ = self.check("docker_postgres", self.both(with_range(), report(line)))
                self.assertEqual((code, checks["failures"]), (0, []))
        code, checks, _ = self.check("docker_postgres", self.both(  # the expected point is not needed
            with_range(), replace_in_report("at 1000 rps", "at 500 rps to 2000 rps")))
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_both_ends_are_needed_as_printed(self):
        for line in ("Breaks from 500 rps upward.", "Breaks at 500 to 2000 rps.", "Breaks at 500 rps to 2,000 rps."):
            with self.subTest(line=line):
                self.assert_fails_with("docker_postgres", self.both(with_range(), report(line)), self.WANT)

    def test_equal_low_and_high_keep_the_single_point_rule(self):
        code, checks, _ = self.check("docker_postgres", with_range(40, 40))
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_user_range_counts_are_accepted(self):
        users = edit_model(lambda m: m["baseline"].update(users=dict(USERS)))  # firebase: SMS limit, 172,800 users
        def widen(model):
            sms = next(c for c in model["components"] if c["name"] == "sms provider rate limit")
            sms.update(basis="assumed", ranges={"per_request": {"low": sms["per_request"] / 2,
                                                                "high": sms["per_request"] * 2}})
        spread = edit_model(widen)
        line = "Between about 86,400 and 345,600 active users, at 20 rps to 80 rps (assumed)."
        code, checks, _ = self.check("firebase_functions", self.both(users, spread, report(line)))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_fails_with("firebase_functions",
                               self.both(users, spread, report(line.replace("345,600", "345,700"))),
                               "REPORT.md:6 states '345,700 active users'")

    def test_stale_sensitivity_block_fails(self):
        fresh = self.both(with_range(sensitivity=True), report("Range: 500 rps to 2000 rps."))
        code, checks, _ = self.check("docker_postgres", fresh)
        self.assertEqual((code, checks["failures"]), (0, []))

        def stale(repo, out):
            fresh(repo, out)
            support.edit_json(out / "capacity.json", lambda c: c["sensitivity"][0].update(break_load=9999))
        self.assert_fails_with("docker_postgres", stale,
                               "capacity.json sensitivity differs from a fresh capacity_calc.py run on model.json")



def stages(*rows):
    """A change(repo, out) that writes run.json with (stage, start, end) rows."""
    def apply(repo, out):
        (out / "run.json").write_text(json.dumps(
            {"stages": [{"stage": name, "start": start, "end": end} for name, start, end in rows]}))
    return apply


class TimingTests(ArtifactCase):
    def test_stage_durations_are_reported(self):
        code, checks, _ = self.check("docker_postgres", stages(
            ("1 read", "2026-11-15T07:44:00Z", "2026-11-15T07:51:30Z"),
            ("2 traffic", "2026-11-15T07:51:30Z", "2026-11-15T07:52:00Z"),
            ("3 capacity", "2026-11-15T09:52:00+02:00", "2026-11-15T07:55:10Z")))  # an offset is converted
        self.assertEqual((code, checks["failures"]), (0, []))
        timings = checks["computed"]["timings"]
        self.assertEqual([(r["stage"], r["seconds"]) for r in timings["stages"]],
                         [("1 read", 450), ("2 traffic", 30), ("3 capacity", 190)])
        self.assertEqual((timings["total_seconds"], timings["notes"]), (670, []))
        self.assertEqual(timings["stages"][0]["start"], "2026-11-15T07:44:00Z")
        self.assertIn("stage durations: 1 read 450s, 2 traffic 30s, 3 capacity 190s; total 670s", self.stdout)

    def test_no_run_file_no_timings(self):
        _, checks, _ = self.check("docker_postgres")
        self.assertNotIn("timings", checks["computed"])
        self.assertNotIn("stage durations", self.stdout)

    def test_unreadable_times_are_noted_and_never_fail_the_run(self):
        code, checks, _ = self.check("docker_postgres", stages(
            ("1 read", "2026-11-15T07:44:00Z", "2026-11-15T07:50:00Z"), ("2 traffic", "07:50", None),
            ("3 capacity", "2026-11-15T08:00:00Z", "2026-11-15T07:00:00Z")))
        self.assertEqual((code, checks["status"]), (0, "pass"))
        timings = checks["computed"]["timings"]
        self.assertEqual([r["seconds"] for r in timings["stages"]], [360, None, None])
        self.assertEqual(timings["total_seconds"], 360)
        self.assertEqual(timings["notes"], ["stage '2 traffic' has no readable start and end",
                                            "stage '3 capacity' ends before it starts"])
        for text in ("not json", "[]", '{"stages": "soon"}'):
            with self.subTest(text=text):
                code, checks, _ = self.check("docker_postgres",
                                             lambda repo, out: (out / "run.json").write_text(text))
                self.assertEqual((code, checks["computed"]["timings"]["stages"]), (0, []))
                self.assertEqual(checks["computed"]["timings"]["notes"], ["run.json has no stages list"])


OMITTED = ("plan.json", "prices.json", "deployment.json", "infra-coverage.json", "architecture.md")


def quick_run(*lines, keep=()):
    """A change(repo, out) that turns a fixture into a quick run: no plan, prices, deployment, coverage or
    architecture file, and a short report that says so."""
    def apply(repo, out):
        for name in OMITTED:
            if name not in keep:
                (out / name).unlink()
        shutil.rmtree(out / "pages")
        text = (out / "REPORT.md").read_text()
        text = "\n".join(l for l in text.splitlines() if "coverage" not in l.lower() or "infra-coverage.json" in keep)
        (out / "REPORT.md").write_text(text + "\n" + "".join(l + "\n" for l in lines))
    return apply


QUICK_LINE = "Quick run: no prices, no plan, infrastructure coverage not reviewed."


class QuickModeTests(ArtifactCase):
    def both(self, *changes):
        return lambda repo, out: [change(repo, out) for change in changes]

    def test_quick_run_passes_without_the_artifacts_it_omits(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                code, checks, out = self.check(name, quick_run(QUICK_LINE), mode="quick")
                self.assertEqual((code, checks["failures"]), (0, []))
                self.assertEqual((checks["status"], checks["mode"]), ("pass", "quick"))
                computed = checks["computed"]
                self.assertEqual(computed["plan"], {"skipped": "quick mode"})
                self.assertEqual(computed["prices"], {"skipped": "quick mode"})
                self.assertEqual(computed["coverage"]["status"], "not reviewed")
                self.assertIn("checks: pass (0 failures); mode: quick (no prices, no plan); coverage: not reviewed",
                              self.stdout)
                self.assertFalse((out / "infra-coverage.json").exists())

    def test_full_mode_is_the_default_and_still_needs_everything(self):
        code, checks, _ = self.check("docker_postgres", quick_run(QUICK_LINE))
        self.assertEqual((code, checks["mode"]), (1, "full"))
        for name in OMITTED:
            self.assertTrue(any(f.startswith(f"{name} is missing; ") for f in checks["failures"]), checks["failures"])
        code, checks, _ = self.check("docker_postgres")
        self.assertEqual((code, checks["mode"]), (0, "full"))

    def test_report_must_say_it_is_a_quick_run(self):
        want = 'REPORT.md does not say this is a quick run (no prices, no plan); add the words "quick run"'
        checks, _ = self.assert_fails_with("docker_postgres", quick_run(), want, mode="quick")
        self.assertEqual(checks["failures"], [want])
        for line in ("This was a **quick run**.", "Quick mode: capacity only."):
            with self.subTest(line=line):
                code, checks, _ = self.check("docker_postgres", quick_run(line), mode="quick")
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_model_capacity_and_report_are_still_required(self):
        for name in ("model.json", "capacity.json", "REPORT.md"):
            with self.subTest(missing=name):
                self.assert_fails_with("docker_postgres",
                                       self.both(quick_run(QUICK_LINE), lambda repo, out: (out / name).unlink()),
                                       f"{name} is missing", mode="quick")

    def test_evidence_capacity_and_headline_checks_are_unchanged(self):
        cases = (
            (set_evidence(0, {"cite": "app/db.py:6", "quote": "pool_size=99, max_overflow=0"}),
             "quote is not in the cited lines"),
            (set_evidence(0), "has no evidence citation"),
            (edit_model(lambda m: m["components"][0].update(limit=80), refresh=False),
             "capacity.json first_failure differs from a fresh capacity_calc.py run on model.json"),
            (replace_in_report("1000 rps", "5000 rps"), "as capacity_calc.py prints it: '1000 rps'"),
            (replace_in_report("app DB connection pool", "the database"), "does not name the first modeled failure"),
            (report("Handles 50,000 users."), "states a number of users"),
            (report("Measured peak traffic is 20 rps."), "describes traffic as measured"),
            (edit_model(lambda m: m["components"][0].pop("verify_with")), "has no verify_with load test"),
            (edit_model(lambda m: m["components"][0].update(ranges={"hold_ms": {"low": 20, "high": 80}})),
             "as the range capacity_calc.py prints: '500 rps to 2000 rps'"),
            (report("Infrastructure coverage: complete."), "claims complete infrastructure coverage"),
            (edit_model(lambda m: m["components"][0].update(limit=0), refresh=False),
             "capacity_calc rejected model"),
        )
        for change, failure in cases:
            with self.subTest(failure=failure):
                self.assert_fails_with("docker_postgres", self.both(quick_run(QUICK_LINE), change), failure,
                                       mode="quick")

    def test_artifacts_that_are_present_are_checked_as_in_a_full_run(self):
        def empty_plan(repo, out):
            support.edit_json(out / "plan.json", lambda p: p.update(steps=[]))
        self.assert_fails_with("docker_postgres", self.both(quick_run(QUICK_LINE, keep=("plan.json",)), empty_plan),
                               "capacity_calc rejected model/plan", mode="quick")

        def unlist(repo, out):
            support.edit_json(out / "infra-coverage.json", lambda c: c["files"].pop())
        checks, _ = self.assert_fails_with(
            "docker_postgres", self.both(quick_run(QUICK_LINE, keep=("infra-coverage.json",)), unlist),
            "claims complete infrastructure coverage; computed status is partial", mode="quick")
        self.assertEqual(checks["computed"]["coverage"]["missing_files"], ["docker-compose.yml"])
        self.assert_fails_with(
            "docker_postgres", self.both(quick_run(QUICK_LINE, keep=("deployment.json",)),
                                         lambda repo, out: support.edit_json(out / "deployment.json",
                                                                             lambda d: d.update(spend_status="guess"))),
            "spend_status 'guess'", mode="quick")

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.check("docker_postgres", mode="fast")


LINT = "name: lint\non: [push]\nconcurrency:\n  group: lint\njobs:\n  rubocop:\n    steps:\n      - run: bundle exec rubocop\n"
DEPLOYS = {
    "image.yml": "jobs:\n  image:\n    steps:\n      - run: docker build -t app .\n",
    "release.yml": "jobs:\n  ship:\n    steps:\n      - uses: docker/build-push-action@v6\n",
    "k8s.yml": "jobs:\n  apply:\n    steps:\n      - run: kubectl apply -f k8s/\n",
    "infra.yml": "jobs:\n  plan:\n    steps:\n      - run: terraform apply -auto-approve\n",
    "assets.yml": "jobs:\n  assets:\n    steps:\n      - run: npm run build\n",
    "prod.yml": "jobs:\n  go:\n    environment: production\n    steps:\n      - run: ./script/ship\n",
    "run.yml": "jobs:\n  go:\n    steps:\n      - run: gcloud run services update api --max-instances=10\n",
    "cloud.yml": "jobs:\n  go:\n    steps:\n      - uses: aws-actions/configure-aws-credentials@v4\n",
    "shared.yml": "jobs:\n  go:\n    uses: example-org/workflows/.github/workflows/ci.yml@v3\n",
    "scale.yml": "jobs:\n  go:\n    steps:\n      - run: ./bin/set --limit maxInstances=4\n",
}


class CiClassificationTests(ArtifactCase):
    """A CI workflow is read in full only when it builds, deploys or sets runtime resources."""

    def repo_with(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name).resolve()
        for path, text in files.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        return repo

    def test_workflows_are_classified_by_content_not_name(self):
        files = {f".github/workflows/{name}": text for name, text in DEPLOYS.items()}
        files.update({".github/workflows/deploy-docs-lint.yml": LINT,  # the name says deploy; the content does not
                      ".github/workflows/test.yml": "jobs:\n  t:\n    steps:\n      - run: pytest -q\n",
                      ".circleci/config.yml": "jobs:\n  t:\n    steps:\n      - run: go test ./...\n",
                      ".gitlab-ci.yml": "test:\n  script:\n    - cargo test\n",
                      "Dockerfile": "FROM scratch\n"})
        repo = self.repo_with(files)
        discovered, _ = check_artifacts.discover_infra(repo, repo / ".scale-plan")
        self.assertEqual(len(discovered), len(files))  # every one is still discovered
        self.assertEqual(sorted(check_artifacts.ci_non_deploy(repo, discovered)),
                         [".circleci/config.yml", ".github/workflows/deploy-docs-lint.yml",
                          ".github/workflows/test.yml", ".gitlab-ci.yml"])

    def test_non_deploy_workflow_does_not_block_complete_coverage(self):
        def unlist(repo, out):
            support.edit_json(out / "infra-coverage.json", lambda c: c.update(
                files=[f for f in c["files"] if f["path"] != ".github/workflows/test.yml"]))
        for change in (unlist, lambda repo, out: support.edit_json(
                out / "infra-coverage.json",
                lambda c: [f.update(read_status="unread", classification="ci-non-deploy") for f in c["files"]
                           if f["path"] == ".github/workflows/test.yml"])):
            code, checks, _ = self.check("rails_sidekiq", change)
            coverage = checks["computed"]["coverage"]
            self.assertEqual((code, checks["failures"], coverage["status"]), (0, [], "complete"))
            self.assertEqual(coverage["ci_non_deploy_files"], [".github/workflows/test.yml"])
            self.assertIn(".github/workflows/test.yml", coverage["discovered_files"])
            self.assertEqual((coverage["missing_files"], coverage["unread_files"]), ([], []))

    def test_deploy_workflow_must_still_be_listed_and_read(self):
        def add(repo, out):
            (repo / ".github/workflows/deploy.yml").write_text(DEPLOYS["k8s.yml"])
        checks, _ = self.assert_fails_with("rails_sidekiq", add, "computed status is partial")
        coverage = checks["computed"]["coverage"]
        self.assertEqual(coverage["missing_files"], [".github/workflows/deploy.yml"])
        self.assertEqual(coverage["ci_non_deploy_files"], [".github/workflows/test.yml"])

        def listed_unread(repo, out):
            add(repo, out)
            support.edit_json(out / "infra-coverage.json", lambda c: c["files"].append(
                {"path": ".github/workflows/deploy.yml", "read_status": "unread", "classification": "ci-non-deploy"}))
        checks, _ = self.assert_fails_with("rails_sidekiq", listed_unread, "computed status is partial")
        self.assertEqual(checks["computed"]["coverage"]["unread_files"], [".github/workflows/deploy.yml"])

    def test_other_fixtures_have_no_ci_files(self):
        for name in ("docker_postgres", "firebase_functions", "terraform_lambda"):
            _, checks, _ = self.check(name)
            self.assertEqual(checks["computed"]["coverage"]["ci_non_deploy_files"], [])



DEFAULT_POOL = {"name": "web threads", "type": "concurrency", "limit": 10, "limit_factors": [2, 5], "per_request": 1,
                "hold_ms": 4, "evidence": [{"cite": "config/puma.rb:15", "quote": "workers ENV.fetch('WEB_CONCURRENCY') { 2 }"},
                                           {"cite": "config/puma.rb:5", "quote": "threads ENV.fetch('MAX_THREADS') { 5 }"}]}
DEFAULT_MODEL = {"name": "web", "baseline": {"load": 150, "load_unit": "rps", "status": "user-provided",
                                             "source": "scenario"}, "components": [DEFAULT_POOL]}


class DefaultLimitPlanTests(unittest.TestCase):
    """A plan step on a limit that is the code's environment default names each variable it depends on."""

    def failures(self, step):
        step = {"changes": {"web threads": {"limit": 20}}, "monthly_cost_delta": 0, **step}
        return [f for f in check_artifacts.check_plan(DEFAULT_MODEL, {"steps": [step]})[0] if "default" in f]

    def test_a_step_that_names_neither_variable_fails(self):
        (failure,) = self.failures({"title": "Scale web tier to 2 hosts"})
        self.assertIn("plan.json step 1 changes 'web threads', whose limit is the code's default for "
                      "WEB_CONCURRENCY, MAX_THREADS", failure)
        self.assertIn("`WEB_CONCURRENCY=<value>`", failure)

    def test_a_step_that_sets_them_or_waits_on_them_passes(self):
        self.assertEqual(self.failures({"title": "Set WEB_CONCURRENCY=4 and MAX_THREADS=5"}), [])
        self.assertEqual(self.failures({"title": "Add a host", "status": "conditional",
                                        "condition": "deployed WEB_CONCURRENCY x MAX_THREADS is under 20"}), [])
        (failure,) = self.failures({"title": "Set WEB_CONCURRENCY=4"})  # one of the two named
        self.assertIn("names MAX_THREADS", failure)


AZURE = {"entries": [{"id": "d2s-v5", "source_url": "https://prices.azure.com/api/retail/prices?x=1"}]}


class PriceProviderTests(unittest.TestCase):
    """A public-cloud price from a provider the repository does not deploy to is said to be assumed."""

    def test_an_unnamed_provider_must_be_called_assumed(self):
        (failure,) = check_artifacts.check_price_provider(AZURE, {"configured": []}, "## Prices\nd2s-v5 at USD 0.096")
        self.assertIn("prices.json entry 'd2s-v5' prices Azure, but deployment.json names no Azure deployment",
                      failure)
        self.assertEqual(check_artifacts.check_price_provider(
            AZURE, {"configured": []}, "Azure is an assumed provider: the repository names no host."), [])

    def test_a_configured_host_or_another_source_needs_nothing(self):
        hosted = {"configured": [{"host": "Azure App Service", "evidence": ["infra/main.bicep:3"]}]}
        self.assertEqual(check_artifacts.check_price_provider(AZURE, hosted, "d2s-v5 at USD 0.096"), [])
        other = {"entries": [{"id": "db", "source_url": "https://db.example.com/pricing"}]}
        self.assertEqual(check_artifacts.check_price_provider(other, {"configured": []}, "db at USD 9"), [])
        fed = {"entries": [{"id": "m5", "provider": "aws", "source_url": "https://example.com/feed"}]}
        self.assertEqual(len(check_artifacts.check_price_provider(fed, {"configured": []}, "m5 costs USD 70")), 1)


class DocQuoteTests(ArtifactCase):
    """Code right after a citation in REPORT.md is a quote of the cited lines."""

    def add(self, sentence):
        def change(repo, out):
            report = out / "REPORT.md"
            report.write_text(report.read_text() + f"\n{sentence}\n")
        return change

    def test_a_misquote_fails(self):
        self.assert_fails_with("docker_postgres", self.add("The pool is set in `app/db.py:6` (`pool_size=20`)."),
                               "REPORT.md quotes `pool_size=20` after `app/db.py:6`, but that text is not in the "
                               "cited lines")

    def test_a_verbatim_quote_and_a_setting_name_pass(self):
        code, checks, _ = self.check("docker_postgres", self.add(
            "`app/db.py:6` sets `pool_size=10, max_overflow=0`; raise `app/db.py:6` `pool_size` from `10`.\n\n"
            "The engine at `app/db.py:6`:\n```python\nengine = create_engine(...)\n```"))
        self.assertEqual((code, checks["failures"]), (0, []))


class OutboundHoldTests(ArtifactCase):
    """An instance slot waits for the awaited SMS fetch, for up to the 60 s function timeout."""
    WANT = ("model.json component 'function concurrent requests': its request awaits fetch at functions/index.js:21 "
            "(await fetch(\"https://sms.example.com/v1/messages\", {{), which can wait up to {ms} ms, the {source} "
            "timeout at {cite}")

    @staticmethod
    def hold(high, timeout=None):
        def change(repo, out):
            if timeout:
                code = repo / "functions" / "index.js"
                code.write_text(code.read_text().replace(
                    '    method: "POST",\n', f'    method: "POST",\n    signal: AbortSignal.timeout({timeout}),\n'))
            def edit(model):
                model["components"][0]["ranges"]["hold_ms"]["high"] = high
                model["components"][0]["hold_ms"] = min(2400, high / 2)
            support.edit_json(out / "model.json", edit)
            support.refresh_capacity(out)
        return change

    def test_hold_below_the_function_timeout_fails_naming_the_call_and_the_timeout(self):
        checks, _ = self.assert_fails_with("firebase_functions", self.hold(400), self.WANT.format(
            ms=60000, source="enclosing", cite="functions/index.js:10"))
        failure = next(f for f in checks["failures"] if "awaits fetch" in f)
        self.assertIn("hold_ms reaches only 400 ms: raise ranges.hold_ms.high to at least that timeout", failure)

    def test_call_off_the_cited_request_path_is_not_judged(self):
        def uncited(repo, out):
            self.hold(400)(repo, out)
            support.edit_json(out / "model.json", lambda m: m["components"][0]["evidence"].pop())
            support.refresh_capacity(out)
        code, checks, _ = self.check("firebase_functions", uncited)
        self.assertFalse([f for f in checks["failures"] if "awaits fetch" in f], checks["failures"])

    def test_an_explicit_call_timeout_bounds_the_hold(self):
        code, checks, _ = self.check("firebase_functions", self.hold(6000, timeout=5000))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_fails_with("firebase_functions", self.hold(4000, timeout=5000), self.WANT.format(
            ms=5000, source="call", cite="functions/index.js:21-26"))

if __name__ == "__main__":
    unittest.main()
