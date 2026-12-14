"""capacity_calc.analyze on the fixture models: pass, partial and bad-input cases."""
import copy
import json
import math
import re
import unittest

import support
import capacity_calc

# Hand-computed from each fixture's model.json and plan.json. "range" is the break point's low and high ends; they
# differ, making the break point conditional, when an assumed input carries a range. Firebase: 20 messages/s over an assumed 10% to 50% of orders
# asking for a text (functions/index.js:13-15 sends one when notify is set), so 200 rps down to 40 rps.
WANT = {
    # The instance slots wait for the SMS fetch up to the 60 s function timeout: 800 slots / 60 s is 13.33 rps, so
    # at the high end of the hold they can fail before the SMS rate limit.
    "firebase_functions": {"first": "sms provider rate limit", "break_load": 40, "multiplier": 8,
                           "range": (40, 200), "stop": "target_ready", "steps": 1, "delta": 25,
                           "possible": {"sms provider rate limit": (40, 40, 200),
                                        "function concurrent requests": (800 / 60, 800 / 2.4, 8000)}},
    "docker_postgres": {"first": "app DB connection pool", "break_load": 1000, "multiplier": 50,
                        "stop": "steps_exhausted", "steps": 2, "delta": 40},
    "terraform_lambda": {"first": "DynamoDB write capacity", "break_load": 25, "multiplier": 12.5, "range": (25, 25),
                         "stop": "steps_exhausted", "steps": 1, "delta": 37.5},
    "rails_sidekiq": {"first": "sidekiq job threads", "break_load": 40, "multiplier": 10, "range": (20, 80),
                      "stop": "steps_exhausted", "steps": 2, "delta": 75},
    # Stacks people often ask about; each has a model but no plan. Checked by hand: break = limit / (per_request x
    # hold_s). Vercel: 100 connections / 0.08 s = 1,250 rps, 25x 50 rps (each instance's pool of 10 scales out).
    "nextjs_vercel": {"first": "postgres connections", "break_load": 1250, "multiplier": 25},
    # Celery: 8 / (0.3 receipts per order x 1.5 s) = 17.78 rps; 0.5 and 0.1 receipts give 10.67 and 53.33.
    "django_celery": {"first": "celery workers", "break_load": 8 / (0.3 * 1.5), "multiplier": 8 / (0.3 * 1.5) / 5,
                      "range": (8 / (0.5 * 1.5), 8 / (0.1 * 1.5))},
    # Laravel: 4 queue workers / 1.5 s per invoice = 2.67 rps; 4 s and 0.8 s give 1 and 5 rps.
    "laravel_queue": {"first": "queue workers", "break_load": 4 / 1.5, "multiplier": 4 / 1.5 / 2, "range": (1, 5)},
}


def scenario(result, name):
    return next(s for s in result["scenarios"] if s["name"] == name)


def component(scenario_result, name):
    return next(c for c in scenario_result["components"] if c["name"] == name)


class PassTests(unittest.TestCase):
    def test_unknown_peak_does_not_hide_independent_storage_demand(self):
        model = {"baseline": {"status": "unknown", "load": None, "data_gb": 6}, "target": "10x",
                 "components": [{"name": "disk", "type": "storage", "limit": 50, "per_gb": 1},
                                {"name": "writes", "type": "throughput", "limit": 25, "per_request": 1}]}
        result = capacity_calc.analyze(model)
        disk, writes = result["target"]["components"]
        self.assertEqual(disk["utilization"], 1.2)
        self.assertIsNone(writes["utilization"])
        self.assertFalse(result["target_ready"])
        self.assertEqual(writes["conditional_limit"]["today"], 2.5)
        model["baseline"].update(load=2, status="assumed", source="explicitly requested hypothetical")
        numeric = capacity_calc.analyze(model)["target"]
        self.assertEqual(numeric["load"], 20)
        self.assertEqual(numeric["components"][1]["utilization"], 0.8)

    def test_first_failure_matches_each_fixture(self):
        for name, want in WANT.items():
            with self.subTest(fixture=name):
                failure = capacity_calc.analyze(support.artifact(name, "model.json"))["first_failure"]
                self.assertEqual(failure["component"], want["first"])
                self.assertAlmostEqual(failure["break_load"], want["break_load"])
                self.assertAlmostEqual(failure["multiplier"], want["multiplier"])
                self.assertAlmostEqual(failure["safe_multiplier"], want["multiplier"] * 0.7)
                self.assertEqual(failure["status"], "modeled linear break point")
                span = failure.get("break_load_range")
                self.assertEqual((span["low"], span["high"]) if span else None, want.get("range"))
                if "possible" in want:
                    possible = {p["component"]: p["break_load"] for p in failure["possible_first_failures"]}
                    self.assertEqual(set(possible), set(want["possible"]))
                    for name, ends in want["possible"].items():
                        for got, expected in zip((possible[name][k] for k in ("low", "value", "high")), ends):
                            self.assertAlmostEqual(got, expected)

    def test_fixture_plan_makes_every_scenario_ready(self):
        for name, want in ((n, w) for n, w in WANT.items() if "stop" in w):  # the fixtures that have a plan.json
            with self.subTest(fixture=name):
                plan = capacity_calc.analyze(support.artifact(name, "model.json"),
                                             support.artifact(name, "plan.json"))["plan"]
                self.assertTrue(plan["plan_complete"])
                self.assertEqual(plan["stop_reason"], want["stop"])
                self.assertEqual(plan["applied_step_count"], want["steps"])
                self.assertAlmostEqual(plan["cumulative_delta"], want["delta"])
                self.assertIsNone(plan["total_monthly_cost"])
                self.assertEqual(plan["budget_status"], "not_specified")
                self.assertIsNone(plan["blocked_step"])
                self.assertTrue(all(s["ready"] for s in plan["scenarios"]))

    def test_firebase_plan_stops_when_the_named_target_is_ready(self):
        plan = capacity_calc.analyze(support.artifact("firebase_functions", "model.json"),
                                     support.artifact("firebase_functions", "plan.json"))["plan"]
        self.assertFalse(plan["initial"]["target_ready"])
        self.assertTrue(plan["target_ready"])
        self.assertEqual(plan["target"]["name"], "10x")
        self.assertAlmostEqual(component(plan["target"], "sms provider rate limit")["utilization"], 0.25)

    def test_notification_uptake_moves_the_break_point_against_one_quota(self):
        """One text per order that sets notify; the share that do is assumed, the 20 messages/s quota is not."""
        for uptake, break_load, at_10x in ((0.1, 200, "ok"), (0.5, 40, "fail")):
            with self.subTest(uptake=uptake):
                model = support.artifact("firebase_functions", "model.json")
                sms = next(c for c in model["components"] if c["name"] == "sms provider rate limit")
                sms.update(per_request=uptake, ranges={"per_request": {"low": uptake, "high": uptake}})
                result = capacity_calc.analyze(model)
                self.assertEqual(sms["limit"], 20)
                self.assertEqual(result["first_failure"]["component"], "sms provider rate limit")
                self.assertAlmostEqual(result["first_failure"]["break_load"], break_load)
                row = component(scenario(result, "10x"), "sms provider rate limit")
                self.assertAlmostEqual(row["demand"], 50 * uptake)  # 10x of the assumed 5 rps
                self.assertEqual(row["status"], at_10x)

    def test_assumed_uptake_makes_the_target_conditional(self):
        model = support.artifact("firebase_functions", "model.json")
        model["target"] = "10x"
        result = capacity_calc.analyze(model)
        self.assertEqual(result["first_failure"]["assumed_inputs"], ["per_request"])
        robust = result["robustness"]
        self.assertTrue(robust["target_ready_changes"])
        cases = {c["case"]: c["target_ready"] for c in robust["cases"]}
        self.assertIs(cases["sms provider rate limit per_request 0.1"], True)
        self.assertIs(cases["every assumed input at its earliest break"], False)

    def test_concurrency_demand_uses_hold_time(self):
        result = capacity_calc.analyze(support.artifact("docker_postgres", "model.json"))
        pool = component(scenario(result, "1x"), "app DB connection pool")
        self.assertAlmostEqual(pool["demand"], 0.8)  # 20 rps x 40 ms
        self.assertAlmostEqual(pool["break_arrival_rate"], 1000)
        self.assertEqual(pool["status"], "ok")

    def test_inputs_are_not_mutated(self):
        model = support.artifact("docker_postgres", "model.json")
        plan = support.artifact("docker_postgres", "plan.json")
        before = copy.deepcopy((model, plan))
        capacity_calc.analyze(model, plan)
        self.assertEqual((model, plan), before)


class PartialTests(unittest.TestCase):
    def test_scenario_covered_but_without_headroom(self):
        result = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"))
        ten = scenario(result, "10x")
        table = component(ten, "DynamoDB write capacity")
        self.assertAlmostEqual(table["utilization"], 0.8)
        self.assertEqual(table["status"], "warn")
        self.assertTrue(ten["covered"])
        self.assertFalse(ten["ready"])
        self.assertEqual(ten["failed_components"], [])
        self.assertNotIn("plan", result)

    def test_scenario_beyond_capacity_lists_failed_components(self):
        result = capacity_calc.analyze(support.artifact("docker_postgres", "model.json"))
        hundred = scenario(result, "100x")
        self.assertFalse(hundred["covered"])
        self.assertEqual(hundred["failed_components"], ["app DB connection pool", "Postgres max_connections"])
        self.assertTrue(scenario(result, "10x")["ready"])

    def test_assumed_baseline_is_flagged(self):
        result = capacity_calc.analyze(support.artifact("firebase_functions", "model.json"))
        self.assertIn("Baseline load is assumed; read absolute break points first.", result["warnings"])
        self.assertIsNone(result["target"])
        self.assertIsNone(result["target_ready"])

    def test_truncated_plan_is_incomplete(self):
        plan = support.artifact("docker_postgres", "plan.json")
        plan["steps"] = plan["steps"][:1]
        result = capacity_calc.analyze(support.artifact("docker_postgres", "model.json"), plan)["plan"]
        self.assertEqual(result["stop_reason"], "steps_exhausted")
        self.assertFalse(result["plan_complete"])
        self.assertFalse(result["reaches_max_scenario"])
        self.assertEqual(result["first_failure"]["component"], "app DB connection pool")
        self.assertTrue(any(w.startswith("Plan ends before 100x") for w in result["warnings"]))

    def test_budget_blocks_the_step(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        plan.update(baseline_monthly_cost=100, monthly_budget=120)
        result = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"), plan)["plan"]
        self.assertEqual(result["stop_reason"], "budget_exceeded")
        self.assertEqual(result["applied_step_count"], 0)
        self.assertEqual(result["blocked_step"]["index"], 1)
        self.assertAlmostEqual(result["blocked_step"]["proposed_total_monthly_cost"], 137.5)
        self.assertEqual(result["budget_status"], "within_budget")
        self.assertFalse(result["max_scenario_ready"])

    def test_unknown_step_cost_makes_totals_unknown(self):
        plan = support.artifact("firebase_functions", "plan.json")
        plan["steps"][0].update(monthly_cost_delta=None, cost_status="unknown")
        result = capacity_calc.analyze(support.artifact("firebase_functions", "model.json"), plan)["plan"]
        self.assertEqual(result["stop_reason"], "target_ready")
        self.assertIsNone(result["cumulative_delta"])
        self.assertIn("Step 1 cost is unknown; cumulative and total cost from this step on are unknown.",
                      result["warnings"])

    def test_costed_step_without_price_refs_is_flagged(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        del plan["steps"][0]["price_refs"]
        result = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"), plan)["plan"]
        self.assertIn("Step 1 has a cost but no price_refs; pricing is unverified.", result["warnings"])

    def test_zero_baseline_keeps_absolute_break_point(self):
        model = support.artifact("firebase_functions", "model.json")
        model["baseline"]["load"] = 0
        failure = capacity_calc.analyze(model)["first_failure"]
        self.assertEqual(failure["component"], "sms provider rate limit")
        self.assertAlmostEqual(failure["break_load"], 40)
        self.assertIsNone(failure["multiplier"])


class BadInputTests(unittest.TestCase):
    def assert_rejected(self, model, message, plan=None):
        with self.assertRaisesRegex(ValueError, message):
            capacity_calc.analyze(model, plan)

    def test_model_shape(self):
        for model, message in (([], "model must be an object"),
                               (None, "model must be an object"),
                               ({}, "model needs baseline.load"),
                               ({"baseline": {"load": 1}}, "non-empty components list"),
                               ({"baseline": {"load": 1}, "components": []}, "non-empty components list")):
            with self.subTest(model=model):
                self.assert_rejected(model, message)

    def test_invalid_model_fields(self):
        def set_component(**fields):
            return lambda m: m["components"][0].update(fields)

        cases = (
            (set_component(type="latency"), "type must be one of"),
            (set_component(limit=0), "limit must be positive"),
            (set_component(limit=-5), "limit must be positive"),
            (set_component(limit=True), "limit must be a finite number"),
            (set_component(limit="800"), "limit must be a finite number"),
            (set_component(limit=math.nan), "limit must be a finite number"),
            (set_component(limit=math.inf), "limit must be a finite number"),
            (set_component(evidence="functions/index.js:10"), "evidence must be a list"),
            (set_component(basis="guess"), "basis must be one of"),
            (set_component(type="storage", per_gb=1), "storage components need baseline.data_gb"),
            (lambda m: m["components"][0].pop("hold_ms"), "concurrency needs 'hold_ms'"),
            (lambda m: m["components"][0].pop("limit"), "missing 'limit'"),
            (lambda m: m["components"].append(copy.deepcopy(m["components"][0])), "duplicate component name"),
            (lambda m: m["baseline"].update(load=-1), "baseline.load must be nonnegative"),
            (lambda m: m["baseline"].update(status="guessed"), "baseline.status must be one of"),
            (lambda m: m["baseline"].update(status="measured", source=""), "needs a non-empty baseline.source"),
            (lambda m: m["baseline"].update(rate_basis="minute"), "load_unit and rate_basis conflict"),
            (lambda m: m.update(warn_at=1.5), "warn_at must be at most 1"),
            (lambda m: m.update(scenarios=[]), "scenarios must be a non-empty list"),
            (lambda m: m.update(scenarios=[1, 1]), "scenario names must be unique"),
            (lambda m: m.update(target="1000x"), "target names unknown scenario '1000x'"),
        )
        for change, message in cases:
            with self.subTest(message=message):
                model = support.artifact("firebase_functions", "model.json")
                change(model)
                self.assert_rejected(model, message)

    def test_invalid_plans(self):
        def set_step(**fields):
            return lambda p: p["steps"][0].update(fields)

        cases = (
            (lambda p: p.update(steps=[]), "plan needs a non-empty steps list"),
            (lambda p: p.pop("steps"), "plan needs a non-empty steps list"),
            (lambda p: p.update(steps=["raise the limit"]), "step 1 must be an object"),
            (lambda p: p["steps"][0].pop("title"), "step 1.title must be a non-empty string"),
            (lambda p: p["steps"][0].pop("monthly_cost_delta"), "or null with cost_status 'unknown'"),
            (set_step(monthly_cost_delta="25"), "monthly_cost_delta must be a finite number"),
            (set_step(status="maybe"), "step 1.status must be one of"),
            (set_step(status="conditional"), "step 1.condition must be a non-empty string"),
            (set_step(changes={"no such component": {"limit": 5}}), "changes names unknown component"),
            (set_step(changes={"sms provider rate limit": {"limit": 0}}), "limit must be positive"),
            (set_step(changes={}, remove_components=["function concurrent requests", "sms provider rate limit"]),
             "no components left"),
            (lambda p: p.update(target="1000x"), "target names unknown scenario '1000x'"),
            (lambda p: p.update(monthly_budget=-1), "monthly_budget must be nonnegative"),
        )
        for change, message in cases:
            with self.subTest(message=message):
                plan = support.artifact("firebase_functions", "plan.json")
                change(plan)
                self.assert_rejected(support.artifact("firebase_functions", "model.json"), message, plan)

    def test_plan_must_be_an_object(self):
        self.assert_rejected(support.artifact("firebase_functions", "model.json"),
                             "plan needs a non-empty steps list", plan=[])


def with_component(fixture, **fields):
    """A fixture model plus one extra component."""
    model = support.artifact(fixture, "model.json")
    model["components"].append({"limit_source": "test", **fields})
    return model


def row(result, scenario_name, name):
    return component(scenario(result, scenario_name), name)


class MemoryTests(unittest.TestCase):
    # firebase fixture: 5 rps. 5 arrivals/s x 0.2 s = 1 request in flight.
    MEMORY = {"name": "instance memory", "type": "memory", "per_request_mb": 2, "hold_ms": 200, "limit": 256}

    def test_demand_is_per_instance_mb(self):
        result = capacity_calc.analyze(with_component("firebase_functions", **self.MEMORY, instances=10))
        memory = row(result, "1x", "instance memory")
        self.assertAlmostEqual(memory["demand"], 0.2)  # 1 in flight x 2 MB / 10 instances
        self.assertAlmostEqual(memory["break_arrival_rate"], 6400)
        self.assertAlmostEqual(memory["break_multiplier"], 1280)
        self.assertAlmostEqual(row(result, "10x", "instance memory")["utilization"], 2 / 256)
        self.assertEqual(result["first_failure"]["component"], "sms provider rate limit")

    def test_instances_default_to_one(self):
        result = capacity_calc.analyze(with_component("firebase_functions", **self.MEMORY))
        self.assertAlmostEqual(row(result, "1x", "instance memory")["demand"], 2)
        self.assertAlmostEqual(row(result, "1x", "instance memory")["break_arrival_rate"], 640)

    def test_memory_can_fail_first(self):
        model = with_component("firebase_functions", **{**self.MEMORY, "per_request_mb": 512})
        result = capacity_calc.analyze(model)
        self.assertEqual(scenario(result, "1x")["failed_components"], ["instance memory"])
        failure = result["first_failure"]
        self.assertEqual(failure["component"], "instance memory")
        self.assertAlmostEqual(failure["break_load"], 2.5)
        self.assertAlmostEqual(failure["multiplier"], 0.5)

    def test_plan_step_adds_instances(self):
        model = with_component("firebase_functions", **{**self.MEMORY, "per_request_mb": 512})
        plan = {"target": "10x", "steps": [
            {"title": "Run 100 instances", "changes": {"instance memory": {"instances": 100}},
             "monthly_cost_delta": 0},
            {"title": "Upgrade the SMS plan", "changes": {"sms provider rate limit": {"limit": 100}},
             "monthly_cost_delta": 0}]}
        result = capacity_calc.analyze(model, plan)["plan"]
        self.assertEqual(result["stop_reason"], "target_ready")
        self.assertAlmostEqual(component(result["target"], "instance memory")["utilization"], 0.2)

    def test_zero_baseline_ranks_by_arrival_rate(self):
        model = with_component("firebase_functions", **{**self.MEMORY, "per_request_mb": 512})
        model["baseline"]["load"] = 0
        failure = capacity_calc.analyze(model)["first_failure"]
        self.assertEqual((failure["component"], failure["multiplier"]), ("instance memory", None))
        self.assertAlmostEqual(failure["break_load"], 2.5)

    def test_report_renders(self):
        report = capacity_calc.scenario_report(with_component("firebase_functions", **self.MEMORY))
        self.assertIn("| instance memory | memory | 256 | 1% | 8% | 640 arrivals/s / 128.00x |", report)

    def test_bad_memory_components(self):
        cases = ((lambda c: c.pop("per_request_mb"), "needs 'per_request_mb'"),
                 (lambda c: c.pop("hold_ms"), "memory needs 'hold_ms'"),
                 (lambda c: c.update(per_request_mb=-1), "per_request_mb must be nonnegative"),
                 (lambda c: c.update(instances=0), "instances must be positive"),
                 (lambda c: c.update(instances="10"), "instances must be a finite number"))
        for change, message in cases:
            with self.subTest(message=message):
                fields = dict(self.MEMORY)
                change(fields)
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(with_component("firebase_functions", **fields))

    def test_memory_needs_a_per_second_rate(self):
        model = with_component("firebase_functions", **self.MEMORY)
        model["components"] = model["components"][1:]  # drop the concurrency component
        model["baseline"].update(rate_basis="minute", load_unit="requests/minute")
        with self.assertRaisesRegex(ValueError, "concurrency requires a per-second rate_basis"):
            capacity_calc.analyze(model)


class CacheTests(unittest.TestCase):
    # terraform fixture: 2 rps.
    CACHE = {"name": "origin behind cache", "type": "cache", "per_request": 1, "hit_ratio": 0.9, "limit": 25}

    def analyze(self, **fields):
        return capacity_calc.analyze(with_component("terraform_lambda", **{**self.CACHE, **fields}))

    def test_only_misses_reach_the_limit(self):
        result = self.analyze()
        origin = row(result, "1x", "origin behind cache")
        self.assertAlmostEqual(origin["demand"], 0.2)  # 2 rps x (1 - 0.9)
        self.assertAlmostEqual(origin["break_load"], 250)
        self.assertAlmostEqual(origin["break_multiplier"], 125)
        self.assertAlmostEqual(row(result, "10x", "origin behind cache")["utilization"], 0.08)

    def test_cold_cache_equals_throughput(self):
        cold = row(self.analyze(hit_ratio=0), "10x", "origin behind cache")
        table = row(self.analyze(hit_ratio=0), "10x", "DynamoDB write capacity")
        for key in ("demand", "utilization", "break_load", "break_multiplier", "status"):
            self.assertEqual(cold[key], table[key])

    def test_full_hit_ratio_has_no_downstream_demand(self):
        origin = row(self.analyze(hit_ratio=1), "10x", "origin behind cache")
        self.assertEqual(origin["demand"], 0)
        self.assertEqual(origin["demand_status"], "no demand under this scenario")
        self.assertIsNone(origin["break_load"])
        self.assertIsNone(origin["break_multiplier"])

    def test_cache_can_fail_first_and_a_step_changes_the_hit_ratio(self):
        model = with_component("terraform_lambda", **{**self.CACHE, "hit_ratio": 0.5, "limit": 5})
        failure = capacity_calc.analyze(model)["first_failure"]
        self.assertEqual(failure["component"], "origin behind cache")
        self.assertAlmostEqual(failure["break_load"], 10)
        plan = {"steps": [{"title": "Cache more routes", "changes": {"origin behind cache": {"hit_ratio": 0.95}},
                           "monthly_cost_delta": 0}]}
        after = capacity_calc.analyze(model, plan)["plan"]["first_failure"]
        self.assertEqual(after["component"], "DynamoDB write capacity")

    def test_zero_baseline_ranks_by_break_load(self):
        model = with_component("terraform_lambda", **{**self.CACHE, "hit_ratio": 0.5, "limit": 5})
        model["baseline"]["load"] = 0
        failure = capacity_calc.analyze(model)["first_failure"]
        self.assertEqual(failure["component"], "origin behind cache")
        self.assertAlmostEqual(failure["break_load"], 10)

    def test_report_renders(self):
        report = capacity_calc.scenario_report(with_component("terraform_lambda", **self.CACHE))
        self.assertIn("| origin behind cache | cache | 25 | 1% | 8% | 250 rps / 125.00x |", report)

    def test_bad_hit_ratio(self):
        cases = ((lambda c: c.pop("hit_ratio"), "cache needs 'hit_ratio'"),
                 (lambda c: c.update(hit_ratio=1.5), "hit_ratio must be at most 1"),
                 (lambda c: c.update(hit_ratio=-0.1), "hit_ratio must be nonnegative"),
                 (lambda c: c.update(hit_ratio="0.9"), "hit_ratio must be a finite number"),
                 (lambda c: c.update(hit_ratio=True), "hit_ratio must be a finite number"),
                 (lambda c: c.pop("per_request"), "needs 'per_request'"))
        for change, message in cases:
            with self.subTest(message=message):
                fields = dict(self.CACHE)
                change(fields)
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(with_component("terraform_lambda", **fields))

    def test_plan_step_with_bad_hit_ratio_is_rejected(self):
        plan = {"steps": [{"title": "Cache everything", "changes": {"origin behind cache": {"hit_ratio": 2}},
                           "monthly_cost_delta": 0}]}
        with self.assertRaisesRegex(ValueError, "step 1 'origin behind cache'.hit_ratio must be at most 1"):
            capacity_calc.analyze(with_component("terraform_lambda", **self.CACHE), plan)


class CurveTests(unittest.TestCase):
    TABLE = "DynamoDB write capacity"  # terraform fixture: 2 rps x 1 against a limit of 25

    def model(self, curve, component_name=TABLE, **baseline):
        model = support.artifact("terraform_lambda", "model.json")
        model["baseline"].update({"data_gb": 10, **baseline})
        next(c for c in model["components"] if c["name"] == component_name)["curve"] = curve
        return model

    def test_models_without_a_curve_are_unchanged(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                plain = capacity_calc.analyze(support.artifact(name, "model.json"))
                model = support.artifact(name, "model.json")
                for c in model["components"]:
                    c["curve"] = {"by": "load", "exponent": 0}
                flat = capacity_calc.analyze(model)
                self.assertEqual(flat["first_failure"], plain["first_failure"])
                for flat_s, plain_s in zip(flat["scenarios"], plain["scenarios"]):
                    for flat_c, plain_c in zip(flat_s["components"], plain_s["components"]):
                        for key in ("demand", "utilization", "status", "break_multiplier"):
                            self.assertAlmostEqual(flat_c[key], plain_c[key])
                self.assertFalse(any(w.startswith("Curve on") for w in plain["warnings"]))

    def test_per_request_cost_growing_with_data(self):
        result = capacity_calc.analyze(self.model({"by": "data_gb", "exponent": 1}))
        self.assertAlmostEqual(row(result, "1x", self.TABLE)["demand"], 2)
        ten = row(result, "10x", self.TABLE)
        self.assertAlmostEqual(ten["demand"], 200)  # 10x load x 10x cost per request
        self.assertEqual(ten["status"], "fail")
        self.assertAlmostEqual(ten["break_multiplier"], math.sqrt(12.5))
        self.assertAlmostEqual(ten["safe_multiplier"], math.sqrt(12.5 * 0.7))
        self.assertAlmostEqual(ten["break_load"], 25)  # at today's data size
        failure = result["first_failure"]
        self.assertEqual(failure["component"], self.TABLE)
        self.assertAlmostEqual(failure["break_load"], 2 * math.sqrt(12.5))
        self.assertAlmostEqual(failure["safe_multiplier"], math.sqrt(12.5 * 0.7))
        self.assertTrue(any(w.startswith(f"Curve on '{self.TABLE}'") for w in result["warnings"]))

    def test_curve_follows_its_own_scenario_factor(self):
        model = self.model({"by": "data_gb", "exponent": 2})
        model["scenarios"] = [{"name": "more data", "load_factor": 1, "data_factor": 3},
                              {"name": "more load", "load_factor": 3, "data_factor": 1}]
        result = capacity_calc.analyze(model)
        self.assertAlmostEqual(row(result, "more data", self.TABLE)["demand"], 18)
        self.assertAlmostEqual(row(result, "more load", self.TABLE)["demand"], 6)

    def test_curve_on_the_components_own_driver_is_solved(self):
        result = capacity_calc.analyze(self.model({"by": "load", "exponent": 1}))
        table = row(result, "1x", self.TABLE)
        self.assertAlmostEqual(table["break_load"], math.sqrt(50))  # L x (L / 2) = 25
        self.assertAlmostEqual(table["break_multiplier"], math.sqrt(12.5))
        self.assertAlmostEqual(table["break_load"], 2 * table["break_multiplier"])
        at_break = self.model({"by": "load", "exponent": 1})
        at_break["scenarios"] = [table["break_multiplier"]]
        self.assertAlmostEqual(capacity_calc.analyze(at_break)["scenarios"][0]["components"][1]["utilization"], 1)

    def test_conditional_thresholds_use_each_driver_at_the_target(self):
        model = self.model({"by": "data_gb", "exponent": 1})
        model["target"] = {"name": "launch", "load_factor": 10, "data_factor": 2}
        model["components"].append({"name": "disk", "type": "storage", "per_gb": 1, "limit": 100})
        target = capacity_calc.analyze(model)["target"]
        table, disk = (row["conditional_limit"] for row in target["components"][1:])
        self.assertEqual((table["unit"], table["at_target"]["value"], table["today"]), ("rps", 12.5, 1.25))
        self.assertEqual((disk["unit"], disk["at_target"]["value"], disk["today"]), ("GB", 100, 50))
        model["target"]["load_factor"] = 0
        self.assertIsNone(capacity_calc.analyze(model)["target"]["components"][1]["conditional_limit"]["today"])

    def test_curve_on_concurrency_and_storage(self):
        model = self.model({"by": "load", "exponent": 0.5}, "Lambda reserved concurrency")
        model["components"].append({"name": "disk", "type": "storage", "per_gb": 1, "limit": 1000,
                                    "limit_source": "test", "curve": {"by": "data_gb", "exponent": 1}})
        result = capacity_calc.analyze(model)
        function = row(result, "1x", "Lambda reserved concurrency")
        self.assertAlmostEqual(function["break_multiplier"], (50 / 0.24) ** (1 / 1.5))
        self.assertAlmostEqual(function["break_arrival_rate"], 2 * function["break_multiplier"])
        disk = row(result, "10x", "disk")
        self.assertAlmostEqual(disk["demand"], 1000)  # 100 GB x 10
        self.assertAlmostEqual(disk["break_data_gb"], 100)
        self.assertAlmostEqual(disk["break_multiplier"], 10)

    def test_plan_step_removes_a_curve(self):
        plan = {"steps": [{"title": "Add the missing index", "changes": {self.TABLE: {"curve": None, "limit": 100}},
                           "monthly_cost_delta": 0}]}
        result = capacity_calc.analyze(self.model({"by": "data_gb", "exponent": 1}), plan)["plan"]
        self.assertFalse(result["initial"]["scenarios"][1]["covered"])
        self.assertTrue(result["plan_complete"])

    def test_bad_curves(self):
        cases = (("by data_gb", "curve needs 'by'"),
                 ({"exponent": 1}, "curve needs 'by'"),
                 ({"by": "users", "exponent": 1}, "curve needs 'by'"),
                 ({"by": "load"}, "curve.exponent must be a finite number"),
                 ({"by": "load", "exponent": -1}, "curve.exponent must be nonnegative"),
                 ({"by": "load", "exponent": "2"}, "curve.exponent must be a finite number"),
                 ({"by": "load", "exponent": 1e308}, "must be a finite number"))
        for curve, message in cases:
            with self.subTest(curve=curve):
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(self.model(curve))

    def test_curve_needs_a_positive_baseline_driver(self):
        with self.assertRaisesRegex(ValueError, "curve by load needs a positive baseline.load"):
            capacity_calc.analyze(self.model({"by": "load", "exponent": 1}, load=0))
        with self.assertRaisesRegex(ValueError, "curve by data_gb needs a positive baseline.data_gb"):
            capacity_calc.analyze(self.model({"by": "data_gb", "exponent": 1}, data_gb=0))
        no_data = self.model({"by": "data_gb", "exponent": 1})
        del no_data["baseline"]["data_gb"]
        with self.assertRaisesRegex(ValueError, "curve by data_gb needs a positive baseline.data_gb"):
            capacity_calc.analyze(no_data)


def prices(**unit_prices):
    """A prices.json object with one USD entry per id."""
    return {"entries": [{"id": ref, "unit_price": price, "currency": "USD"} for ref, price in unit_prices.items()]}


class UsageCostTests(unittest.TestCase):
    # terraform fixture: 2 rps, per second. 2 x 730 h x 3600 s = 5,256,000 requests per month at 1x.
    MONTH = 5_256_000
    WRITES = {"name": "table writes", "price_ref": "write", "per_request": 1}

    def model(self, *usage, **baseline):
        model = support.artifact("terraform_lambda", "model.json")
        model["baseline"].update(baseline)
        model["usage_costs"] = [dict(u) for u in usage]
        return model

    def usage(self, result, scenario_name, index=0):
        return scenario(result, scenario_name)["usage_costs"][index]

    def test_cost_scales_with_load(self):
        result = capacity_calc.analyze(self.model(self.WRITES), prices=prices(write=0.001))
        one, ten = self.usage(result, "1x"), self.usage(result, "10x")
        self.assertEqual(one["units_per_month"], self.MONTH)
        self.assertEqual((one["status"], one["currency"], one["unit_price"]), ("priced", "USD", 0.001))
        self.assertAlmostEqual(one["monthly_cost"], 5256.0)
        self.assertAlmostEqual(ten["monthly_cost"], 52560.0)
        self.assertAlmostEqual(scenario(result, "10x")["monthly_usage_cost"], 52560.0)
        self.assertEqual(scenario(result, "10x")["usage_currency"], "USD")
        self.assertTrue(any(w.startswith("Usage cost uses 730 hours per month") for w in result["warnings"]))

    def test_rate_basis_sets_the_month(self):
        for basis, unit, per_month in (("minute", "requests/minute", 43_800), ("hour", "requests/hour", 730),
                                       ("day", "requests/day", 730 / 24)):
            with self.subTest(basis=basis):
                model = self.model(self.WRITES, rate_basis=basis, load_unit=unit)
                model["components"] = model["components"][1:]  # concurrency needs a per-second rate
                result = capacity_calc.analyze(model, prices=prices(write=1))
                self.assertAlmostEqual(self.usage(result, "1x")["monthly_cost"], 2 * per_month)

    def test_free_units_boundary(self):
        for free, billable_1x in ((self.MONTH - 1, 1), (self.MONTH, 0), (self.MONTH + 1, 0)):
            with self.subTest(free=free):
                result = capacity_calc.analyze(self.model({**self.WRITES, "free_units_per_month": free}),
                                               prices=prices(write=0.001))
                one = self.usage(result, "1x")
                self.assertEqual(one["billable_units"], billable_1x)
                self.assertAlmostEqual(one["monthly_cost"], billable_1x * 0.001)
                self.assertEqual(one["status"], "priced")  # inside the free tier the cost is a known 0
                self.assertAlmostEqual(self.usage(result, "10x")["monthly_cost"], (10 * self.MONTH - free) * 0.001)

    def test_per_gb_follows_the_data_factor(self):
        model = self.model({"name": "table storage", "price_ref": "gb", "per_gb": 1}, self.WRITES, data_gb=10)
        model["scenarios"] = [1, {"name": "more data", "load_factor": 1, "data_factor": 4}]
        result = capacity_calc.analyze(model, prices=prices(gb=0.25, write=0))
        self.assertAlmostEqual(self.usage(result, "1x")["monthly_cost"], 2.5)
        self.assertAlmostEqual(self.usage(result, "more data")["monthly_cost"], 10.0)
        self.assertEqual(self.usage(result, "more data", 1)["units_per_month"], self.MONTH)
        self.assertAlmostEqual(scenario(result, "more data")["monthly_usage_cost"], 10.0)

    def test_unknown_price_is_null_not_zero(self):
        cases = (None, {}, {"entries": []}, prices(other=1), prices(write=None), prices(write="0.001"),
                 prices(write=True), prices(write=-1), prices(write=math.nan), [], {"entries": "write"})
        for given in cases:
            with self.subTest(prices=given):
                result = capacity_calc.analyze(self.model(self.WRITES), prices=given)
                one = self.usage(result, "1x")
                self.assertEqual(one["status"], "unknown price")
                self.assertIsNone(one["monthly_cost"])
                self.assertEqual(one["units_per_month"], self.MONTH)
                self.assertIsNone(scenario(result, "10x")["monthly_usage_cost"])
                self.assertIn("Usage cost is unknown, not zero, for: table writes (unknown price).", result["warnings"])

    def test_one_unknown_entry_makes_the_total_unknown(self):
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        result = capacity_calc.analyze(model, prices=prices(write=0.001))
        self.assertAlmostEqual(self.usage(result, "1x")["monthly_cost"], 5256.0)
        self.assertIsNone(self.usage(result, "1x", 1)["monthly_cost"])
        self.assertIsNone(scenario(result, "1x")["monthly_usage_cost"])

    def test_unknown_baseline_is_null_not_zero(self):
        storage = {"name": "table storage", "price_ref": "write", "per_gb": 1}
        models = {"status unknown": self.model(self.WRITES, status="unknown"),
                  "no data_gb": self.model(storage),
                  "unit without a rate basis": self.model(self.WRITES, load_unit="orders")}
        del models["unit without a rate basis"]["baseline"]["load_kind"]
        del models["unit without a rate basis"]["baseline"]["rate_basis"]
        models["unit without a rate basis"]["components"] = models["unit without a rate basis"]["components"][1:]
        no_status = self.model(self.WRITES)
        del no_status["baseline"]["status"]
        models["status missing"] = no_status
        for label, model in models.items():
            with self.subTest(case=label):
                result = capacity_calc.analyze(model, prices=prices(write=0.001))
                one = self.usage(result, "1x")
                self.assertEqual(one["status"], "unknown baseline")
                self.assertIsNone(one["units_per_month"])
                self.assertIsNone(one["monthly_cost"])
                self.assertIsNone(scenario(result, "1x")["monthly_usage_cost"])

    def test_zero_known_load_costs_a_known_zero(self):
        result = capacity_calc.analyze(self.model(self.WRITES, load=0), prices=prices(write=0.001))
        self.assertEqual(self.usage(result, "10x")["monthly_cost"], 0)
        self.assertEqual(self.usage(result, "10x")["status"], "priced")

    def test_mixed_currencies_are_not_summed(self):
        given = prices(write=0.001, log=0.002)
        given["entries"][1]["currency"] = "EUR"
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        result = capacity_calc.analyze(model, prices=given)
        self.assertAlmostEqual(self.usage(result, "1x", 1)["monthly_cost"], 10512.0)
        self.assertIsNone(scenario(result, "1x")["monthly_usage_cost"])
        self.assertIsNone(scenario(result, "1x")["usage_currency"])
        self.assertIn("Usage costs cite more than one currency; they are not summed or converted.", result["warnings"])

    def batch_model(self, **baseline):
        return {"baseline": {"load": 1000, "load_unit": "records/run", "load_kind": "batch", "status": "documented",
                             "source": "jobs/crontab:1", "runs_per_month": 30, **baseline},
                "scenarios": [1, 10],
                "components": [{"name": "job budget", "type": "throughput", "per_unit": 3.0, "limit": 5400,
                                "limit_source": "test"}],
                "usage_costs": [{"name": "vendor calls", "price_ref": "call", "per_unit": 1,
                                 "free_units_per_month": 25_000}]}

    def test_batch_model_uses_runs_per_month(self):
        result = capacity_calc.analyze(self.batch_model(), prices=prices(call=0.002))
        one, ten = self.usage(result, "1x"), self.usage(result, "10x")
        self.assertEqual(one["units_per_month"], 30_000)  # 1000 records x 30 runs
        self.assertAlmostEqual(one["monthly_cost"], 10.0)  # 5,000 billable
        self.assertAlmostEqual(ten["monthly_cost"], 550.0)  # 275,000 billable
        self.assertEqual(scenario(result, "10x")["failed_components"], ["job budget"])

    def test_batch_model_without_runs_per_month_is_unknown(self):
        model = self.batch_model()
        del model["baseline"]["runs_per_month"]
        one = self.usage(capacity_calc.analyze(model, prices=prices(call=0.002)), "1x")
        self.assertEqual((one["status"], one["monthly_cost"]), ("unknown baseline", None))

    def plan(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        plan["steps"].append({"title": "Batch writes and drop logs", "monthly_cost_delta": 0,
                              "usage_costs": [{**self.WRITES, "per_request": 0.5}], "remove_usage_costs": ["logs"]})
        return plan

    def test_usage_cost_before_and_after_each_step(self):
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        result = capacity_calc.analyze(model, self.plan(), prices(write=0.001, log=0.002))["plan"]
        totals = [[s["monthly_usage_cost"] for s in row["scenarios"]]
                  for row in (result["initial"], *result["steps"], result)]
        for got, want in zip(totals, ([15768.0, 157680.0], [15768.0, 157680.0], [2628.0, 26280.0], [2628.0, 26280.0])):
            for a, b in zip(got, want):
                self.assertAlmostEqual(a, b)
        self.assertEqual([u["name"] for u in result["steps"][1]["scenarios"][0]["usage_costs"]], ["table writes"])

    def test_fixed_step_deltas_are_unchanged_by_usage_costs(self):
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        plan = self.plan()
        plan.update(baseline_monthly_cost=100, monthly_budget=200)
        with_usage = capacity_calc.analyze(model, plan, prices(write=0.001, log=0.002))["plan"]
        plain_plan = support.artifact("terraform_lambda", "plan.json")
        plain_plan.update(baseline_monthly_cost=100, monthly_budget=200)
        plain = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"), plain_plan)["plan"]
        for key in ("cumulative_delta", "total_monthly_cost", "budget_status", "plan_complete", "blocked_step"):
            self.assertEqual(with_usage[key], plain[key])
        self.assertEqual(with_usage["total_monthly_cost"], 137.5)  # usage cost is not added
        self.assertIn("monthly_budget is checked against fixed cost only; usage cost is reported per scenario.",
                      with_usage["warnings"])

    def budget_plan(self, budget, unit_prices=None, **plan_fields):
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        plan = self.plan()
        plan.update(baseline_monthly_cost=100, **({} if budget is None else {"monthly_budget": budget}), **plan_fields)
        return capacity_calc.analyze(model, plan, prices(**(unit_prices or {"write": 0.001, "log": 0.002})))["plan"]

    def test_usage_over_budget_is_reported_next_to_the_fixed_total(self):
        result = self.budget_plan(200)
        # Largest scenario is 10x: 26,280 of usage against a 200 budget; the fixed total stays 137.5.
        self.assertAlmostEqual(result["max_scenario_usage_cost"], 26280.0)
        self.assertEqual((result["max_scenario"], result["max_scenario_usage_currency"]), ("10x", "USD"))
        self.assertIs(result["usage_over_budget"], True)
        self.assertEqual((result["total_monthly_cost"], result["budget_status"]), (137.5, "within_budget"))
        self.assertIsNone(result["blocked_step"])  # the flag never blocks a step
        self.assertEqual(result["applied_step_count"], 2)
        self.assertAlmostEqual(result["initial"]["max_scenario_usage_cost"], 157680.0)
        self.assertEqual([s["usage_over_budget"] for s in result["steps"]], [True, True])
        self.assertNotIn("max_scenario_usage_cost_usd", result)

    def test_usage_within_budget_even_when_the_sum_would_not_be(self):
        result = self.budget_plan(26300)  # 137.5 fixed + 26,280 usage is over 26,300; neither is alone
        self.assertIs(result["usage_over_budget"], False)
        self.assertEqual(result["budget_status"], "within_budget")

    def test_usage_over_budget_is_unknown_without_a_comparable_amount(self):
        for label, result in (("no budget", self.budget_plan(None)),
                              ("other currency", self.budget_plan(200, currency="EUR"))):
            with self.subTest(case=label):
                self.assertIsNone(result["usage_over_budget"])
        # The log price is unknown until step 2 removes that usage cost: unknown first, then a real answer.
        unpriced = self.budget_plan(200, {"write": 0.001})
        self.assertEqual((unpriced["initial"]["max_scenario_usage_cost"], unpriced["initial"]["usage_over_budget"]),
                         (None, None))
        self.assertIs(unpriced["usage_over_budget"], True)

    def test_plan_report_shows_usage_over_budget(self):
        self.assertIn("Usage cost at 10x: USD 26,280.00 per month, next to fixed total USD 137.50 (not added). "
                      "Usage over budget: true.", capacity_calc._render_plan(self.budget_plan(200)))
        self.assertIn("Usage over budget: unknown.", capacity_calc._render_plan(self.budget_plan(None)))
        plain = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"),
                                      support.artifact("terraform_lambda", "plan.json"))["plan"]
        self.assertNotIn("usage_over_budget", plain)
        self.assertNotIn("Usage over budget", capacity_calc._render_plan(plain))

    def test_step_can_add_the_first_usage_cost(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        plan["steps"][0]["usage_costs"] = [self.WRITES]
        result = capacity_calc.analyze(support.artifact("terraform_lambda", "model.json"), plan, prices(write=0.001))
        self.assertNotIn("usage_costs", result["plan"]["initial"]["scenarios"][0])
        self.assertAlmostEqual(result["plan"]["steps"][0]["scenarios"][0]["monthly_usage_cost"], 5256.0)

    def test_models_without_usage_costs_are_unchanged(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                result = capacity_calc.analyze(support.artifact(name, "model.json"), support.artifact(name, "plan.json"),
                                               support.artifact(name, "prices.json"))
                plain = capacity_calc.analyze(support.artifact(name, "model.json"), support.artifact(name, "plan.json"))
                self.assertEqual(result, plain)
                self.assertNotIn("usage_costs", result["scenarios"][0])
                self.assertNotIn("monthly_usage_cost", result["plan"]["scenarios"][0])

    def test_reports_render_usage_cost(self):
        model = self.model(self.WRITES, {"name": "logs", "price_ref": "log", "per_request": 1})
        result = capacity_calc.analyze(model, self.plan(), prices(write=0.001))
        report = capacity_calc._render_scenarios(result)
        self.assertIn("| Usage cost per month | 1x | 10x |", report)
        self.assertIn("| table writes | USD 5,256.00 | USD 52,560.00 |", report)
        self.assertIn("| logs | unknown | unknown |", report)
        self.assertIn("| Total | unknown | unknown |", report)
        plan_report = capacity_calc._render_plan(result["plan"])
        self.assertIn("Usage cost per month after 0. Current: 1x unknown, 10x unknown.", plan_report)
        self.assertIn("Usage cost per month after 2. Batch writes and drop logs: 1x USD 2,628.00, 10x USD 26,280.00.",
                      plan_report)

    def test_inputs_are_not_mutated(self):
        model = self.model({**self.WRITES, "per_unit": 1}, {"name": "logs", "price_ref": "log", "per_request": 1})
        plan, given = self.plan(), prices(write=0.001)
        del model["usage_costs"][0]["per_request"]
        before = copy.deepcopy((model, plan, given))
        capacity_calc.analyze(model, plan, given)
        self.assertEqual((model, plan, given), before)

    def test_bad_usage_costs(self):
        cases = (({"usage_costs": {}}, "usage_costs must be a list"),
                 ({"usage_costs": ["table writes"]}, "must be an object"),
                 ({"usage_costs": [{"price_ref": "write", "per_request": 1}]}, "name must be a non-empty string"),
                 ({"usage_costs": [{"name": "w", "per_request": 1}]}, "price_ref must be a non-empty string"),
                 ({"usage_costs": [{"name": "w", "price_ref": "write"}]}, "exactly one of 'per_request' or 'per_gb'"),
                 ({"usage_costs": [{"name": "w", "price_ref": "write", "per_request": 1, "per_gb": 1}]},
                  "exactly one of 'per_request' or 'per_gb'"),
                 ({"usage_costs": [{**self.WRITES, "per_request": -1}]}, "per_request must be nonnegative"),
                 ({"usage_costs": [{**self.WRITES, "free_units_per_month": -1}]},
                  "free_units_per_month must be nonnegative"),
                 ({"usage_costs": [{**self.WRITES, "free_units_per_month": "2"}]},
                  "free_units_per_month must be a finite number"),
                 ({"usage_costs": [self.WRITES, self.WRITES]}, "usage_costs names must be unique"))
        for fields, message in cases:
            with self.subTest(message=message):
                model = support.artifact("terraform_lambda", "model.json")
                model.update(copy.deepcopy(fields))
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(model)
        with self.assertRaisesRegex(ValueError, "baseline.runs_per_month must be nonnegative"):
            capacity_calc.analyze(self.batch_model(runs_per_month=-1))

    def test_bad_usage_costs_in_a_step(self):
        cases = (({"remove_usage_costs": ["logs"]}, "remove_usage_costs names unknown usage cost 'logs'"),
                 ({"usage_costs": {}}, "usage_costs and remove_usage_costs must be lists"),
                 ({"usage_costs": [{"name": "w", "price_ref": "write"}]}, "step 1 usage_costs\\[0\\] 'w': needs exactly one"))
        for fields, message in cases:
            with self.subTest(message=message):
                plan = support.artifact("terraform_lambda", "plan.json")
                plan["steps"][0].update(fields)
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(self.model(self.WRITES), plan)


class CurrencyNameTests(unittest.TestCase):
    NAMES = ("monthly_cost_delta", "cumulative_delta", "total_monthly_cost", "baseline_monthly_cost", "monthly_budget")

    def analyze(self, change=None, model_change=None):
        model = support.artifact("terraform_lambda", "model.json")
        plan = support.artifact("terraform_lambda", "plan.json")
        plan.update(baseline_monthly_cost=100, monthly_budget=200)
        if change:
            change(plan)
        if model_change:
            model_change(model)
        return capacity_calc.analyze(model, plan)["plan"]

    @staticmethod
    def to_legacy(plan):
        del plan["currency"]
        for key in ("baseline_monthly_cost", "monthly_budget"):
            plan[f"{key}_usd"] = plan.pop(key)
        for step in plan["steps"]:
            step["monthly_cost_delta_usd"] = step.pop("monthly_cost_delta")

    def test_currency_defaults_to_usd(self):
        self.assertEqual(self.analyze(lambda p: p.pop("currency"))["currency"], "USD")
        self.assertEqual(self.analyze(lambda p: p.update(currency="eur"))["currency"], "EUR")

    def test_legacy_names_give_the_same_result(self):
        self.assertEqual(self.analyze(self.to_legacy), self.analyze())

    def test_usd_result_repeats_money_keys_under_legacy_names(self):
        result = self.analyze()
        self.assertEqual((result["total_monthly_cost"], result["cumulative_delta"]), (137.5, 37.5))
        for row in (result, result["initial"], result["steps"][0]):
            for key in self.NAMES:
                if key in row:
                    self.assertEqual(row[f"{key}_usd"], row[key])
        self.assertEqual(result["steps"][0]["monthly_cost_delta_usd"], 37.5)
        blocked = self.analyze(lambda p: p.update(monthly_budget=120))["blocked_step"]
        self.assertEqual(blocked["proposed_total_monthly_cost_usd"], blocked["proposed_total_monthly_cost"])
        self.assertEqual(blocked["monthly_cost_delta_usd"], 37.5)

    def test_other_currency_result_has_no_usd_keys(self):
        result = self.analyze(lambda p: p.update(currency="EUR", monthly_budget=120))
        self.assertNotIn("_usd", json.dumps(result))
        self.assertEqual((result["currency"], result["total_monthly_cost"], result["monthly_budget"]), ("EUR", 100, 120))
        self.assertEqual(result["blocked_step"]["proposed_total_monthly_cost"], 137.5)

    def test_same_value_in_both_forms_is_accepted(self):
        def both(plan):
            plan.update(baseline_monthly_cost_usd=100, monthly_budget_usd=200)
            plan["steps"][0]["monthly_cost_delta_usd"] = 37.5

        self.assertEqual(self.analyze(both), self.analyze())

    def test_different_values_in_both_forms_are_rejected(self):
        cases = ((lambda p: p["steps"][0].update(monthly_cost_delta_usd=40),
                  "step 1.monthly_cost_delta and monthly_cost_delta_usd conflict"),
                 (lambda p: p["steps"][0].update(monthly_cost_delta_usd=None),
                  "step 1.monthly_cost_delta and monthly_cost_delta_usd conflict"),
                 (lambda p: p.update(baseline_monthly_cost_usd=90),
                  "baseline_monthly_cost and baseline_monthly_cost_usd conflict"),
                 (lambda p: p.update(monthly_budget_usd=300), "monthly_budget and monthly_budget_usd conflict"))
        for change, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.analyze(change)
        with self.assertRaisesRegex(ValueError, "monthly_budget and monthly_budget_usd conflict"):
            self.analyze(model_change=lambda m: m.update(monthly_budget=1, monthly_budget_usd=2))

    def test_plan_value_wins_over_the_model_in_either_form(self):
        result = self.analyze(model_change=lambda m: m.update(baseline_monthly_cost_usd=50, monthly_budget=60))
        self.assertEqual((result["baseline_monthly_cost"], result["monthly_budget"]), (100, 200))
        from_model = self.analyze(lambda p: (p.pop("baseline_monthly_cost"), p.pop("monthly_budget")),
                                  lambda m: m.update(baseline_monthly_cost_usd=50, monthly_budget=160))
        self.assertEqual((from_model["baseline_monthly_cost"], from_model["monthly_budget"]), (50, 160))

    def test_errors_name_the_key_that_was_used(self):
        with self.assertRaisesRegex(ValueError, r"step 1\.monthly_cost_delta must be a finite number$"):
            self.analyze(lambda p: p["steps"][0].update(monthly_cost_delta="37.5"))
        with self.assertRaisesRegex(ValueError, r"step 1\.monthly_cost_delta_usd must be a finite number$"):
            self.analyze(lambda p: (self.to_legacy(p), p["steps"][0].update(monthly_cost_delta_usd="37.5")))
        with self.assertRaisesRegex(ValueError, "monthly_budget_usd must be nonnegative"):
            self.analyze(lambda p: (self.to_legacy(p), p.update(monthly_budget_usd=-1)))
        with self.assertRaisesRegex(ValueError, r"step 1\.monthly_cost_delta must be a finite number, or null"):
            self.analyze(lambda p: p["steps"][0].pop("monthly_cost_delta"))

    def test_bad_currency(self):
        for currency in ("EURO", "E1R", "", "$", 5, None, ["USD"], "\u20ac\u20ac\u20ac"):
            with self.subTest(currency=currency):
                with self.assertRaisesRegex(ValueError, "plan currency must be a 3-letter ISO code"):
                    self.analyze(lambda p: p.update(currency=currency))

    def test_text_output_uses_the_iso_code(self):
        usd = capacity_calc._render_plan(self.analyze(lambda p: p.update(monthly_budget=120)))
        self.assertIn("| 0. Current | USD +0.00 | USD 0.00 | USD 100.00 |", usd)
        self.assertIn("proposed monthly total USD 137.50 exceeds budget USD 120.00.", usd)
        self.assertNotIn("$", usd)
        eur = capacity_calc._render_plan(self.analyze(lambda p: p.update(currency="EUR")))
        self.assertIn("| 1. Raise events table write_capacity to 100 | EUR +37.50 | EUR 37.50 | EUR 137.50 |", eur)
        unknown = capacity_calc._render_plan(self.analyze(
            lambda p: (p.pop("baseline_monthly_cost"), p["steps"][0].update(monthly_cost_delta=None, cost_status="unknown"))))
        self.assertIn("| 1. Raise events table write_capacity to 100 | unknown | unknown | unknown |", unknown)
        saving = capacity_calc._render_plan(self.analyze(
            lambda p: (p.update(baseline_monthly_cost=2000, monthly_budget=3000),
                       p["steps"][0].update(monthly_cost_delta=-1234.5))))
        self.assertIn("| USD -1,234.50 | USD -1,234.50 | USD 765.50 |", saving)


class UsersTests(unittest.TestCase):
    # 21,600 users x 10 requests a day / 86,400 s x 2 = 5 rps, the firebase fixture's own baseline load.
    USERS = {"active_users": 21600, "requests_per_user_per_day": 10, "peak_to_average": 2,
             "status": "measured", "source": "ops/analytics.csv:4"}

    def model(self, keep_load=False, baseline=None, **users):
        model = support.artifact("firebase_functions", "model.json")
        base = model["baseline"]
        base["users"] = {**self.USERS, **users}
        for key in () if keep_load else ("load", "status", "source"):
            del base[key]
        base.update(baseline or {})
        return model

    def test_load_is_derived_from_users(self):
        result = capacity_calc.analyze(self.model())
        base = result["baseline"]
        self.assertAlmostEqual(base["load"], 5)
        self.assertEqual((base["load_unit"], base["source"]), ("rps", "ops/analytics.csv:4"))
        self.assertAlmostEqual(base["users"]["peak_load"], 5)
        plain = capacity_calc.analyze(support.artifact("firebase_functions", "model.json"))
        for derived, fixture in zip(result["scenarios"], plain["scenarios"]):
            for a, b in zip(derived["components"], fixture["components"]):
                self.assertAlmostEqual(a["utilization"], b["utilization"])

    def test_assumed_peak_ratio_makes_the_load_assumed(self):
        result = capacity_calc.analyze(self.model())
        self.assertEqual(result["baseline"]["users"]["peak_to_average_status"], "assumed")
        self.assertEqual(result["baseline"]["status"], "assumed")
        self.assertEqual(result["baseline"]["users"]["load_status"], "assumed")
        self.assertEqual(result["first_failure"]["multiplier_basis"], "assumed baseline")
        self.assertIn("Baseline load is assumed; read absolute break points first.", result["warnings"])
        self.assertFalse(any("baseline.status missing" in w for w in result["warnings"]))

    def test_load_status_is_the_weaker_of_users_and_peak_ratio(self):
        cases = (("measured", "measured", "measured"), ("measured", "documented", "measured"),
                 ("user-provided", "measured", "user-provided"), ("documented", "assumed", "assumed"),
                 ("assumed", "measured", "assumed"), ("unknown", "measured", "unknown"),
                 ("measured", "unknown", "unknown"), ("unknown", "assumed", "unknown"))
        for users_status, peak_status, want in cases:
            with self.subTest(users=users_status, peak=peak_status):
                model = self.model(status=users_status, peak_to_average_status=peak_status)
                self.assertEqual(capacity_calc.analyze(model)["baseline"]["status"], want)
        no_status = self.model()
        del no_status["baseline"]["users"]["status"]
        self.assertEqual(capacity_calc.analyze(no_status)["baseline"]["status"], "unknown")

    def test_explicit_load_must_agree(self):
        for load in (5, 5.04, 4.96):
            with self.subTest(load=load):
                result = capacity_calc.analyze(self.model(keep_load=True, baseline={"load": load}))
                self.assertEqual(result["baseline"]["load"], load)
                self.assertEqual(result["baseline"]["status"], "assumed")  # the explicit baseline keeps its own
        for load in (6, 4.9, 5.06, 0, 50):
            with self.subTest(load=load):
                with self.assertRaisesRegex(ValueError, "conflicts with the 5 rps derived from baseline.users"):
                    capacity_calc.analyze(self.model(keep_load=True, baseline={"load": load}))
        legacy = self.model()
        legacy["baseline"]["rps"] = 7
        with self.assertRaisesRegex(ValueError, "baseline load 7 conflicts with the 5 rps derived"):
            capacity_calc.analyze(legacy)

    def test_explicit_status_must_agree_when_the_load_is_derived(self):
        with self.assertRaisesRegex(ValueError, "baseline.status conflicts with baseline.users, whose derived load is 'assumed'"):
            capacity_calc.analyze(self.model(baseline={"status": "measured", "source": "ops/analytics.csv:4"}))
        self.assertEqual(capacity_calc.analyze(self.model(baseline={"status": "assumed"}))["baseline"]["status"], "assumed")

    def test_break_users_on_every_break_point(self):
        result = capacity_calc.analyze(self.model())
        failure = result["first_failure"]
        self.assertEqual(failure["component"], "sms provider rate limit")
        self.assertAlmostEqual(failure["break_users"], 172_800)  # 21,600 x 8
        for s in result["scenarios"]:
            self.assertAlmostEqual(component(s, "sms provider rate limit")["break_users"], 172_800)
            # 800 instance slots held 2.4 s each: 333 rps, 66.7x the 5 rps baseline.
            self.assertAlmostEqual(component(s, "function concurrent requests")["break_users"], 21600 * 800 / 12)

    def test_break_users_for_storage_cache_and_curve(self):
        model = self.model(baseline={"data_gb": 10})
        model["components"] += [
            {"name": "disk", "type": "storage", "per_gb": 1, "limit": 100, "limit_source": "test"},
            {"name": "origin", "type": "cache", "per_request": 1, "hit_ratio": 1, "limit": 5, "limit_source": "test"},
            {"name": "scan", "type": "throughput", "per_request": 1, "limit": 80, "limit_source": "test",
             "curve": {"by": "data_gb", "exponent": 1}}]
        rows = {c["name"]: c for c in capacity_calc.analyze(model)["scenarios"][0]["components"]}
        self.assertAlmostEqual(rows["disk"]["break_users"], 216_000)  # 10x
        self.assertIsNone(rows["origin"]["break_users"])  # no downstream demand
        self.assertAlmostEqual(rows["scan"]["break_users"], 86_400)  # sqrt(80 / 5) = 4x

    def test_break_users_after_a_plan_step(self):
        result = capacity_calc.analyze(self.model(), support.artifact("firebase_functions", "plan.json"))["plan"]
        self.assertAlmostEqual(result["initial"]["first_failure"]["break_users"], 172_800)
        self.assertAlmostEqual(result["steps"][0]["first_failure"]["break_users"], 864_000)  # 40x

    def test_zero_users_have_no_break_users(self):
        result = capacity_calc.analyze(self.model(active_users=0))
        self.assertEqual(result["baseline"]["load"], 0)
        self.assertIsNone(result["first_failure"]["break_users"])
        self.assertAlmostEqual(result["first_failure"]["break_load"], 40)
        self.assertIsNone(result["scenarios"][0]["components"][1]["break_users"])

    def test_models_without_users_have_no_break_users(self):
        result = capacity_calc.analyze(support.artifact("firebase_functions", "model.json"))
        self.assertNotIn("break_users", result["first_failure"])
        self.assertNotIn("break_users", result["scenarios"][0]["components"][0])
        self.assertNotIn("active users", capacity_calc.scenario_report(support.artifact("firebase_functions", "model.json")))

    def test_report_states_the_failure_in_users(self):
        self.assertIn("First modeled failure at about 172,800 active users (assumed).",
                      capacity_calc.scenario_report(self.model()))
        measured = capacity_calc.scenario_report(self.model(peak_to_average_status="measured"))
        self.assertIn("First modeled failure at about 172,800 active users (measured).", measured)

    def test_input_is_not_mutated(self):
        model = self.model()
        before = copy.deepcopy(model)
        capacity_calc.analyze(model, support.artifact("firebase_functions", "plan.json"))
        self.assertEqual(model, before)

    def test_bad_users(self):
        cases = (({"active_users": -1}, "active_users must be nonnegative"),
                 ({"active_users": "21600"}, "active_users must be a finite number"),
                 ({"requests_per_user_per_day": math.inf}, "requests_per_user_per_day must be a finite number"),
                 ({"peak_to_average": 0.5}, "peak_to_average must be at least 1"),
                 ({"peak_to_average": True}, "peak_to_average must be a finite number"),
                 ({"status": "guessed"}, "status and peak_to_average_status must be one of"),
                 ({"peak_to_average_status": "probably"}, "status and peak_to_average_status must be one of"),
                 ({"status": ["measured"]}, "status and peak_to_average_status must be one of"),
                 ({"source": ""}, "'measured' needs a non-empty baseline.users.source"),
                 ({"source": 4}, "baseline.users.source must be a string"))
        for fields, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    capacity_calc.analyze(self.model(**fields))
        for key in ("active_users", "requests_per_user_per_day", "peak_to_average"):
            with self.subTest(missing=key):
                model = self.model()
                del model["baseline"]["users"][key]
                with self.assertRaisesRegex(ValueError, f"baseline.users needs '{key}'"):
                    capacity_calc.analyze(model)
        model = self.model()
        model["baseline"]["users"] = [21600]
        with self.assertRaisesRegex(ValueError, "baseline.users must be an object"):
            capacity_calc.analyze(model)

    # Average load: 21,600 users x 10 requests a day x 730 / 24 days = 6,570,000 requests a month.
    # The peak-derived 5 rps would give 13,140,000, twice as much.
    def usage_model(self, **users):
        model = self.model(**users)
        model["usage_costs"] = [{"name": "invocations", "price_ref": "call", "per_request": 1,
                                 "free_units_per_month": 2_000_000}]
        return model

    def test_usage_cost_uses_average_load_not_the_peak(self):
        result = capacity_calc.analyze(self.usage_model(), prices=prices(call=0.001))
        one, ten = (scenario(result, name)["usage_costs"][0] for name in ("1x", "10x"))
        self.assertAlmostEqual(one["units_per_month"], 6_570_000)
        self.assertAlmostEqual(one["monthly_cost"], 4570.0)
        self.assertAlmostEqual(ten["units_per_month"], 65_700_000)
        self.assertAlmostEqual(scenario(result, "10x")["monthly_usage_cost"], 63700.0)

    def test_peak_ratio_does_not_change_usage_cost(self):
        flat = capacity_calc.analyze(self.usage_model(peak_to_average=1), prices=prices(call=0.001))
        peaky = capacity_calc.analyze(self.usage_model(peak_to_average=6), prices=prices(call=0.001))
        self.assertAlmostEqual(flat["baseline"]["load"] * 6, peaky["baseline"]["load"])
        for name in ("1x", "10x"):
            self.assertAlmostEqual(scenario(flat, name)["monthly_usage_cost"],
                                   scenario(peaky, name)["monthly_usage_cost"])

    def test_explicit_load_with_users_still_uses_the_average(self):
        model = self.model(keep_load=True)
        model["usage_costs"] = [{"name": "invocations", "price_ref": "call", "per_request": 1}]
        result = capacity_calc.analyze(model, prices=prices(call=0.001))
        self.assertAlmostEqual(scenario(result, "1x")["usage_costs"][0]["units_per_month"], 6_570_000)

    def test_usage_cost_after_a_plan_step_uses_the_average(self):
        plan = support.artifact("firebase_functions", "plan.json")
        result = capacity_calc.analyze(self.usage_model(), plan, prices(call=0.001))["plan"]
        self.assertAlmostEqual(result["steps"][0]["scenarios"][0]["monthly_usage_cost"], 4570.0)

    def test_usage_warning_names_the_load_it_used(self):
        with_users = capacity_calc.analyze(self.usage_model(), prices=prices(call=0.001))["warnings"]
        self.assertIn("Usage cost uses 730 hours per month and the average load from baseline.users "
                      "(active_users x requests_per_user_per_day), not the peak load.", with_users)
        self.assertFalse(any("a peak baseline overstates it" in w for w in with_users))
        model = support.artifact("firebase_functions", "model.json")
        model["usage_costs"] = [{"name": "invocations", "price_ref": "call", "per_request": 1}]
        without = capacity_calc.analyze(model, prices=prices(call=0.001))
        self.assertIn("Usage cost uses 730 hours per month and treats baseline.load as the month's average; "
                      "a peak baseline overstates it.", without["warnings"])
        self.assertAlmostEqual(scenario(without, "1x")["usage_costs"][0]["units_per_month"], 13_140_000)

    def test_unknown_users_keep_usage_cost_unknown(self):
        result = capacity_calc.analyze(self.usage_model(status="unknown"), prices=prices(call=0.001))
        row = scenario(result, "1x")["usage_costs"][0]
        self.assertEqual((row["status"], row["monthly_cost"]), ("unknown baseline", None))

    def test_users_need_a_per_second_model(self):
        for baseline in ({"rate_basis": "minute", "load_unit": "requests/minute"}, {"load_unit": "orders"},
                         {"load_kind": "batch", "load_unit": "records/run"}):
            with self.subTest(baseline=baseline):
                with self.assertRaisesRegex(ValueError, "baseline.users derives a per-second load"):
                    capacity_calc.analyze(self.model(baseline=baseline))


class EvidenceFormTests(unittest.TestCase):
    def analyze(self, evidence):
        model = support.artifact("firebase_functions", "model.json")
        model["components"][0]["evidence"] = evidence
        return capacity_calc.analyze(model)["scenarios"][0]["components"][0]["evidence"]

    def test_quoted_entries_pass_through(self):
        entries = [{"cite": "functions/index.js:10", "quote": "maxInstances: 10"}]
        self.assertEqual(self.analyze(entries), entries)
        self.assertEqual(self.analyze([]), [])

    def test_legacy_strings_are_still_accepted_by_the_calculator(self):
        self.assertEqual(self.analyze(["functions/index.js:10"]), ["functions/index.js:10"])
        mixed = ["functions/index.js:10", {"cite": "functions/index.js:7"}]
        self.assertEqual(self.analyze(mixed), mixed)

    def test_malformed_entries_are_rejected(self):
        for evidence in ([{"quote": "maxInstances: 10"}], [{"cite": ""}], [{"cite": 10}],
                         [{"cite": "functions/index.js:10", "quote": 5}], [["functions/index.js:10"]], [None], [""]):
            with self.subTest(evidence=evidence):
                with self.assertRaisesRegex(ValueError, "evidence must be a list"):
                    self.analyze(evidence)


POOL, POSTGRES = "app DB connection pool", "Postgres max_connections"


def ranged(component=0, **ranges):
    """The docker fixture (pool breaks at 1000 rps, Postgres at 1250) with ranges on one component."""
    model = support.artifact("docker_postgres", "model.json")
    model["components"][component]["ranges"] = {k: {"low": low, "high": high} for k, (low, high) in ranges.items()}
    return model


class RangeTests(unittest.TestCase):
    """An assumed input with a low and high gives a break point range, not one number."""

    def test_break_point_is_low_expected_high(self):
        result = capacity_calc.analyze(ranged(hold_ms=(20, 80)))  # 40 connections / 0.08 s, 0.04 s, 0.02 s
        failure = result["first_failure"]
        self.assertEqual((failure["component"], failure["break_load"], failure["multiplier"]), (POOL, 1000, 50))
        self.assertEqual(failure["break_load_range"], {"low": 500, "value": 1000, "high": 2000})
        self.assertEqual(failure["assumed_inputs"], ["hold_ms"])
        row = component(scenario(result, "1x"), POOL)
        self.assertEqual(row["break_range"], {"low": 500, "value": 1000, "high": 2000})
        self.assertEqual(row["break_arrival_rate"], 1000)
        self.assertNotIn("break_range", component(scenario(result, "1x"), POSTGRES))

    def test_overlapping_component_is_a_possible_first_failure(self):
        possible = capacity_calc.analyze(ranged(hold_ms=(20, 80)))["first_failure"]["possible_first_failures"]
        self.assertEqual(possible, [{"component": POOL, "break_load": {"low": 500, "value": 1000, "high": 2000}},
                                    {"component": POSTGRES, "break_load": {"low": 1250, "value": 1250, "high": 1250}}])
        narrow = capacity_calc.analyze(ranged(hold_ms=(36, 44)))["first_failure"]  # high end 1111 rps, below 1250
        self.assertEqual([p["component"] for p in narrow["possible_first_failures"]], [POOL])

    def test_range_on_a_later_component_can_reach_the_first(self):
        failure = capacity_calc.analyze(ranged(1, hold_ms=(20, 100)))["first_failure"]  # Postgres: 500 to 2500 rps
        self.assertEqual((failure["component"], failure["assumed_inputs"]), (POOL, []))
        self.assertEqual(failure["break_load_range"], {"low": 1000, "value": 1000, "high": 1000})
        self.assertEqual([p["component"] for p in failure["possible_first_failures"]], [POOL, POSTGRES])

    def test_break_users_range(self):
        model = ranged(hold_ms=(20, 80))
        model["baseline"] = {"load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                             "users": {"active_users": 21600, "requests_per_user_per_day": 10, "peak_to_average": 2,
                                       "status": "user-provided", "source": "user: 21,600 people a day"}}
        result = capacity_calc.analyze(model)  # peak 5 rps, so 1000 rps is 200x
        want = {"low": 2_160_000, "value": 4_320_000, "high": 8_640_000}
        for got in (result["first_failure"]["break_users_range"],
                    component(scenario(result, "10x"), POOL)["break_users_range"]):
            self.assertEqual({k: round(v) for k, v in got.items()}, want)
        self.assertIn("Range: about 2,160,000 to 8,640,000 active users.", capacity_calc._render_scenarios(result))

    def test_hit_ratio_high_of_1_never_breaks(self):
        model = {"baseline": {"load": 10, "status": "assumed"},
                 "components": [{"name": "api behind cache", "type": "cache", "per_request": 1, "limit": 100,
                                 "hit_ratio": 0.5, "basis": "assumed", "ranges": {"hit_ratio": {"low": 0, "high": 1}}}]}
        result = capacity_calc.analyze(model)
        self.assertEqual(result["first_failure"]["break_load_range"], {"low": 100, "value": 200, "high": None})
        self.assertIn("Range: 100 rps to no modeled limit (assumed inputs: hit_ratio).",
                      capacity_calc._render_scenarios(result))

    def test_markdown_states_the_range_and_possible_first_failures(self):
        text = capacity_calc._render_scenarios(capacity_calc.analyze(ranged(hold_ms=(20, 80))))
        self.assertIn(f"First to fail: **{POOL}** at 50.00x (1000 rps).", text)
        self.assertIn("Range: 500 rps to 2000 rps (assumed inputs: hold_ms).", text)
        self.assertIn(f"Possible first failure: {POOL} (500 rps to 2000 rps); {POSTGRES} (1250 rps).", text)
        self.assertIn("| 500 arrivals/s to 2000 arrivals/s / 50.00x |", text)

    def test_model_without_ranges_is_unchanged(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                model = support.artifact(name, "model.json")
                for c in model["components"]:  # the property under test: a model without ranges
                    c.pop("ranges", None)
                result = capacity_calc.analyze(model, support.artifact(name, "plan.json"))
                text = json.dumps(result)
                for key in ("break_load_range", "break_range", "possible_first_failures", "assumed_inputs", "sensitivity"):
                    self.assertNotIn(key, text)
                self.assertNotIn("Range:", capacity_calc._render_scenarios(result))
                for c in model["components"]:  # an empty ranges object is the same as none
                    c["ranges"] = {}
                self.assertEqual(capacity_calc.analyze(model, support.artifact(name, "plan.json")), result)

    def test_plan_steps_carry_the_range(self):
        plan = {"steps": [{"title": "double the pool", "changes": {POOL: {"limit": 80}}, "monthly_cost_delta": 0}]}
        after = capacity_calc.analyze(ranged(hold_ms=(20, 80)), plan)["plan"]["steps"][0]["first_failure"]
        self.assertEqual((after["component"], after["break_load_range"]["value"]), (POSTGRES, 1250))
        self.assertEqual([p["component"] for p in after["possible_first_failures"]], [POSTGRES, POOL])  # pool: from 1000
        plan["steps"][0]["changes"][POOL] = {"hold_ms": 10}
        with self.assertRaisesRegex(ValueError, "a step that changes hold_ms must change its range too"):
            capacity_calc.analyze(ranged(hold_ms=(20, 80)), plan)

    def test_bad_ranges(self):
        cases = ((lambda c: c.update(basis="measured"), "ranges needs basis"),
                 (lambda c: c.pop("basis"), "ranges needs basis"),
                 (lambda c: c.update(ranges=[20, 80]), "ranges must be an object"),
                 (lambda c: c.update(ranges={"limit": {"low": 1, "high": 99}}), "not an input of this component"),
                 (lambda c: c.update(ranges={"hit_ratio": {"low": 0, "high": 1}}), "not an input of this component"),
                 (lambda c: c.update(ranges={"hold_ms": {"low": 20}}), "must be {'low': number, 'high': number}"),
                 (lambda c: c.update(ranges={"hold_ms": {"low": 50, "high": 80}}), "needs low <= hold_ms <= high"),
                 (lambda c: c.update(ranges={"hold_ms": {"low": 20, "high": 30}}), "needs low <= hold_ms <= high"),
                 (lambda c: c.update(ranges={"hold_ms": {"low": -1, "high": 80}}), "low must be nonnegative"),
                 (lambda c: c.update(ranges={"hold_ms": {"low": "20", "high": 80}}), "low must be a finite number"))
        for change, error in cases:
            with self.subTest(error=error):
                model = ranged(hold_ms=(20, 80))
                change(model["components"][0])
                with self.assertRaisesRegex(ValueError, re.escape(error)):
                    capacity_calc.analyze(model)


class TierTests(unittest.TestCase):
    """A price entry with tiers is billed across them."""
    # terraform fixture: 2 rps is 5,256,000 requests per month at 1x.
    TIERS = [{"up_to": 1_000_000, "unit_price": 0.001}, {"up_to": 5_000_000, "unit_price": 0.0005},
             {"up_to": None, "unit_price": 0.0001}]

    def usage(self, tiers, scenario_name="1x", **entry):
        model = support.artifact("terraform_lambda", "model.json")
        model["usage_costs"] = [{"name": "table writes", "price_ref": "write", "per_request": 1, **entry}]
        prices = {"entries": [{"id": "write", "currency": "USD", "unit_price": 9, "tiers": tiers}]}
        result = scenario(capacity_calc.analyze(model, prices=prices), scenario_name)
        return result["usage_costs"][0], result["monthly_usage_cost"]

    def test_units_fill_each_tier_in_order(self):
        row, total = self.usage(self.TIERS)
        self.assertEqual([t["units"] for t in row["tiers"]], [1_000_000, 4_000_000, 256_000])
        self.assertEqual([round(t["cost"], 6) for t in row["tiers"]], [1000, 2000, 25.6])
        self.assertAlmostEqual(row["monthly_cost"], 3025.6)
        self.assertAlmostEqual(total, 3025.6)
        self.assertEqual((row["status"], row["unit_price"], row["billable_units"]), ("priced", None, 5_256_000))

    def test_free_units_come_off_before_the_tiers(self):
        row, _ = self.usage(self.TIERS, free_units_per_month=4_756_000)  # 500,000 billable, all in the first tier
        self.assertEqual([t["units"] for t in row["tiers"]], [500_000, 0, 0])
        self.assertAlmostEqual(row["monthly_cost"], 500)

    def test_tiers_apply_at_every_scenario(self):
        row, _ = self.usage(self.TIERS, "10x")  # 52,560,000 units
        self.assertAlmostEqual(row["monthly_cost"], 1000 + 2000 + 47_560_000 * 0.0001)

    def test_single_open_tier_is_a_flat_rate(self):
        row, _ = self.usage([{"up_to": None, "unit_price": 0.001}])
        self.assertAlmostEqual(row["monthly_cost"], 5256)

    def test_units_past_a_bounded_last_tier_have_no_price(self):
        row, total = self.usage(self.TIERS[:2])
        self.assertEqual((row["status"], row["monthly_cost"], total), ("unknown price", None, None))
        self.assertEqual([t["units"] for t in row["tiers"]], [1_000_000, 4_000_000])
        row, _ = self.usage(self.TIERS[:2], free_units_per_month=1_000_000)  # 4,256,000 billable fits
        self.assertAlmostEqual(row["monthly_cost"], 1000 + 3_256_000 * 0.0005)

    def test_malformed_tiers_are_an_unknown_price_never_the_unit_price(self):
        bad = ([], "0.001", [{"up_to": None, "unit_price": None}], [{"up_to": None, "unit_price": -1}],
               [{"up_to": None, "unit_price": 1}, {"up_to": 10, "unit_price": 1}],
               [{"up_to": 10, "unit_price": 1}, {"up_to": 10, "unit_price": 1}], [{"up_to": 0, "unit_price": 1}],
               [{"up_to": "10", "unit_price": 1}, {"up_to": None, "unit_price": 1}])
        for tiers in bad:
            with self.subTest(tiers=tiers):
                row, total = self.usage(tiers)
                self.assertEqual((row["status"], row["monthly_cost"], total), ("unknown price", None, None))
                self.assertNotIn("tiers", row)


class SensitivityTests(unittest.TestCase):
    def rows(self, sensitivity=True, **ranges):
        model = ranged(**ranges)
        model["sensitivity"] = sensitivity
        return capacity_calc.analyze(model)["sensitivity"]

    def row(self, rows, name, key, case):
        return next(r for r in rows if (r["component"], r["input"], r["case"]) == (name, key, case))

    def test_one_input_changes_at_a_time(self):
        rows = self.rows()
        self.assertEqual(len(rows), 12)  # 2 components x (limit, per_request, hold_ms) x (x0.5, x2)
        half = self.row(rows, POOL, "limit", "x0.5")
        self.assertEqual((half["value"], half["break_load"], half["break_multiplier"], half["first_failure"]),
                         (20, 500, 25, POOL))
        double = self.row(rows, POOL, "limit", "x2")  # the pool moves to 2000 rps, so Postgres (1250) is first
        self.assertEqual((double["break_load"], double["first_failure"]), (2000, POSTGRES))
        slow = self.row(rows, POSTGRES, "hold_ms", "x2")  # Postgres at 625 rps overtakes the pool
        self.assertEqual((slow["value"], slow["break_load"], slow["first_failure"]), (80, 625, POSTGRES))
        self.assertNotIn("break_users", half)

    def test_ranged_input_uses_its_low_and_high(self):
        rows = self.rows(hold_ms=(20, 100))
        cases = {r["case"]: r for r in rows if (r["component"], r["input"]) == (POOL, "hold_ms")}
        self.assertEqual(sorted(cases), ["high", "low"])
        self.assertEqual((cases["high"]["value"], cases["high"]["break_load"]), (100, 400))
        self.assertEqual((cases["low"]["break_load"], cases["low"]["first_failure"]), (2000, POSTGRES))

    def test_factors_can_be_listed(self):
        rows = self.rows([3])
        self.assertEqual({r["case"] for r in rows}, {"x3"})
        self.assertEqual(self.row(rows, POOL, "limit", "x3")["break_load"], 3000)

    def test_block_is_optional(self):
        for value in (None, False):
            model = ranged()
            model["sensitivity"] = value
            self.assertNotIn("sensitivity", capacity_calc.analyze(model))

    def test_markdown_table(self):
        model = ranged()
        model["sensitivity"] = True
        text = capacity_calc._render_scenarios(capacity_calc.analyze(model))
        self.assertIn(f"| {POOL} | limit | x2 | 80 | 2000 rps | {POSTGRES} |", text)

    def test_bad_sensitivity(self):
        for value in ([0], [-1], [2, 0]):
            with self.subTest(value=value):
                model = ranged()
                model["sensitivity"] = value
                with self.assertRaisesRegex(ValueError, "must be positive|must be nonnegative"):
                    capacity_calc.analyze(model)

    def test_any_other_value_is_the_authors_notes_and_adds_no_block(self):
        notes = [{"parameter": "baseline.load", "values": [0.5, 2], "outcomes": ["Pool breaks at 100x"]}]
        for value in (notes, "see REPORT.md", [], {"load": 2}):
            with self.subTest(value=value):
                model = ranged()
                model["sensitivity"] = value
                self.assertNotIn("sensitivity", capacity_calc.analyze(model))


if __name__ == "__main__":
    unittest.main()


def shop(**extra):
    """100 rps of three endpoints sharing a 40-connection pool and a 3000 rps rate limit."""
    model = {
        "name": "shop", "target": "10x",
        "baseline": {"load": 100, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                     "status": "assumed", "source": "scenario"},
        "components": [
            {"name": "db pool", "type": "concurrency", "limit": 40, "limit_source": "test", "verify_with": "test"},
            {"name": "api rate limit", "type": "throughput", "limit": 3000, "limit_source": "test"},
        ],
        "endpoints": [
            {"name": "GET /items", "share": 0.8, "components": {"db pool": {"per_request": 1, "hold_ms": 10},
                                                                 "api rate limit": {}}},
            {"name": "POST /checkout", "share": 0.1, "components": {"db pool": {"per_request": 2, "hold_ms": 120}}},
            {"name": "GET /health", "share": 0.1, "components": {"api rate limit": {"per_request": 0.5}}},
        ]}
    model.update(extra)
    return model


class EndpointTests(unittest.TestCase):
    def test_endpoints_compile_to_per_request_and_weighted_hold(self):
        model = shop()
        capacity_calc.validate_model(model)
        pool, limit = model["components"]
        # per_request: 0.8 x 1 + 0.1 x 2 = 1.0; hold: (0.8 x 10 + 0.2 x 120) / 1.0 = 32 ms
        self.assertAlmostEqual(pool["per_request"], 1.0)
        self.assertAlmostEqual(pool["hold_ms"], 32.0)
        self.assertAlmostEqual(limit["per_request"], 0.85)  # 0.8 x 1 (default) + 0.1 x 0.5
        self.assertNotIn("hold_ms", limit)

    def test_compiled_model_gives_the_same_numbers_as_the_flat_one(self):
        flat = shop()
        flat.pop("endpoints")
        flat["components"][0].update(per_request=1.0, hold_ms=32.0)
        flat["components"][1].update(per_request=0.85)
        compiled, plain = capacity_calc.analyze(shop()), capacity_calc.analyze(flat)
        self.assertEqual(compiled["first_failure"]["component"], plain["first_failure"]["component"])
        self.assertAlmostEqual(compiled["first_failure"]["break_load"], plain["first_failure"]["break_load"])
        for name in ("db pool", "api rate limit"):
            self.assertAlmostEqual(row(compiled, "10x", name)["utilization"], row(plain, "10x", name)["utilization"])
        self.assertNotIn("top_driver", row(plain, "1x", "db pool"))

    def test_top_driver_is_the_endpoint_with_the_largest_share_of_demand(self):
        result = capacity_calc.analyze(shop())
        pool = row(result, "1x", "db pool")
        # demand per baseline request: GET 0.8 x 1 x 10 = 8, checkout 0.1 x 2 x 120 = 24 (75%)
        self.assertEqual(pool["top_driver"]["endpoint"], "POST /checkout")
        self.assertAlmostEqual(pool["top_driver"]["share_of_demand"], 0.75)
        self.assertEqual([d["endpoint"] for d in pool["drivers"]], ["POST /checkout", "GET /items"])
        self.assertEqual(row(result, "1x", "api rate limit")["top_driver"]["endpoint"], "GET /items")
        first = result["first_failure"]
        self.assertEqual((first["component"], first["top_driver"]["endpoint"]), ("db pool", "POST /checkout"))
        self.assertAlmostEqual(first["break_load"], 1250)  # 40 / (1.0 x 0.032)
        self.assertIn("Largest share of its demand: POST /checkout (75%).", capacity_calc.scenario_report(shop()))

    def test_compiling_twice_is_the_same_and_input_is_not_mutated(self):
        model = shop()
        before = copy.deepcopy(model)
        capacity_calc.analyze(model)
        self.assertEqual(model, before)
        once = copy.deepcopy(model)
        capacity_calc.validate_model(once)
        twice = copy.deepcopy(once)
        capacity_calc.validate_model(twice)
        self.assertEqual(once, twice)

    def test_bad_endpoints_are_rejected(self):
        def broken(change):
            model = shop()
            change(model)
            return model
        cases = {
            "no component of that name": lambda m: m["endpoints"][0]["components"].update({"cache": {}}),
            "shares add up to 1.1": lambda m: m["endpoints"][2].update(share=0.2),
            "needs hold_ms": lambda m: m["endpoints"][1]["components"]["db pool"].pop("hold_ms"),
            "hold_ms applies only to concurrency and memory": lambda m: m["endpoints"][2]["components"][
                "api rate limit"].update(hold_ms=5),
            "but its endpoints give 32": lambda m: m["components"][0].update(hold_ms=50),
            "duplicate endpoint name": lambda m: m["endpoints"][1].update(name="GET /items"),
            "share must be at most 1": lambda m: m["endpoints"][0].update(share=1.5),
            "endpoints must be a non-empty list": lambda m: m.update(endpoints=[]),
        }
        for fragment, change in cases.items():
            with self.subTest(fragment=fragment), self.assertRaisesRegex(ValueError, re.escape(fragment)):
                capacity_calc.analyze(broken(change))

    def test_storage_is_not_driven_per_request(self):
        model = shop()
        model["baseline"]["data_gb"] = 10
        model["components"].append({"name": "disk", "type": "storage", "limit": 100, "per_gb": 1, "limit_source": "t"})
        model["endpoints"][0]["components"]["disk"] = {"per_request": 1}
        with self.assertRaisesRegex(ValueError, "a storage component is not driven per request"):
            capacity_calc.analyze(model)


class QueueingTests(unittest.TestCase):
    def test_erlang_c_known_values(self):
        self.assertAlmostEqual(capacity_calc._erlang_c(1, 0.5), 0.5)  # M/M/1: Pw = rho
        self.assertAlmostEqual(capacity_calc._erlang_c(2, 1), 1 / 3)
        self.assertEqual(capacity_calc._erlang_c(4, 0), 0.0)
        self.assertEqual(capacity_calc._erlang_c(4, 4), 1.0)

    def test_mm1_p95_is_the_textbook_one_over_one_minus_rho(self):
        # M/M/1 response time is exponential with rate mu (1 - rho): its p95 is ln 20 / (mu (1 - rho)).
        for rho in (0.3, 0.5, 0.9):
            self.assertAlmostEqual(capacity_calc._p95_multiplier(1, rho), 1 / (1 - rho), places=6)

    def test_latency_rises_before_the_pool_is_exhausted(self):
        model = shop()
        model["components"][0]["queueing"] = "mmc"
        result = capacity_calc.analyze(model)
        curve = result["latency_by_utilization"]["db pool"]
        self.assertEqual(list(curve), ["70%", "80%", "90%", "95%"])
        values = list(curve.values())
        self.assertEqual(values, sorted(values))
        self.assertLess(values[0], 1.2)  # 40 servers at 70%: hardly any wait
        self.assertGreater(values[-1], values[0])
        # 10x is 1000 rps: 1000 x 1.0 x 0.032 = 32 of 40 busy, 80%
        target = result["p95_latency_multiplier_at_target"]["db pool"]
        self.assertAlmostEqual(target, curve["80%"])
        latency = row(result, "10x", "db pool")["latency"]
        self.assertEqual((latency["model"], latency["servers"]), ("mmc", 40))
        self.assertGreater(latency["mean_latency_multiplier"], 1)
        self.assertIn("Queueing (M/M/c) on db pool: p95 latency x", capacity_calc.scenario_report(model))

    def test_full_pool_is_unbounded(self):
        model = shop(target="100x")
        model["components"][0]["queueing"] = "mmc"
        result = capacity_calc.analyze(model)
        self.assertIsNone(result["p95_latency_multiplier_at_target"]["db pool"])
        self.assertIsNone(row(result, "100x", "db pool")["latency"]["mean_latency_multiplier"])
        self.assertIn("unbounded (the pool is full) at the target", capacity_calc.scenario_report(model))

    def test_queueing_only_on_concurrency_and_only_mmc(self):
        for change, fragment in (({"queueing": "mm1"}, "queueing must be one of"),):
            model = shop()
            model["components"][0].update(change)
            with self.assertRaisesRegex(ValueError, fragment):
                capacity_calc.analyze(model)
        model = shop()
        model["components"][1]["queueing"] = "mmc"
        with self.assertRaisesRegex(ValueError, "applies only to concurrency"):
            capacity_calc.analyze(model)

    def test_models_without_endpoints_or_queueing_are_unchanged(self):
        for fixture in ("docker_postgres", "rails_sidekiq", "firebase_functions", "terraform_lambda"):
            with self.subTest(fixture=fixture):
                model = support.artifact(fixture, "model.json")
                result = capacity_calc.analyze(model)
                saved = support.artifact(fixture, "capacity.json")
                self.assertEqual(json.loads(json.dumps(result)), saved)
                for key in ("latency_by_utilization", "p95_latency_multiplier_at_target"):
                    self.assertNotIn(key, result)


def cpu_model(pool_hold=5, cpu_ms=2, vcpu=1, **cpu):
    """100 rps; a 40-connection pool held pool_hold ms; one instance with `vcpu` vCPUs costing cpu_ms each."""
    return {"name": "cpu", "target": "10x",
            "baseline": {"load": 100, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                         "status": "assumed", "source": "scenario"},
            "components": [
                {"name": "db pool", "type": "concurrency", "per_request": 1, "hold_ms": pool_hold, "limit": 40,
                 "limit_source": "t", "verify_with": "pool wait"},
                {"name": "app cpu", "label": "app server CPU", "type": "cpu", "limit": vcpu, "cpu_ms": cpu_ms,
                 "limit_source": "t", "basis": "assumed", "verify_with": "container CPU seconds per request",
                 "ranges": {"cpu_ms": {"low": cpu_ms / 2, "high": cpu_ms * 2}}, **cpu}]}


class CpuTests(unittest.TestCase):
    def test_cpu_breaks_first_when_cpu_time_runs_out_before_the_pool(self):
        result = capacity_calc.analyze(cpu_model())
        # cpu: 1 vCPU / 2 ms = 500 rps; pool: 40 / 5 ms = 8000 rps
        self.assertEqual(result["first_failure"]["component"], "app cpu")
        self.assertAlmostEqual(result["first_failure"]["break_load"], 500)
        cpu = row(result, "1x", "app cpu")
        self.assertAlmostEqual(cpu["demand"], 0.2)  # 100 rps x 2 ms = 0.2 vCPU
        self.assertAlmostEqual(cpu["utilization"], 0.2)
        self.assertEqual(row(result, "10x", "app cpu")["status"], "fail")
        self.assertIn("| app cpu | cpu | 1 |", capacity_calc.scenario_report(cpu_model()))

    def test_pool_breaks_first_when_requests_wait_more_than_they_compute(self):
        result = capacity_calc.analyze(cpu_model(pool_hold=40, cpu_ms=1, vcpu=2))
        # pool: 40 / 40 ms = 1000 rps; cpu: 2 vCPU / 1 ms = 2000 rps
        self.assertEqual(result["first_failure"]["component"], "db pool")
        self.assertAlmostEqual(row(result, "1x", "app cpu")["break_arrival_rate"], 2000)

    def test_shared_quota_with_background_work(self):
        alone = capacity_calc.analyze(cpu_model(instances=2))
        shared = capacity_calc.analyze(cpu_model(instances=2, background_cpu_ms=1, background_vcpu=0.2))
        self.assertAlmostEqual(row(alone, "1x", "app cpu")["break_arrival_rate"], 1000)  # 1 x 2 / 2 ms
        # (1 - 0.2) vCPU free per instance x 2 instances / (2 + 1) ms = 533.3 rps
        self.assertAlmostEqual(row(shared, "1x", "app cpu")["break_arrival_rate"], 533.333, places=2)
        # demand per instance at 100 rps: 100 x 3 ms / 2 + 0.2 = 0.35 vCPU
        self.assertAlmostEqual(row(shared, "1x", "app cpu")["demand"], 0.35)
        self.assertAlmostEqual(row(shared, "1x", "app cpu")["break_multiplier"], 5.3333, places=3)
        saturated = capacity_calc.analyze(cpu_model(background_vcpu=1.2))
        self.assertEqual(row(saturated, "1x", "app cpu")["break_arrival_rate"], 0)
        self.assertEqual(saturated["first_failure"]["component"], "app cpu")
        idle = capacity_calc.analyze(cpu_model(background_vcpu=0.7))
        self.assertEqual(idle["first_failure"]["safe_multiplier"], 0)
        self.assertAlmostEqual(idle["first_failure"]["break_load"], 150)

    def test_wall_time_is_never_cpu_time(self):
        for where, change in (("component", lambda m: m["components"][1].update(hold_ms=5)),
                              ("endpoint", lambda m: m.update(endpoints=[{"name": "GET /", "share": 1, "components": {
                                  "app cpu": {"hold_ms": 2}}}]))):
            with self.subTest(where=where):
                model = cpu_model()
                change(model)
                with self.assertRaisesRegex(ValueError, "takes cpu_ms .*not hold_ms"):
                    capacity_calc.analyze(model)

    def test_endpoints_compile_cpu_time(self):
        model = cpu_model()
        del model["components"][1]["cpu_ms"], model["components"][1]["ranges"]
        model["endpoints"] = [
            {"name": "GET /items", "share": 0.8, "components": {"app cpu": {"cpu_ms": 1}}},
            {"name": "POST /render", "share": 0.2, "components": {"app cpu": {"cpu_ms": 9}}}]
        result = capacity_calc.analyze(model)
        cpu = row(result, "1x", "app cpu")
        self.assertAlmostEqual(cpu["cpu_ms"], 2.6)  # 0.8 x 1 + 0.2 x 9
        self.assertEqual(cpu["top_driver"]["endpoint"], "POST /render")  # 1.8 of 2.6
        self.assertAlmostEqual(cpu["break_arrival_rate"], 1000 / 2.6)

        # Shared CPU costs 3.6 ms per request plus 0.2 vCPU per replica.
        model["components"][0]["hold_ms"] = 40
        app = model["components"][1]
        app.update(instances=3, background_cpu_ms=1, background_vcpu=0.2)
        result = capacity_calc.analyze(model)
        cpu = row(result, "10x", "app cpu")
        self.assertAlmostEqual(cpu["demand"], 1.4)
        self.assertAlmostEqual(cpu["break_arrival_rate"], 2400 / 3.6)
        self.assertEqual(result["first_failure"]["component"], "app cpu")
        # Only 0.5 vCPU per replica remains for request work at 70% utilization.
        self.assertAlmostEqual(cpu["safe_multiplier"] * 100, 1500 / 3.6)
        self.assertAlmostEqual(result["first_failure"]["safe_multiplier"], cpu["safe_multiplier"])
        app["instances"] = 5
        mixed = capacity_calc.analyze(model)["first_failure"]
        self.assertEqual(mixed["component"], "db pool")
        self.assertAlmostEqual(mixed["safe_multiplier"] * 100, 2500 / 3.6)  # CPU warns before the pool
        app["instances"] = 6
        scaled = capacity_calc.analyze(model)
        self.assertAlmostEqual(row(scaled, "10x", "app cpu")["demand"], 0.8)
        self.assertEqual(scaled["first_failure"]["component"], "db pool")
        self.assertEqual(scaled["first_failure"]["break_load"], 1000)

    def test_ranges_and_sensitivity_cover_cpu_time(self):
        model = cpu_model()
        model["sensitivity"] = True
        result = capacity_calc.analyze(model)
        self.assertEqual(row(result, "1x", "app cpu")["break_range"], {"low": 250.0, "value": 500.0, "high": 1000.0})
        cases = {(r["input"], r["case"]): r["break_load"] for r in result["sensitivity"] if r["component"] == "app cpu"}
        self.assertEqual(cases[("cpu_ms", "low")], 1000.0)  # the input at its low end: less CPU, later break
        self.assertEqual(cases[("cpu_ms", "high")], 250.0)
        self.assertIn(("limit", "x2"), cases)

    def test_provenance_is_carried_and_missing_telemetry_is_reported(self):
        result = capacity_calc.analyze(cpu_model())
        cpu = row(result, "1x", "app cpu")
        self.assertEqual((cpu["cpu_basis"], cpu["quota_status"], cpu["cpu_source"]), ("assumed", "configured", None))
        self.assertTrue(any("no CPU telemetry" in w and "'app cpu'" in w for w in result["warnings"]))
        self.assertTrue(any("CPU quota not verified live for 'app cpu' (configured)" in w for w in result["warnings"]))
        measured = capacity_calc.analyze(cpu_model(basis="measured", cpu_source="ops/cpu.csv:2", quota_status="verified",
                                                   ranges={}))
        self.assertFalse(any("CPU" in w for w in measured["warnings"]))

    def test_bad_cpu_components_are_rejected(self):
        for change, fragment in ((dict(basis="measured"), "basis measured needs cpu_source"),
                                 (dict(quota_status="live"), "quota_status must be one of"),
                                 (dict(curve={"by": "load", "exponent": 1}), "curve is not supported on cpu"),
                                 (dict(background_vcpu=-1), "background_vcpu must be nonnegative"),
                                 (dict(instances=0), "instances must be positive")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, fragment):
                capacity_calc.analyze(cpu_model(**change))
        model = cpu_model()
        del model["components"][1]["cpu_ms"], model["components"][1]["ranges"]
        with self.assertRaisesRegex(ValueError, "needs 'cpu_ms'"):
            capacity_calc.analyze(model)
