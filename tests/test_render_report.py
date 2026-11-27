"""render_report on the fixtures: the page is self-contained, every row is labelled and unknown stays unknown."""
import json
import re
import tempfile
import unittest
from pathlib import Path

import support
import capacity_calc
import check_artifacts
import render_report

# Anything that would make a browser fetch or run something.
EXTERNAL = re.compile(r"<script|<link|<img|<iframe|\bsrc=|\bhref=|url\(|@import", re.I)
BODY_ROW = re.compile(r"<tr><td.*?</tr>", re.S)
USERS = {"active_users": 5000, "requests_per_user_per_day": 20, "peak_to_average": 3,
         "status": "measured", "source": "analytics export"}
OWNER = """# Scale report: demo

Unreviewed sample.

## For the owner

The system handles about 2,500 active users today. Sign-up texts stop first.

The first fix costs USD 25.00 per month. The estimate is **assumed**.

## 1. Outcome

- First modeled failure: sms provider rate limit.
"""


def page(name, checks=None, report=None, plan_check=None, **changed):
    """The page for one fixture's artifacts; keyword arguments replace an artifact."""
    art = {key: support.artifact(name, f"{key}.json") for key in ("capacity", "plan", "prices")}
    art.update(changed)
    return render_report.render(art["capacity"], art["plan"], art["prices"], checks, report, plan_check)


def checked(case, name):
    """Run the checker, then the renderer, on a copy of a fixture; return (out, page text)."""
    repo, out = support.workspace(case, name)
    support.run_main(check_artifacts.main, ["--repo", str(repo), "--out", str(out), "--since", support.SINCE])
    code, stdout, _ = support.run_main(render_report.main, [str(out)])
    case.assertEqual(code, 0)
    case.assertEqual(stdout.strip(), str(out / "report.html"))
    return out, (out / "report.html").read_text()


def section(text, heading, until):
    return text[text.index(f"<h2>{heading}</h2>"):text.index(f"<h2>{until}</h2>")]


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

    def test_tables_stack_on_a_narrow_screen_inside_their_own_box(self):
        _, text = checked(self, "docker_postgres")
        self.assertEqual(text.count("<table>"), 3)  # break points, plan, prices
        self.assertEqual(text.count('<div class="card scroll"><table>'), 3)
        self.assertIn("@media (max-width:640px){\nthead{display:none}table,tbody,tr,td{display:block;width:100%}", text)
        self.assertIn("td::before{content:attr(data-label)", text)
        self.assertIn("overflow-wrap:anywhere", text)
        for row in BODY_ROW.findall(text):
            self.assertEqual(row.count("<td "), row.count("<td data-label="))

    def test_one_label_per_table_row_and_per_card(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                _, text = checked(self, name)
                rows = BODY_ROW.findall(text)
                self.assertGreater(len(rows), 4)
                for row in rows:
                    self.assertEqual(row.count('class="tag"'), 1, row)
                cards = text.split('<div class="card comp">')[1:]
                self.assertGreater(len(cards), 2)
                for card in cards:
                    self.assertEqual(card.split("</div></div>")[0].count('class="tag"'), 1)
                self.assertNotIn('</span> <span class="tag">', section(text, "Ordered plan", "Prices"))

    def test_page_text_is_escaped(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        capacity["name"] = "<script>alert(1)</script>"
        text = page("docker_postgres", capacity=capacity)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)


class OwnerTests(unittest.TestCase):
    def test_for_the_owner_section_leads_when_the_report_has_one(self):
        text = page("firebase_functions", report=OWNER)
        self.assertLess(text.index("<h2>For the owner</h2>"), text.index("<h2>First failure</h2>"))
        owner = section(text, "For the owner", "First failure")
        self.assertIn("<p>The system handles about 2,500 active users today. Sign-up texts stop first.</p>", owner)
        self.assertIn("<p>The first fix costs USD 25.00 per month. The estimate is assumed.</p>", owner)
        self.assertNotIn("Unreviewed sample", text)
        self.assertNotIn("First modeled failure: sms", text)
        self.assertEqual(owner.count('class="tag"'), 1)

    def test_shipped_sample_report_has_the_section(self):
        report = (support.SCRIPTS.parent / "examples" / "sample-run" / "REPORT.md").read_text()
        owner = section(page("terraform_lambda", report=report), "For the owner", "First failure")
        self.assertIn("How many active users this system handles today is unknown", owner)
        self.assertNotIn("Configured (documented)", owner)

    def test_section_is_skipped_when_the_report_has_none(self):
        _, text = checked(self, "docker_postgres")  # the fixture report has no such section
        self.assertNotIn("For the owner", text)
        for report in (None, "", "# Report\n\n## For the owner\n\n## 1. Outcome\n"):
            self.assertNotIn("For the owner", page("docker_postgres", report=report))


class FirstFailureTests(unittest.TestCase):
    def test_first_failure_and_its_break_point_lead(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                failure = support.artifact(name, "capacity.json")["first_failure"]
                hero = section(page(name), "First failure", "Utilisation by scenario")
                self.assertIn(failure["component"], hero)
                self.assertIn(capacity_calc.fmt_point(failure["break_load"], failure["break_load_unit"]), hero)
                self.assertIn(f"{failure['status']} · {failure['multiplier_basis']}", hero)

    def test_each_component_break_point_is_listed_once_lowest_first(self):
        text = page("docker_postgres")
        first = section(text, "First failure", "Utilisation by scenario")
        self.assertIn('<td data-label="Breaks at"><span class="num">1000 arrivals/s</span></td>'
                      '<td data-label="Multiplier"><span class="num">50.00x</span></td>', first)
        self.assertIn('<span class="num">1250 arrivals/s</span>', first)
        self.assertLess(first.index("app DB connection pool</td>"), first.index("Postgres max_connections</td>"))
        self.assertEqual(len(BODY_ROW.findall(first)), 2)
        cards = section(text, "Utilisation by scenario", "Ordered plan")
        for gone in ("arrivals/s", "50.00x", "62.50x", "breaks at"):
            self.assertNotIn(gone, cards)

    def test_break_users_only_with_baseline_users(self):
        self.assertNotIn("ctive users", page("firebase_functions"))
        capacity = capacity_calc.analyze(users_model())
        text = page("firebase_functions", capacity=capacity)
        first = section(text, "First failure", "Utilisation by scenario")
        self.assertIn(f"{capacity['first_failure']['break_users']:,.0f} active users</span>", first)
        self.assertIn("<th>Active users</th>", first)
        for row in capacity["scenarios"][0]["components"]:
            self.assertIn(f'<td data-label="Active users"><span class="num">{render_report.num(row["break_users"])}</span>',
                          first)
        self.assertNotIn("ctive users", section(text, "Utilisation by scenario", "Ordered plan"))


class BarTests(unittest.TestCase):
    def test_one_bar_per_component_and_scenario(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        rows = sum(len(s["components"]) for s in capacity["scenarios"])
        self.assertEqual(page("docker_postgres").count('class="bar"'), rows)

    def test_cards_show_demand_limit_and_utilisation(self):
        text = page("docker_postgres")  # the pool is at 200% of its limit at 100x
        self.assertIn('<div class="facts">demand <span class="num">80</span> · limit <span class="num">40</span></div>', text)
        self.assertIn('<span class="num">200%</span> <span class="badge fail">FAIL</span>', text)
        self.assertIn("modeled · assumed · limit: max_connections=50 (docker-compose.yml:12)", text)

    def test_fail_state_fills_the_bar(self):
        text = page("docker_postgres")
        self.assertIn('class="fill fail" style="width:100.0%"', text)
        self.assertIn('class="fill ok" style="width:2.0%"', text)

    def test_warn_state(self):
        capacity = support.artifact("docker_postgres", "capacity.json")
        capacity["scenarios"][0]["components"][0].update(utilization=0.8, status="warn")
        text = page("docker_postgres", capacity=capacity)
        self.assertIn('class="fill warn" style="width:80.0%"', text)
        self.assertIn('<span class="badge warn">WARN</span>', text)
        self.assertIn('class="mark" style="left:70.0%"', text)


class PlanTests(unittest.TestCase):
    def test_fixed_and_usage_cost_are_separate_columns(self):
        _, text = checked(self, "docker_postgres")
        self.assertIn("<th>Fixed cost per month</th><th>Usage cost per month</th><th>First to fail after</th>", text)
        self.assertIn('<span class="num">USD +40.00</span>', text)
        self.assertIn("fixed: db-host-large: verified_live; other figures: modeled · user-provided baseline", text)
        self.assertIn('<span class="num">USD +0.00</span>', text)
        self.assertIn("fixed: assumed;", text)
        steps = support.artifact("docker_postgres", "plan.json")["steps"]
        self.assertLess(text.index(steps[0]["title"]), text.index(steps[1]["title"]))

    def test_first_to_fail_after_each_step_comes_from_the_calculator(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                _, text = checked(self, name)  # capacity.json has no plan block: main asks the calculator
                result = capacity_calc.analyze(*(support.artifact(name, f"{n}.json") for n in ("model", "plan", "prices")))
                plan = section(text, "Ordered plan", "Prices")
                for row in (result["plan"]["initial"], *result["plan"]["steps"]):
                    failure = row["first_failure"]
                    self.assertIn(f'{failure["component"]} at <span class="num">'
                                  f'{render_report.num(failure["break_load"], failure["break_load_unit"])}</span>', plan)

    def test_capacity_plan_block_is_used_as_written(self):
        capacity = capacity_calc.analyze(usage_model(), support.artifact("terraform_lambda", "plan.json"), USAGE_PRICES)
        self.assertEqual(render_report.checked_plan(capacity, {"not": "a model"}, {}, None), capacity["plan"])
        self.assertEqual(render_report.checked_plan({}, {"not": "a model"}, {"steps": []}, None), {})
        self.assertEqual(render_report.checked_plan({}, None, None, None), {})

    def test_step_state_is_unknown_without_a_plan_check(self):
        plan = section(page("docker_postgres"), "Ordered plan", "Prices")
        self.assertEqual(plan.count('<td data-label="First to fail after"><span class="num">unknown</span></td>'), 2)
        self.assertIn('<td data-label="First to fail after">app DB connection pool at', plan)  # the current row

    def test_step_the_plan_check_did_not_apply_says_so(self):
        plan = support.artifact("docker_postgres", "plan.json")
        plan["monthly_budget"], plan["baseline_monthly_cost"] = 10, 5
        result = capacity_calc.analyze(support.artifact("docker_postgres", "model.json"), plan)["plan"]
        self.assertEqual(result["stop_reason"], "budget_exceeded")
        self.assertIn("not applied (stop reason: budget_exceeded)", page("docker_postgres", plan=plan, plan_check=result))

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
        for gone in ("USD +40.00", "USD 40.00", "USD 0.00"):
            self.assertNotIn(gone, text)
        self.assertIn('<td data-label="Fixed cost per month"><span class="num">unknown</span></td>', text)
        self.assertIn('<td data-label="Unit price"><span class="num">unknown</span></td>', text)
        self.assertIn("fixed: unknown", text)

    def test_usage_cost_after_each_step_comes_from_the_plan_check(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        capacity = capacity_calc.analyze(usage_model(), plan, USAGE_PRICES)
        text = page("terraform_lambda", capacity=capacity, prices=USAGE_PRICES)
        for scenario in capacity["plan"]["steps"][0]["scenarios"]:
            self.assertIn(f"{scenario['name']} <span class=\"num\">USD {scenario['monthly_usage_cost']:,.2f}</span>", text)
        # Baseline spend is not recorded, so the fixed total after the step is unknown, never the delta.
        self.assertIsNone(capacity["plan"]["steps"][0]["total_monthly_cost"])
        self.assertIn('total</span> <span class="num">unknown</span>', text)

    def test_usage_cost_is_unknown_without_prices_or_a_plan_check(self):
        capacity = capacity_calc.analyze(usage_model())  # no prices: usage cost is null
        plan = support.artifact("terraform_lambda", "plan.json")
        text = page("terraform_lambda", capacity=capacity, plan=plan)
        self.assertIn('1x <span class="num">unknown</span>', text)
        self.assertIn("unchanged by this step", text)
        plan["steps"][0]["remove_usage_costs"] = ["table writes"]
        self.assertIn("this step changes usage cost", page("terraform_lambda", capacity=capacity, plan=plan))

    def test_conditional_step_shows_its_condition(self):
        plan = support.artifact("docker_postgres", "plan.json")
        plan["steps"][1].update(status="conditional", condition="pool wait dominates latency")
        self.assertIn("conditional: pool wait dominates latency", page("docker_postgres", plan=plan))


class CheckerTests(unittest.TestCase):
    def test_pass_line_and_computed_values(self):
        out, text = checked(self, "docker_postgres")
        checks = json.loads((out / "checks.json").read_text())
        self.assertEqual(checks["status"], "pass")
        self.assertIn('<p class="checks pass">Checks: pass, 0 failures</p>', text)
        self.assertIn(f"Infrastructure coverage: {checks['computed']['coverage']['status']}", text)

    def test_failures_are_counted_and_listed(self):
        checks = {"status": "fail", "failures": ["REPORT.md is missing", "a <b> failure"], "computed": {}}
        text = page("docker_postgres", checks=checks)
        self.assertIn('<p class="checks fail">Checks: fail, 2 failures</p>', text)
        self.assertIn("<li>REPORT.md is missing</li>", text)
        self.assertIn("a &lt;b&gt; failure", text)
        self.assertIn("Infrastructure coverage: unknown", text)
        self.assertIn("Checks: fail, 1 failure</p>", page("docker_postgres", checks={**checks, "failures": ["one"]}))

    def test_missing_checks_is_not_run(self):
        self.assertIn('<p class="checks">Checks: not run</p>', page("docker_postgres"))


class InputTests(unittest.TestCase):
    def test_missing_artifact_is_named_and_the_page_is_still_written(self):
        _, out = support.workspace(self, "docker_postgres")
        (out / "capacity.json").unlink()
        code, _, _ = support.run_main(render_report.main, [str(out)])
        self.assertEqual(code, 0)
        text = (out / "report.html").read_text()
        self.assertIn("capacity.json is missing", text)
        self.assertIn("USD +40.00", text)

    def test_page_is_written_without_a_model_or_report(self):
        _, out = support.workspace(self, "docker_postgres")
        (out / "model.json").unlink()
        (out / "REPORT.md").unlink()
        self.assertEqual(support.run_main(render_report.main, [str(out)])[0], 0)
        text = (out / "report.html").read_text()
        self.assertIn('<td data-label="First to fail after"><span class="num">unknown</span></td>', text)

    def test_unreadable_input_exits_2(self):
        _, out = support.workspace(self, "docker_postgres")
        (out / "plan.json").write_text("{not json")
        code, _, err = support.run_main(render_report.main, [str(out)])
        self.assertEqual(code, 2)
        self.assertIn("unreadable input", err)
        self.assertFalse((out / "report.html").exists())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(support.run_main(render_report.main, [tmp + "/absent"])[0], 2)


class RangeAndTierTests(unittest.TestCase):
    def ranged(self):
        model = support.artifact("docker_postgres", "model.json")
        model["components"][0]["ranges"] = {"hold_ms": {"low": 20, "high": 80}}
        return capacity_calc.analyze(model)

    def test_first_failure_shows_the_range_and_possible_first_failures(self):
        text = page("docker_postgres", capacity=self.ranged())
        hero = section(text, "First failure", "Utilisation by scenario")
        self.assertIn('Range <span class="num">500 rps</span> to <span class="num">2000 rps</span> '
                      '<span class="tag">assumed inputs: hold_ms</span>', hero)
        self.assertIn("Possible first failure: app DB connection pool", hero)
        self.assertIn('Postgres max_connections (<span class="num">1250 rps</span>', hero)
        self.assertIn('<td data-label="Breaks at"><span class="num">1000 arrivals/s</span></td>', hero)
        self.assertNotIn("Range", section(page("docker_postgres"), "First failure", "Utilisation by scenario"))

    def test_open_high_end_is_not_called_unknown(self):
        capacity = self.ranged()
        capacity["first_failure"]["break_load_range"]["high"] = None
        hero = section(page("docker_postgres", capacity=capacity), "First failure", "Utilisation by scenario")
        self.assertIn('Range <span class="num">500 rps</span> to no modeled limit', hero)

    def test_tiered_price_lists_each_tier(self):
        prices = support.artifact("docker_postgres", "prices.json")
        prices["entries"][0]["tiers"] = [{"up_to": 1000000, "unit_price": 0.4}, {"up_to": None, "unit_price": 0.2}]
        text = section(page("docker_postgres", prices=prices), "Prices", "Checks")
        self.assertIn('up to <span class="num">1,000,000</span>: <span class="num">USD 0.40</span><br>'
                      'above: <span class="num">USD 0.20</span>', text)
        self.assertNotIn("USD 40.00", text)



class DecisionTests(unittest.TestCase):
    CARD = ("## Decision: change a setting\n\n- **Why:** app DB connection pool breaks first at 1000 rps. "
            "`app/db.py:6` sets `pool_size=10, max_overflow=0`.\n- **Change:** `app/db.py:6` `pool_size` from `10` "
            "to `25`\n- **Cost:** unknown\n- **Check first:** hold time <b>under load</b>.\n"
            "- **Next limit after this:** Postgres max_connections at 1250 rps\n")

    def render(self, decision):
        art = {key: support.artifact("docker_postgres", f"{key}.json") for key in ("capacity", "plan", "prices")}
        return render_report.render(art["capacity"], art["plan"], art["prices"], None, OWNER, None, decision)

    def test_card_is_copied_after_the_owner_section(self):
        text = self.render(self.CARD)
        card = section(text, "Decision", "First failure")
        self.assertLess(text.index("<h2>For the owner</h2>"), text.index("<h2>Decision</h2>"))
        self.assertIn('<p class="name">Change a setting</p>', card)
        self.assertIn("<p><b>Change:</b> `app/db.py:6` `pool_size` from `10` to `25`</p>", card)
        self.assertIn("<p><b>Next limit after this:</b> Postgres max_connections at 1250 rps</p>", card)
        self.assertIn("&lt;b&gt;under load&lt;/b&gt;", card)  # card text is escaped
        self.assertEqual(card.count('class="tag"'), 1)
        self.assertIn("copied from decision.md", card)

    def test_no_section_without_a_card(self):
        for decision in (None, "", "Raise the pool.\n"):
            self.assertNotIn("<h2>Decision</h2>", self.render(decision))

    def test_main_reads_decision_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            import shutil
            out = tmp + "/out"
            shutil.copytree(support.FIXTURES / "docker_postgres" / "artifacts", out)
            with open(out + "/decision.md", "w") as f:
                f.write(self.CARD)
            self.assertEqual(support.run_main(render_report.main, [out])[0], 0)
            with open(out + "/report.html") as f:
                self.assertIn("<h2>Decision</h2>", f.read())


if __name__ == "__main__":
    unittest.main()


class CardPageTests(unittest.TestCase):
    """render_report.py --card: decision.json as one small, self-contained page."""

    def render(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = support.FIXTURES / "firebase_functions" / "repo"
        out = Path(tmp.name) / "repo" / ".scale-plan" / "20261127T090000Z"
        out.mkdir(parents=True)
        model = support.artifact("firebase_functions", "model.json")
        model["target"] = "10x"
        (out / "model.json").write_text(json.dumps(model))
        code, text, err = support.run_main(capacity_calc.main, [str(out / "model.json"), "--format", "json",
                                                                "--emit-card", str(out / "decision.json")])
        self.assertEqual(code, 0, err)
        (out / "capacity.json").write_text(text)
        code, _, err = support.run_main(render_report.main, [str(out), "--card", "--repo", str(repo)])
        self.assertEqual(code, 0, err)
        return (out / "card.html").read_text(), out, repo

    def test_firebase_card_shows_the_range_and_its_assumption(self):
        page, _, _ = self.render()
        self.assertIn("Measure first", page)
        self.assertIn('<b>Breaks at:</b> <span class="num">40 rps to 200 rps</span><span class="label">'
                      '<span class="tag">assumed</span>', page)
        self.assertIn("text message sending", page)  # one utilisation bar per component, by label
        self.assertIn("function instances", page)
        self.assertEqual(page.count('class="bar"'), 2)
        self.assertIn('<span class="tag">from the code</span>', page)  # each limit carries its own label

    def test_card_page_is_self_contained_small_and_dark_aware(self):
        page, out, repo = self.render()
        self.assertLess(len(page.encode()), 50_000)
        self.assertIn("@media (prefers-color-scheme:dark)", page)
        self.assertNotRegex(page, r"<script|<link|<img|<iframe|\bsrc=|url\(|@import|href=\"https?:")
        links = re.findall(r'href="([^"]+)"', page)
        self.assertIn("functions/index.js#L6-L7", [link.split("repo/")[-1] for link in links])
        for link in links:  # each source link is relative and lands on a file in the repository
            self.assertFalse(link.startswith("/"), link)
            self.assertTrue((out / link.split("#")[0]).resolve().is_file(), link)
        self.assertTrue(all((repo / "functions/index.js").samefile(out / link.split("#")[0]) for link in links))
