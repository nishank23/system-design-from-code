"""render_report on the fixtures: the page is self-contained, every number is labelled and unknown stays unknown."""
import json
import re
import tempfile
import unittest

import support
import capacity_calc
import check_artifacts
import render_report

# Anything that would make a browser fetch or run something.
EXTERNAL = re.compile(r"<script|<link|<img|<iframe|\bsrc=|\bhref=|url\(|@import", re.I)
LABELLED = re.compile(r'<span class="num">[^<]*</span> <span class="tag">[^<]+</span>')
USERS = {"active_users": 5000, "requests_per_user_per_day": 20, "peak_to_average": 3,
         "status": "measured", "source": "analytics export"}


def page(name, checks=None, **changed):
    """The page for one fixture's artifacts; keyword arguments replace an artifact."""
    art = {key: support.artifact(name, f"{key}.json") for key in ("capacity", "plan", "prices")}
    art.update(changed)
    return render_report.render(art["capacity"], art["plan"], art["prices"], checks)


def checked(case, name):
    """Run the checker, then the renderer, on a copy of a fixture; return (out, page text)."""
    repo, out = support.workspace(case, name)
    support.run_main(check_artifacts.main, ["--repo", str(repo), "--out", str(out), "--since", support.SINCE])
    code, stdout, _ = support.run_main(render_report.main, [str(out)])
    case.assertEqual(code, 0)
    case.assertEqual(stdout.strip(), str(out / "report.html"))
    return out, (out / "report.html").read_text()


def users_model():
    model = support.artifact("firebase_functions", "model.json")
    for key in ("load", "status", "source"):
        del model["baseline"][key]
    model["baseline"]["users"] = dict(USERS)
    return model


def usage_model():
    model = support.artifact("terraform_lambda", "model.json")
    model["usage_costs"] = [{"name": "table writes", "price_ref": "write", "per_request": 1}]
    return model


USAGE_PRICES = {"entries": [{"id": "write", "unit_price": 0.001, "currency": "USD"},
                            {"id": "wcu-month", "unit_price": 0.5, "currency": "USD"}]}


class PageTests(unittest.TestCase):
    def test_every_fixture_renders_one_self_contained_page(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                _, text = checked(self, name)
                self.assertIsNone(EXTERNAL.search(text))
                self.assertIn('name="viewport"', text)
                self.assertIn("prefers-color-scheme:dark", text)
                self.assertEqual(text.count("<style>"), 1)

    def test_first_failure_and_its_break_point_lead(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                failure = support.artifact(name, "capacity.json")["first_failure"]
                text = page(name)
                hero = text[text.index("<h2>First failure</h2>"):text.index("<h2>Utilisation by scenario</h2>")]
                self.assertIn(failure["component"], hero)
                self.assertIn(capacity_calc.fmt_point(failure["break_load"], failure["break_load_unit"]), hero)
                self.assertIn(f"{failure['status']} · {failure['multiplier_basis']}", hero)

    def test_every_number_carries_a_label(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                _, text = checked(self, name)
                self.assertGreater(text.count('class="num"'), 10)
                self.assertEqual(text.count('class="num"'), len(LABELLED.findall(text)))

    def test_page_text_is_escaped(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        capacity["name"] = "<script>alert(1)</script>"
        text = page("docker_postgres", capacity=capacity)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)


class BarTests(unittest.TestCase):
    def test_one_bar_per_component_and_scenario(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        rows = sum(len(s["components"]) for s in capacity["scenarios"])
        self.assertEqual(page("docker_postgres").count('class="bar"'), rows)

    def test_fail_state_fills_the_bar(self):
        text = page("docker_postgres")  # the pool is at 200% of its limit at 100x
        self.assertIn('class="fill fail" style="width:100.0%"', text)
        self.assertIn('<span class="num">200%</span>', text)
        self.assertIn('<span class="badge fail">FAIL</span>', text)
        self.assertIn('class="fill ok" style="width:2.0%"', text)

    def test_warn_state(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        capacity["scenarios"][0]["components"][0].update(utilization=0.8, status="warn")
        text = page("docker_postgres", capacity=capacity)
        self.assertIn('class="fill warn" style="width:80.0%"', text)
        self.assertIn('<span class="badge warn">WARN</span>', text)
        self.assertIn('class="mark" style="left:70.0%"', text)

    def test_break_users_only_with_baseline_users(self):
        self.assertNotIn("active users", page("firebase_functions"))
        capacity = capacity_calc.analyze(users_model())
        text = page("firebase_functions", capacity=capacity)
        expected = f"{capacity['first_failure']['break_users']:,.0f} active users"
        self.assertIn(expected, text[:text.index("<h2>Utilisation by scenario</h2>")])
        rows = sum(len(s["components"]) for s in capacity["scenarios"])
        self.assertEqual(text.count("active users</span>"), rows + 1)
        self.assertIn("modeled · assumed users", text)  # the peak ratio is assumed


class PlanTests(unittest.TestCase):
    def test_fixed_and_usage_cost_are_separate_columns(self):
        _, text = checked(self, "docker_postgres")
        self.assertIn("<th>Fixed cost per month</th><th>Usage cost per month</th>", text)
        self.assertIn('<span class="num">USD +40.00</span> <span class="tag">db-host-large: verified_live</span>', text)
        self.assertIn('<span class="num">USD +0.00</span> <span class="tag">assumed</span>', text)
        steps = support.artifact("docker_postgres", "plan.json")["steps"]
        self.assertLess(text.index(steps[0]["title"]), text.index(steps[1]["title"]))

    def test_unchecked_price_is_never_called_live(self):
        prices = support.artifact("docker_postgres", "prices.json")
        prices["entries"][0]["status"] = "verified_live"
        text = page("docker_postgres", prices=prices)
        self.assertIn("db-host-large: unverified", text)
        self.assertNotIn("verified_live", text)

    def test_unknown_cost_stays_unknown(self):
        plan = support.artifact("docker_postgres", "plan.json")
        plan["steps"][0].update(monthly_cost_delta=None, cost_status="unknown")
        prices = support.artifact("docker_postgres", "prices.json")
        prices["entries"][0]["unit_price"] = None
        text = page("docker_postgres", plan=plan, prices=prices)
        self.assertNotIn("USD +40.00", text)
        self.assertNotIn("USD 40.00", text)
        self.assertNotIn("USD 0.00", text)
        self.assertGreaterEqual(text.count('<span class="num">unknown</span> <span class="tag">unknown</span>'), 3)

    def test_usage_cost_after_each_step_comes_from_the_plan_check(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        capacity = capacity_calc.analyze(usage_model(), plan, USAGE_PRICES)
        text = page("terraform_lambda", capacity=capacity, prices=USAGE_PRICES)
        for scenario in capacity["plan"]["steps"][0]["scenarios"]:
            self.assertIn(f"{scenario['name']} <span class=\"num\">USD {scenario['monthly_usage_cost']:,.2f}</span>", text)
        # Baseline spend is not recorded, so the fixed total after the step is unknown, never the delta.
        self.assertIsNone(capacity["plan"]["steps"][0]["total_monthly_cost"])
        self.assertIn('total</span> <span class="num">unknown</span> <span class="tag">unknown</span>', text)

    def test_usage_cost_is_unknown_without_prices_or_a_plan_check(self):
        capacity = capacity_calc.analyze(usage_model())  # no prices: usage cost is null
        plan = support.artifact("terraform_lambda", "plan.json")
        text = page("terraform_lambda", capacity=capacity, plan=plan)
        self.assertIn('1x <span class="num">unknown</span> <span class="tag">unknown</span>', text)
        self.assertIn("unchanged by this step", text)
        plan["steps"][0]["remove_usage_costs"] = ["table writes"]
        self.assertIn("this step changes usage cost", page("terraform_lambda", capacity=capacity, plan=plan))

    def test_conditional_step_shows_its_condition(self):
        plan = support.artifact("docker_postgres", "plan.json")
        plan["steps"][1].update(status="conditional", condition="pool wait dominates latency")
        self.assertIn("conditional: pool wait dominates latency", page("docker_postgres", plan=plan))


class CheckerTests(unittest.TestCase):
    def test_pass_status_and_computed_values(self):
        out, text = checked(self, "docker_postgres")
        checks = json.loads((out / "checks.json").read_text())
        self.assertIn(f'Checker status: <span class="badge {checks["status"]}">{checks["status"].upper()}</span>', text)
        self.assertIn(f"Infrastructure coverage: {checks['computed']['coverage']['status']}", text)

    def test_failures_are_listed(self):
        checks = {"status": "fail", "failures": ["REPORT.md is missing", "a <b> failure"], "computed": {}}
        text = page("docker_postgres", checks=checks)
        self.assertIn('<span class="badge fail">FAIL</span> <span class="num">2</span>', text)
        self.assertIn("<li>REPORT.md is missing</li>", text)
        self.assertIn("a &lt;b&gt; failure", text)
        self.assertIn("Infrastructure coverage: unknown", text)

    def test_missing_checks_is_not_run(self):
        self.assertIn('<span class="badge unknown">NOT RUN</span>', page("docker_postgres"))


class InputTests(unittest.TestCase):
    def test_missing_artifact_is_named_and_the_page_is_still_written(self):
        _, out = support.workspace(self, "docker_postgres")
        (out / "capacity.json").unlink()
        code, _, _ = support.run_main(render_report.main, [str(out)])
        self.assertEqual(code, 0)
        text = (out / "report.html").read_text()
        self.assertIn("capacity.json is missing", text)
        self.assertIn("USD +40.00", text)

    def test_unreadable_input_exits_2(self):
        _, out = support.workspace(self, "docker_postgres")
        (out / "plan.json").write_text("{not json")
        code, _, err = support.run_main(render_report.main, [str(out)])
        self.assertEqual(code, 2)
        self.assertIn("unreadable input", err)
        self.assertFalse((out / "report.html").exists())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(support.run_main(render_report.main, [tmp + "/absent"])[0], 2)


if __name__ == "__main__":
    unittest.main()
