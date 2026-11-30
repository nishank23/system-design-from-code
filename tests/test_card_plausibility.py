"""A run on mastodon/mastodon passed every check with a card nobody could use and a plan nobody could buy.
Each class reproduces one of the five problems on the docker fixture.

The fixture: 20 rps today. "database connection pool" (4 workers x pool_size 10 = 40 connections, held 40 ms)
breaks at 1000 rps; "database connection limit" (250 connections at 200 ms) at 1250 rps.
"""
import json
import unittest

import support
import capacity_calc
import check_artifacts
from test_decision_card import (CHECK32, CHANGE, KEEP, MEASURE, SETTING, DB_CITE, CardCase, card,
                                card_run, following, measurement, priced_card)

POOL, POSTGRES = "app DB connection pool", "Postgres max_connections"
POOL_LABEL, POSTGRES_LABEL = "database connection pool", "database connection limit"
# 21,600 people x 40 requests a day x a peak of 2 = the fixture's 20 rps, so 1000 rps is 1,080,000 people.
USERS = {"active_users": 21600, "requests_per_user_per_day": 40, "peak_to_average": 2,
         "status": "user-provided", "source": "user: 21,600 people a day"}
HOLD = {"hold_ms": {"low": 20, "high": 80}}
SET_POOL = SETTING


def with_users(model):
    model["baseline"]["users"] = dict(USERS)


def both(*changes):
    def apply(model):
        for change in changes:
            change(model)
    return apply


class CardLanguageTests(CardCase):
    """1. The card said "sidekiq default queue (5x25) breaks at 12.5 rps" to an owner who counts people."""
    PEOPLE = card("change a setting", break_point="about 1,100,000 active users",
                  context="the target is 2,200,000 active users.", change=SET_POOL,
                  after=following(point="about 1,400,000 active users"))

    def test_calculator_words_a_break_point_in_people(self):
        self.assertEqual(capacity_calc.fmt_users(1_080_000), "about 1,100,000 active users")
        self.assertEqual(capacity_calc.fmt_users(1_080_000, {"low": 540_000, "value": 1_080_000, "high": 2_160_000}),
                         "between 540,000 and 2,200,000, most likely 1,100,000 active users")
        self.assertEqual(capacity_calc.fmt_users(86_400, {"low": 43_200, "value": 86_400, "high": None}),
                         "at least 43,000, most likely 86,000 active users")
        self.assertEqual(capacity_calc.fmt_users(172_800, {"low": 172_800, "value": 172_800, "high": 172_800}),
                         "about 170,000 active users")
        self.assertEqual(capacity_calc.fmt_users(950), "about 950 active users")

    def test_calculator_prints_the_card_wording_for_each_component(self):
        model = support.artifact("docker_postgres", "model.json")
        with_users(model)
        model["components"][0]["ranges"] = HOLD
        text = capacity_calc._render_scenarios(capacity_calc.analyze(model))
        self.assertIn(f"- {POOL_LABEL}: between 540,000 and 2,200,000, most likely 1,100,000 active users", text)
        self.assertIn(f"- {POSTGRES_LABEL}: about 1,400,000 active users", text)
        plain = capacity_calc._render_scenarios(capacity_calc.analyze(support.artifact("docker_postgres", "model.json")))
        self.assertNotIn("active users", plain)

    def test_card_in_people_passes(self):
        code, checks, _ = self.run_card("100x", self.PEOPLE, model=with_users)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_rate_is_not_allowed_when_the_model_has_users(self):
        for rate in ("1000 rps", "1,000 requests per second", "1000 req/s", "1000 arrivals/s"):
            with self.subTest(rate=rate):
                text = {**self.PEOPLE, "context":rate}
                self.assert_card_fails(f"card 1 states a rate ('{rate}'); with baseline.users a card gives break "
                                       "points in active users only", "100x", text, model=with_users)
        text = {**self.PEOPLE,"next_limit":following()}
        self.assert_card_fails("card 1 states a rate", "100x", text, model=with_users)

    def test_break_point_is_rounded_to_two_significant_figures(self):
        want = (f"card 1 Why does not state the break point of '{POOL}' in active users as capacity_calc.py words "
                "it: 'about 1,100,000 active users'")
        for wrong in ("about 1,080,000 active users", "about 1,000,000 active users", "about 1.1 million people",
                      "roughly 1,100,000 users"):
            with self.subTest(wrong=wrong):
                self.assert_card_fails(want, "100x", {**self.PEOPLE,"break_point":wrong},
                                       model=with_users)
        for fine in ("about 1100000 active users", "About  **1,100,000** active users"):
            with self.subTest(fine=fine):
                code, checks, _ = self.run_card("100x", {**self.PEOPLE,"break_point":fine},
                                                model=with_users)
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_range_is_stated_as_between_low_and_high_most_likely_value(self):
        phrase = "between 540,000 and 2,200,000, most likely 1,100,000 active users"
        text = {**self.PEOPLE, "decision":"measure first", "change":None, "break_point":phrase,
                "context":"the target is 1,100,000 active users.","check_first":CHECK32}
        code, checks, _ = self.run_card(50, text, HOLD, model=with_users)
        self.assertEqual((code, checks["failures"]), (0, []))
        for wrong in ("at about 1,100,000 active users", "between 540,000 and 2,200,000 active users",
                      "between 540,000 and 2,160,000, most likely 1,100,000 active users"):
            with self.subTest(wrong=wrong):
                checks = self.assert_card_fails("in active users as capacity_calc.py words it", 50,
                                                {**text,"break_point":wrong}, HOLD, model=with_users)
                self.assertIn(f"'{phrase}'", checks["failures"][0])

    @staticmethod
    def disk(model):
        """A 100 GB volume holding 25 GB today: full at 4 times today's data, the first limit."""
        model["baseline"]["data_gb"] = 25
        model["components"].append({
            "name": "postgres data volume (pgdata)", "label": "database disk", "type": "storage", "per_gb": 1,
            "limit": 100, "limit_basis": "assumed", "limit_source": "volume size not in the repository",
            "evidence": [DB_CITE]})

    def test_storage_is_stated_in_gb_and_the_people_that_fill_it(self):
        full = card("add capacity", component="postgres data volume (pgdata)",label="database disk",
                    break_point="100 GB", break_users="about 86,000 active users",context="the target is 220,000 active users.",
                    evidence={"basis":"assumed","limit":100}, change={"description":"a 250 GB volume for the database"},
                    after=following(POOL,POOL_LABEL,"about 1,100,000 active users",False))
        code, checks, _ = self.run_card("10x", full, model=both(with_users, self.disk))
        self.assertEqual((code, checks["failures"]), (0, []))
        checks = self.assert_card_fails("Why does not state the break point of 'postgres data volume (pgdata)' in GB "
                                        "as capacity_calc.py prints it: '100 GB'", "10x",
                                        {**full,"break_point":"80 GB"}, model=both(with_users, self.disk))
        self.assert_card_fails("in active users as capacity_calc.py words it: 'about 86,000 active users'", "10x",
                               {**full,"break_users":None},
                               model=both(with_users, self.disk))

    def test_storage_without_users_is_stated_in_gb(self):
        text = card("add capacity",component="postgres data volume (pgdata)",label="database disk",break_point="100 GB",
                    context="the target is 250 GB.", evidence={"basis":"assumed","limit":100},
                    change={"description":"a 250 GB volume for the database"},after=following(POOL,POOL_LABEL,"1000 rps",False))
        code, checks, _ = self.run_card("10x", text, model=self.disk)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("in GB as capacity_calc.py prints it: '100 GB'", "10x",
                               {**text,"break_point":"80 rps"}, model=self.disk)

    def test_card_names_a_component_by_its_plain_label(self):
        named = {**self.PEOPLE,"label":POOL}
        self.assert_card_fails(f"use its label '{POOL_LABEL}'",
                               "100x", named, model=with_users)
        self.assert_card_fails(f"Next limit after this must use the label '{POSTGRES_LABEL}'", "100x", {**self.PEOPLE,"next_limit":{**self.PEOPLE["next_limit"],"label":POSTGRES}},
                               model=with_users)

        def unlabelled(model):
            with_users(model)
            del model["components"][0]["label"]
        self.assert_card_fails(f"Why names '{POOL}' incorrectly", "100x", named, model=unlabelled)

    def test_label_must_be_plain_words(self):
        for label in ("pool (4x10)", "pg_max_connections", "db.pool", "the pool that every web request must wait for",
                      "", 7):
            with self.subTest(label=label):
                code, checks, _ = self.run_card("100x", self.PEOPLE, model=both(
                    with_users, lambda m: m["components"][1].update(label=label)))
                self.assertEqual(code, 1)
                self.assertTrue(any(f"model.json component '{POSTGRES}': label" in f and "plain words" in f
                                    for f in checks["failures"]), checks["failures"])


class CardAndPlanTests(CardCase):
    """2. The card said "raise the pool, free" while plan.json step 1 bought a database host."""
    BUY = card("add capacity", component=POSTGRES, label=POSTGRES_LABEL, break_point="1250 rps",evidence=DB_CITE,
               change={"description":"a larger Postgres host with max_connections 600","limit":600},amount=40,
               after=following(POOL,POOL_LABEL,"1000 rps"))
    FULL = ("plan.json", "prices.json")

    def run_with_plan(self, text, plan=None):
        def apply(repo, out):
            card_run("100x", text, keep=self.FULL)(repo, out)
            def larger_host(p):
                step = p["steps"][0]
                step["changes"][POSTGRES]["limit"] = 600
                step["provided_by"][POSTGRES]["units_per_host"] = 600
            support.edit_json(out / "plan.json", larger_host)
            if plan:
                support.edit_json(out / "plan.json", plan)
        return self.check("docker_postgres", apply, mode="card")

    def assert_disagrees(self, fragment, text, plan=None):
        code, checks, _ = self.run_with_plan(text, plan)
        self.assertEqual(code, 1)
        self.assertEqual([f for f in checks["failures"] if "plan.json step 1" in f and f.startswith("decision.json")],
                         [f"decision.json card 1 {fragment}"])

    def test_card_that_matches_step_1_passes(self):
        code, checks, _ = self.run_with_plan(self.BUY)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_card_about_another_component_than_step_1(self):
        other = priced_card(CHANGE, 0)
        self.assert_disagrees(f"is about '{POOL}' but plan.json step 1 changes '{POSTGRES}'; the card and the plan "
                              "must make the same first change", other)

    def test_new_limit_must_be_the_plans(self):
        self.assert_disagrees(f"Change does not give the new limit plan.json step 1 sets for '{POSTGRES}': 600; set "
                              "change.limit to 600, or change.new so the limit becomes 600",
                              {**self.BUY,"change":{"description":"a larger host with max_connections 200","limit":200}})

    def test_cost_must_be_the_plans(self):
        for cost, amount in (("USD 30.00 per month",30), ("USD 0.00 per month",0), ("unknown",None)):
            with self.subTest(cost=cost):
                self.assert_disagrees(f"Cost '{cost.removesuffix(' per month')}' is not plan.json step 1's monthly cost: USD 40.00; set cost.amount to 40",
                                      priced_card(self.BUY, amount))

        def unknown(plan):
            plan["steps"][0].update(monthly_cost_delta=None, cost_status="unknown", price_refs=[])
        code, checks, _ = self.run_with_plan(priced_card(self.BUY, None), unknown)
        self.assertEqual([f for f in checks["failures"] if f.startswith("decision.json")], [])
        self.assert_disagrees("Cost 'USD 40.00' is not plan.json step 1's monthly cost: unknown; set cost.amount to null",
                              self.BUY, unknown)

    def test_setting_change_is_compared_through_the_limit_it_gives(self):
        def pool_first(plan):
            plan["steps"].reverse()  # step 1: the pool to 200 connections, which is pool_size 50 on 4 workers
        raise_pool = {**priced_card(CHANGE,0),"change":{**SET_POOL,"new":"50"}}
        code, checks, _ = self.run_with_plan(raise_pool, pool_first)
        self.assertEqual([f for f in checks["failures"] if f.startswith("decision.json")], [])
        self.assert_disagrees(f"Change does not give the new limit plan.json step 1 sets for '{POOL}': 200; set "
                              "change.limit to 200, or change.new so the limit becomes 200",
                              {**raise_pool,"change":SET_POOL}, pool_first)

    def test_keep_and_measure_first_cards_are_not_compared(self):
        keep = KEEP

        def apply(repo, out):
            card_run("10x", keep, keep=self.FULL)(repo, out)
        code, checks, _ = self.check("docker_postgres", apply, mode="card")
        self.assertEqual((code, checks["failures"]), (0, []))


class FailingTodayTests(CardCase):
    """3. The model said the first limit may already be passed at today's load, and the card proposed a fix."""
    # Hold time assumed between 20 ms and 3 s: the pool breaks somewhere between 13.33 rps and 2000 rps; today is 20.
    WIDE = {"hold_ms": {"low": 20, "high": 3000}}
    LIVE = measurement(f"mean hold time for {POOL_LABEL}", value=140, source="pg_stat_statements", component=POOL,
                       outcome={"action": "change", "component": POOL, "label": POOL_LABEL,
                                "intervention": "raise the limit"})

    def measure(self, check=LIVE, decision="measure first", change=None):
        return card(decision,break_point="13.33 rps to 2000 rps",context="today's load is 20 rps.",change=change,check=check)

    def test_measure_first_with_a_live_measurement_passes(self):
        code, checks, _ = self.run_card("10x", self.measure(), self.WIDE)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_any_other_decision_fails(self):
        want = ("does not match capacity.json: the low end of the first failure's range (13.33 rps) is at or below "
                "today's load (20 rps), so the model cannot say the system works now; the decision is measure first")
        for decision, change in (("change a setting", SET_POOL), ("add capacity", {"description":"one more app host"}), ("keep", None)):
            with self.subTest(decision=decision):
                self.assert_card_fails(f"card 1 decision '{decision}' {want}", "10x",
                                       self.measure(decision=decision, change=change), self.WIDE)

    def test_load_test_is_not_a_measurement_of_the_running_system(self):
        want = ("card 1 Check first must name a measurement from the running system, not a load test: the model "
                "cannot say the system works at today's load")
        for source in ("load test", "k6 benchmark"):
            with self.subTest(source=source):
                self.assert_card_fails(want, "10x", self.measure({**self.LIVE,"source":source,"method":"load_test"}),
                                       self.WIDE, only=False)

    def test_threshold_is_required(self):
        for window in ("daily peak","5 minutes"):
            self.assert_card_fails("Check first needs the threshold", "10x",
                                   self.measure({**self.LIVE,"window":window,"threshold":None}), self.WIDE, only=False)

    def test_range_that_starts_above_today_is_judged_at_the_target_as_before(self):
        text = MEASURE
        code, checks, _ = self.run_card(50, text, HOLD)
        self.assertEqual((code, checks["failures"]), (0, []))


class LimitEvidenceTests(CardCase):
    """4. A limit of 125 cited a line that said 25; nothing in the quote gave 125."""

    def model_failures(self, change, name="docker_postgres"):
        code, checks, _ = self.check(name, lambda repo, out: (
            support.edit_json(out / "model.json", change), support.refresh_capacity(out)))
        return [f for f in checks["failures"] if "limit" in f and f.startswith("model.json")]

    def test_fixture_limits_follow_from_their_quotes(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                self.assertEqual(self.model_failures(lambda m: None, name), [])
        pool = support.artifact("docker_postgres", "model.json")["components"][0]
        self.assertEqual((pool["limit"], pool["limit_factors"]), (40, [4, 10]))  # "--workers", "4" x pool_size=10

    def test_limit_that_no_quote_contains_fails(self):
        want = (f"model.json component '{POOL}': limit 40 is not a number in its evidence quotes; declare "
                "limit_factors (numbers from the quotes whose product is 40), or set limit_basis to documented or "
                "assumed")
        self.assertEqual(self.model_failures(lambda m: m["components"][0].pop("limit_factors")), [want])
        self.assertEqual(self.model_failures(lambda m: m["components"][1].update(limit=125)),
                         [f"model.json component '{POSTGRES}': limit 125 is not a number in its evidence quotes; "
                          "declare limit_factors (numbers from the quotes whose product is 125), or set limit_basis "
                          "to documented or assumed"])

    def test_factors_must_multiply_to_the_limit_and_come_from_the_quotes(self):
        self.assertEqual(self.model_failures(lambda m: m["components"][0].update(limit_factors=[4, 12])),
                         [f"model.json component '{POOL}': limit_factors [4, 12] multiply to 48, not the limit 40; set limit to 48 or correct the factors"])
        self.assertEqual(self.model_failures(lambda m: m["components"][0].update(limit=80, limit_factors=[8, 10])),
                         [f"model.json component '{POOL}': limit_factors value 8 is not a number in its evidence quotes; add evidence that "
                          "quotes it, or set limit_basis to documented or assumed"])
        for bad in ([], "4x10", [4, "10"], [4, 0]):
            with self.subTest(bad=bad):
                self.assertEqual(self.model_failures(lambda m: m["components"][0].update(limit_factors=bad)),
                                 [f"model.json component '{POOL}': limit_factors must be a list of positive numbers; list the numbers from the "
                                  "quotes whose product is the limit"])

    def test_unit_conversions_may_be_factors(self):
        def megabytes(model):  # "512Mi" quoted, modelled in KiB
            model["components"][1].update(limit=51200, limit_factors=[50, 1024])
        self.assertEqual(self.model_failures(megabytes), [])

    def test_documented_limit_needs_a_source_and_a_check_date(self):
        want = (f"model.json component '{POSTGRES}': limit_basis 'documented' needs source_url (http or https) and "
                "checked (YYYY-MM-DD); add both")
        for fields in ({}, {"source_url": "https://www.postgresql.org/docs/current/runtime-config-connection.html"},
                       {"source_url": "docs page", "checked": "2026-11-16"},
                       {"source_url": "https://example.com/limits", "checked": "last week"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.model_failures(lambda m: m["components"][1].update(
                    limit=100, limit_basis="documented", **fields)), [want])
        self.assertEqual(self.model_failures(lambda m: m["components"][1].update(
            limit=100, limit_basis="documented", source_url="https://example.com/limits", checked="2026-11-16")), [])

    def test_assumed_limit_needs_no_number_in_the_quotes(self):
        self.assertEqual(self.model_failures(lambda m: m["components"][1].update(limit=125, limit_basis="assumed")), [])
        self.assertEqual(self.model_failures(lambda m: m["components"][1].update(limit_basis="guess")),
                         [f"model.json component '{POSTGRES}': limit_basis 'guess' is not one of evidence, documented, "
                          "assumed; set one of them"])

    def test_component_a_plan_step_adds_follows_the_same_rule(self):
        def add(repo, out):
            support.edit_json(out / "plan.json", lambda p: p["steps"][0].update(add_components=[{
                "name": "pgbouncer", "type": "concurrency", "per_request": 1, "hold_ms": 40, "limit": 500,
                "verify_with": "load test", "evidence": [{"cite": "docker-compose.yml:12",
                                                          "quote": "command: postgres -c max_connections=50"}]}]))
        checks, _ = self.assert_fails_with("docker_postgres", add, "plan.json step 1 add_components component "
                                           "'pgbouncer': limit 500 is not a number in its evidence quotes")

    def test_card_may_not_cite_a_file_for_an_assumed_limit(self):
        guessed = lambda m: m["components"][0].update(limit_basis="assumed")  # noqa: E731
        cited = CHANGE
        self.assert_card_fails(f"card 1 Why cites a file, but the limit of '{POOL}' is assumed", "100x", cited, model=guessed)
        self.assert_card_fails(f"card 1 Why must say the limit of '{POOL}' is assumed", "100x",
                               {**cited,"evidence":{}}, model=guessed)
        code, checks, _ = self.run_card("100x", {**cited,"evidence":{"basis":"assumed","limit":40}}, model=guessed)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_card_gives_the_source_of_a_documented_limit(self):
        url = "https://www.postgresql.org/docs/current/runtime-config-connection.html"
        documented = lambda m: m["components"][0].update(  # noqa: E731
            limit_basis="documented", source_url=url, checked="2026-11-16")
        base = card("add capacity",change={"description":"one more app container with 4 workers"})
        code, checks, _ = self.run_card("100x", {**base,"evidence":{"basis":"documented","url":url}}, model=documented)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails(f"card 1 Why cites a file, but the limit of '{POOL}' is documented", "100x", base,
                               model=documented)
        self.assert_card_fails(f"card 1 Why must give the source of the documented limit of '{POOL}'", "100x",
                               {**base,"evidence":{"basis":"documented","url":None}}, model=documented)


class PaidCapacityTests(CardCase):
    """5. A plan raised a thread limit a hundredfold on the same hosts for USD 0."""

    def plan_failures(self, change=None, prices=None, name="docker_postgres"):
        def apply(repo, out):
            if change:
                support.edit_json(out / "plan.json", change)
            if prices:
                support.edit_json(out / "prices.json", prices)
        code, checks, _ = self.check(name, apply)
        return [f for f in checks["failures"] if "provided_by" in f]

    def test_fixture_plans_say_what_provides_each_raised_limit(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                self.assertEqual(self.plan_failures(name=name), [])
        step = support.artifact("docker_postgres", "plan.json")["steps"][0]
        self.assertEqual(step["provided_by"], {POSTGRES: {"units_per_host": 300, "count": 1, "price_ref": "db-host-large"}})

    def test_raised_limit_without_provided_by_fails(self):
        want = (f"plan.json step 1 raises the concurrency limit of '{POSTGRES}' from 50 to 300 without provided_by "
                "(units_per_host, count, price_ref); add provided_by: {\"" + POSTGRES + "\": {\"units_per_host\": <n>, "
                "\"count\": <n>, \"existing_count\": <n>, \"price_ref\": \"<id>\"}}")
        self.assertEqual(self.plan_failures(lambda p: p["steps"][0].pop("provided_by")), [want])
        self.assertEqual(self.plan_failures(lambda p: p["steps"][0].update(provided_by={POOL: {}})), [want])

    def test_units_times_count_must_reach_the_new_limit(self):
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][0]["provided_by"][POSTGRES].update(units_per_host=100, count=2)),
            [f"plan.json step 1 provided_by for '{POSTGRES}': 2 x 100 units = 200, below the new limit 300; raise count to 3 or lower the limit to 200"])

    def test_step_cost_must_cover_the_hosts_it_adds(self):
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][0].update(monthly_cost_delta=10)),
            [f"plan.json step 1 costs USD 10.00 but provided_by for '{POSTGRES}' adds 1 x 'db-host-large' at USD 40.00 "
             "per month = USD 40.00; the step's cost cannot be lower: set monthly_cost_delta to at least 40.00"])
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][0]["provided_by"][POSTGRES].update(units_per_host=150, count=2)),
            [f"plan.json step 1 costs USD 40.00 but provided_by for '{POSTGRES}' adds 2 x 'db-host-large' at USD 40.00 "
             "per month = USD 80.00; the step's cost cannot be lower: set monthly_cost_delta to at least 80.00"])

    def test_hourly_price_is_billed_for_730_hours(self):
        hourly = lambda prices: prices["entries"][0].update(unit="Hrs", unit_price=0.1)  # noqa: E731
        self.assertEqual(self.plan_failures(prices=hourly), [
            f"plan.json step 1 costs USD 40.00 but provided_by for '{POSTGRES}' adds 1 x 'db-host-large' at USD 0.10 "
            "per hour x 730 hours = USD 73.00; the step's cost cannot be lower: set monthly_cost_delta to at least 73.00"])
        self.assertEqual(self.plan_failures(lambda p: p["steps"][0].update(monthly_cost_delta=73), hourly), [])
        per_gb = lambda prices: prices["entries"][0].update(unit="request")  # noqa: E731
        self.assertEqual(self.plan_failures(prices=per_gb), [
            f"plan.json step 1 provided_by for '{POSTGRES}': price 'db-host-large' is per 'request'; a host or node "
            "needs an hourly or monthly price: cite one"])

    def test_hosts_already_running_are_not_paid_for_again(self):
        step = support.artifact("docker_postgres", "plan.json")["steps"][1]  # pool_size 50 on the app host that exists
        self.assertEqual(step["provided_by"], {POOL: {"units_per_host": 200, "count": 1, "existing_count": 1}})
        self.assertEqual(step["monthly_cost_delta"], 0)
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][1]["provided_by"][POOL].update(count=2, units_per_host=100)),
            [f"plan.json step 2 provided_by for '{POOL}': count 2 adds 1 to the 1 already running, so it needs a "
             "price_ref; add the id of the host's price in prices.json"])
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][1]["provided_by"][POOL].update(existing_count=3)),
            [f"plan.json step 2 provided_by for '{POOL}': units_per_host and count must be positive numbers, and "
             "existing_count between 0 and count; correct those three numbers"])

    def test_bad_declarations(self):
        bad = f"plan.json step 1 provided_by for '{POSTGRES}': units_per_host and count must be positive numbers, " \
              "and existing_count between 0 and count; correct those three numbers"
        for fields in ({"units_per_host": 0}, {"count": 0}, {"count": "1"}, {"units_per_host": None}):
            with self.subTest(fields=fields):
                self.assertEqual(self.plan_failures(lambda p: p["steps"][0]["provided_by"][POSTGRES].update(fields)), [bad])
        self.assertEqual(
            self.plan_failures(lambda p: p["steps"][0]["provided_by"][POSTGRES].update(price_ref="db-host-xl")),
            [f"plan.json step 1 provided_by for '{POSTGRES}': price_ref 'db-host-xl' is not a price in prices.json; use an entry id from prices.json or "
             "fetch that price"])

    def test_one_raised_component_may_declare_it_without_its_name(self):
        flat = lambda p: p["steps"][0].update(  # noqa: E731
            provided_by={"units_per_host": 300, "count": 1, "price_ref": "db-host-large"})
        self.assertEqual(self.plan_failures(flat), [])

    def test_unknown_cost_is_not_compared(self):
        unknown = lambda p: p["steps"][0].update(monthly_cost_delta=None, cost_status="unknown", price_refs=[])  # noqa: E731
        self.assertEqual(self.plan_failures(unknown), [])

    def test_only_raised_concurrency_memory_and_storage_limits_need_it(self):
        self.assertNotIn("provided_by", json.dumps(support.artifact("firebase_functions", "plan.json")))  # throughput
        lower = lambda p: p["steps"][0].update(changes={POSTGRES: {"limit": 40}}, monthly_cost_delta=0,  # noqa: E731
                                               price_refs=[], provided_by=None)
        self.assertEqual(self.plan_failures(lower), [])

    def test_threads_per_vcpu_reference_is_marked_as_an_assumption(self):
        limits = " ".join((support.SCRIPTS.parent / "references" / "limits.md").read_text().split())
        self.assertIn("## Threads and workers per vCPU", limits)
        self.assertIn("assumptions, not measurements", limits)
        for row in ("Puma", "Sidekiq", "gunicorn", "Node.js"):
            self.assertIn(row, limits)


if __name__ == "__main__":
    unittest.main()
