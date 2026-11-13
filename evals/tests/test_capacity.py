"""Regression tests for capacity arithmetic, dimensional validity, and plan stops."""
import copy
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "system-design-from-code/scripts/capacity_calc.py"
SPEC = importlib.util.spec_from_file_location("capacity_calc", SCRIPT)
capacity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capacity)


def model():
    return {"baseline": {"rps": 1}, "components": [
        {"name": "api", "type": "throughput", "per_request": 1, "limit": 10,
         "limit_source": "synthetic test ceiling"}]}


def step(limit=1000, delta=10, **extra):
    return {"title": "Increase API ceiling", "changes": {"api": {"limit": limit}},
            "monthly_cost_delta_usd": delta, "price_refs": ["synthetic-test-rate"], **extra}


class CapacityTests(unittest.TestCase):
    def test_exact_capacity_boundary_fails_in_scenarios_and_plan(self):
        m = model()
        result = capacity.analyze(m, {"steps": [step(limit=10, delta=0)]})
        ten = result["scenarios"][1]
        self.assertEqual(ten["components"][0]["demand"], 10)
        self.assertEqual(ten["components"][0]["utilization"], 1)
        self.assertEqual(ten["failed_components"], ["api"])
        self.assertFalse(ten["covered"])
        self.assertNotIn("10x", result["plan"]["covered_scenarios"])
        self.assertIn("100% FAIL", capacity.scenario_report(m))

    def test_unknown_step_cost_is_never_zero(self):
        m = model()
        m["baseline_monthly_cost_usd"] = 100
        plan = {"steps": [
            {"title": "quote pending", "changes": {m["components"][0]["name"]: {"limit": 1000}},
             "monthly_cost_delta_usd": None, "cost_status": "unknown"},
            {"title": "priced", "changes": {}, "monthly_cost_delta_usd": 5, "price_refs": ["p"]}]}
        result = capacity.analyze(m, plan)["plan"]
        self.assertEqual(len(result["steps"]), 2)
        self.assertIsNone(result["steps"][0]["cumulative_delta_usd"])
        self.assertIsNone(result["total_monthly_cost_usd"])
        self.assertIn("unknown", capacity.plan_report(m, plan))
        plan["steps"][0].pop("cost_status")
        with self.assertRaises(ValueError):
            capacity.analyze(m, plan)

    def test_exact_headroom_boundary_is_not_ready(self):
        m = model()
        m["baseline"]["rps"] = 7
        m["target"] = 1
        result = capacity.analyze(m)
        self.assertTrue(result["target"]["covered"])
        self.assertFalse(result["target_ready"])
        self.assertEqual(result["target"]["components"][0]["status"], "warn")
        m["components"][0]["limit"] = 10.0001
        self.assertTrue(capacity.analyze(m)["target_ready"])

    def test_custom_headroom_is_separate_from_warning(self):
        m = model()
        m.update(target=1, warn_at=0.8, headroom_threshold=0.5)
        m["baseline"]["rps"] = 5
        result = capacity.analyze(m)
        self.assertFalse(result["target_ready"])
        self.assertEqual(result["target"]["components"][0]["status"], "ok")

    def test_numbers_reject_boolean_negative_nonfinite_and_wrong_types(self):
        for field in ("limit", "per_request"):
            for value in (True, False, -1, math.inf, -math.inf, math.nan, "1", None, 10 ** 1000):
                with self.subTest(field=field, value=str(value)[:30]):
                    m = model()
                    m["components"][0][field] = value
                    with self.assertRaises(ValueError):
                        capacity.analyze(m)
        for field in ("rps", "data_gb"):
            for value in (True, -1, math.inf, math.nan):
                m = model()
                m["baseline"][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    capacity.analyze(m)
        m = model()
        m["baseline"]["rps"] = 0
        with self.assertRaises(ValueError):
            capacity.analyze(m)

    def test_invalid_shapes_fail_cleanly(self):
        cases = [None, [], {}, {"baseline": {"rps": 1}, "components": {}},
                 {"baseline": {"rps": 1}, "components": ["bad"]}]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                capacity.analyze(value)
        for scenarios in ([], {}, [True], [0], [-1], [math.nan], [{"name": "missing factors"}],
                          [{"load_factor": -1}], [1, 1], [{"load_factor": True}]):
            m = model()
            m["scenarios"] = scenarios
            with self.subTest(scenarios=scenarios), self.assertRaises(ValueError):
                capacity.analyze(m)
        for threshold in (0, -0.1, 1.01, True, math.inf):
            m = model()
            m["warn_at"] = threshold
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                capacity.analyze(m)

    def test_storage_scaling_is_independent_when_requested(self):
        m = model()
        m["baseline"]["data_gb"] = 2
        m["components"].append({"name": "disk", "type": "storage", "per_gb": 2, "limit": 20})
        m["scenarios"] = [{"name": "more traffic", "load_factor": 10, "data_factor": 1},
                          {"name": "more data", "load_factor": 1, "data_factor": 10}]
        first, second = capacity.analyze(m)["scenarios"]
        self.assertEqual([c["demand"] for c in first["components"]], [10, 4])
        self.assertEqual([c["demand"] for c in second["components"]], [1, 40])
        self.assertEqual(first["failed_components"], ["api"])
        self.assertEqual(second["failed_components"], ["disk"])

    def test_legacy_shared_factors_and_aliases_preserved(self):
        m = model()
        m["baseline"]["data_gb"] = 2
        m["components"][0]["per_unit"] = m["components"][0].pop("per_request")
        m["components"].append({"name": "disk", "type": "storage", "per_gb": 1, "limit": 100})
        result = capacity.analyze(m)
        self.assertEqual(result["scenarios"][1]["load"], 10)
        self.assertEqual(result["scenarios"][1]["data_gb"], 20)
        self.assertIn("scale load and data together", result["scaling_assumption"])
        self.assertNotIn("per_request", m["components"][0])

    def test_concurrency_uses_seconds_and_rejects_batch_units(self):
        m = model()
        m["baseline"] = {"load": 20, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second"}
        m["components"][0].update(type="concurrency", hold_ms=100, limit=20)
        self.assertEqual(capacity.analyze(m)["scenarios"][0]["components"][0]["demand"], 2)
        m["baseline"] = {"load": 2000, "load_unit": "records per daily run", "load_kind": "batch"}
        with self.assertRaisesRegex(ValueError, "batch concurrency"):
            capacity.analyze(m)
        m["baseline"].update(execution_rate_per_second=5, execution_rate_source="measured in a test window")
        self.assertEqual(capacity.analyze(m)["scenarios"][0]["components"][0]["demand"], 0.5)
        self.assertEqual(capacity.analyze(m)["scenarios"][1]["components"][0]["demand"], 5)
        del m["baseline"]["execution_rate_source"]
        with self.assertRaises(ValueError):
            capacity.analyze(m)
        for invalid_base in ({"load": 20, "load_unit": "records per run"},
                             {"load": 20, "load_kind": "rate", "rate_basis": "minute"},
                             {"load": 20, "load_kind": "rate", "rate_basis": "nonsense"},
                             {"load": 20, "load_kind": "rate"}):
            m["baseline"] = invalid_base
            with self.subTest(base=invalid_base), self.assertRaises(ValueError):
                capacity.analyze(m)

    def test_legacy_batch_throughput_still_works(self):
        m = model()
        m["baseline"] = {"load": 2000, "load_unit": "shipments per daily run"}
        m["components"][0].update(per_request=3, limit=540)
        self.assertEqual(capacity.analyze(m)["first_failure"]["multiplier"], 0.09)

    def test_step_revalidates_full_model_for_added_storage(self):
        m = model()
        plan = {"steps": [step(add_components=[{"name": "disk", "type": "storage", "per_gb": 1, "limit": 10}])]}
        with self.assertRaisesRegex(ValueError, "baseline.data_gb"):
            capacity.analyze(m, plan)
        m["baseline"]["data_gb"] = 1
        result = capacity.analyze(m, plan)
        self.assertEqual(result["plan"]["first_failure"]["component"], "disk")

    def test_alias_changes_replace_original_demand_without_mutating_input(self):
        m = model()
        plan = {"steps": [step(changes={"api": {"per_unit": 0.1}}, delta=0)]}
        before = copy.deepcopy((m, plan))
        result = capacity.analyze(m, plan)
        self.assertEqual(result["plan"]["steps"][0]["scenarios"][0]["components"][0]["demand"], 0.1)
        self.assertEqual((m, plan), before)

    def test_plan_rejects_renames_duplicates_bad_removals_and_nonfinite_cost(self):
        invalid = [step(changes={"api": {"name": "renamed"}}),
                   step(remove_components=["missing"]),
                   step(add_components=[copy.deepcopy(model()["components"][0])]),
                   step(changes={"api": {"limit": math.nan}}),
                   step(changes={"api": {"per_request": -1}}),
                   step(changes={"api": {"per_request": True, "per_unit": 1}}),
                   step(delta=True), step(delta=math.inf), step(delta=10 ** 1000)]
        for change in invalid:
            with self.subTest(change=str(change)[:100]), self.assertRaises(ValueError):
                capacity.analyze(model(), {"steps": [change]})

    def test_target_stops_before_unneeded_changes(self):
        m = model()
        plan = {"target": 10, "baseline_monthly_cost_usd": 30, "monthly_budget_usd": 100,
                "steps": [step(limit=15, delta=10), step(limit=1000, delta=50)]}
        result = capacity.analyze(m, plan)["plan"]
        self.assertEqual(result["applied_step_count"], 1)
        self.assertEqual(result["stop_reason"], "target_ready")
        self.assertTrue(result["target_ready"])
        self.assertEqual(result["total_monthly_cost_usd"], 40)

    def test_total_budget_includes_baseline_spend_and_does_not_apply_blocked_step(self):
        plan = {"target": 100, "baseline_monthly_cost_usd": 90, "monthly_budget_usd": 100,
                "steps": [step(limit=1000, delta=11)]}
        result = capacity.analyze(model(), plan)["plan"]
        self.assertEqual(result["stop_reason"], "budget_exceeded")
        self.assertEqual(result["applied_step_count"], 0)
        self.assertEqual(result["total_monthly_cost_usd"], 90)
        self.assertEqual(result["blocked_step"]["proposed_total_monthly_cost_usd"], 101)
        self.assertFalse(result["target_ready"])
        plan["steps"][0]["monthly_cost_delta_usd"] = 10
        result = capacity.analyze(model(), plan)["plan"]
        self.assertEqual(result["total_monthly_cost_usd"], 100)
        self.assertEqual(result["stop_reason"], "target_ready")

    def test_unknown_spend_is_not_zero_and_over_budget_baseline_stops(self):
        plan = {"target": 100, "monthly_budget_usd": 100, "steps": [step()]}
        result = capacity.analyze(model(), plan)["plan"]
        # Unknown spend no longer stops the plan: steps apply and budget stays unknown.
        self.assertEqual(result["stop_reason"], "target_ready")
        self.assertEqual(result["budget_status"], "unknown")
        self.assertIsNone(result["total_monthly_cost_usd"])
        self.assertEqual(result["applied_step_count"], 1)
        self.assertTrue(any("budget_status is unknown" in w for w in result["warnings"]))
        plan["baseline_monthly_cost_usd"] = 101
        self.assertEqual(capacity.analyze(model(), plan)["plan"]["stop_reason"], "baseline_over_budget")

    def test_no_target_and_no_baseline_cost_remain_unknown(self):
        result = capacity.analyze(model(), {"steps": [step()]})["plan"]
        self.assertIsNone(result["target_ready"])
        self.assertIsNone(result["total_monthly_cost_usd"])
        self.assertEqual(result["cumulative_delta_usd"], 10)
        self.assertEqual(result["stop_reason"], "steps_exhausted")

    def test_zero_demand_is_not_a_claim_that_failure_is_impossible(self):
        m = model()
        m["components"][0]["per_request"] = 0
        result = capacity.analyze(m)
        self.assertIsNone(result["first_failure"]["multiplier"])
        self.assertIsNone(result["first_failure"]["component"])
        self.assertEqual(result["scenarios"][0]["components"][0]["demand_status"], "no demand under this scenario")
        self.assertIn("no demand under this scenario", capacity.scenario_report(m))
        self.assertNotIn("never", capacity.scenario_report(m))
        json.dumps(result, allow_nan=False)

    def test_zero_baseline_gives_null_multiplier_and_absolute_break_point(self):
        m = model()
        m["baseline"] = {"load": 0, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                         "status": "unknown"}
        m["components"].append({"name": "pool", "type": "concurrency", "per_request": 1, "hold_ms": 500, "limit": 4})
        result = capacity.analyze(m)
        first = result["first_failure"]
        self.assertEqual(first["component"], "pool")
        self.assertEqual(first["break_load"], 8)
        self.assertEqual(first["break_load_unit"], "rps")
        self.assertIsNone(first["multiplier"])
        self.assertIsNone(first["safe_multiplier"])
        self.assertIn("no baseline load", first["status"])
        rows = result["scenarios"][0]["components"]
        self.assertEqual(rows[0]["break_load"], 10)
        self.assertEqual(rows[1]["break_arrival_rate"], 8)
        self.assertIsNone(rows[0]["break_multiplier"])
        report = capacity.scenario_report(m)
        self.assertIn("8 rps (no baseline load; multiplier undefined)", report)
        self.assertNotIn("1.93x", report)
        m["baseline"]["load"] = -1
        with self.assertRaises(ValueError):
            capacity.analyze(m)

    def test_storage_break_point_and_first_failure_ranking_with_load(self):
        m = model()
        m["baseline"].update(data_gb=4, status="documented", source="ops/runbook.md:3")
        m["components"].append({"name": "disk", "type": "storage", "per_gb": 2, "limit": 20})
        result = capacity.analyze(m)
        self.assertEqual(result["scenarios"][0]["components"][1]["break_data_gb"], 10)
        first = result["first_failure"]
        self.assertEqual(first["component"], "disk")
        self.assertEqual(first["multiplier"], 2.5)
        self.assertEqual(first["break_load"], 2.5)
        self.assertEqual(first["multiplier_basis"], "documented baseline")

    def test_baseline_provenance_labels_and_validation(self):
        m = model()
        result = capacity.analyze(m)
        self.assertEqual(result["baseline"]["status"], "unknown")
        self.assertTrue(any("baseline.status missing" in w for w in result["warnings"]))
        m["baseline"]["status"] = "assumed"
        result = capacity.analyze(m)
        self.assertEqual(result["first_failure"]["multiplier"], 10)
        self.assertEqual(result["first_failure"]["multiplier_basis"], "assumed baseline")
        self.assertIn("at 10 rps (10.00x relative to an assumed baseline)", capacity.scenario_report(m))
        m["baseline"]["status"] = "measured"
        with self.assertRaisesRegex(ValueError, "baseline.source"):
            capacity.analyze(m)
        m["baseline"]["source"] = "  "
        with self.assertRaises(ValueError):
            capacity.analyze(m)
        m["baseline"]["source"] = "grafana export 2026-11-01, ops/metrics.csv:2"
        result = capacity.analyze(m)
        self.assertEqual(result["baseline"]["source"], m["baseline"]["source"])
        self.assertEqual(result["first_failure"]["multiplier_basis"], "measured baseline")
        self.assertIn("at 10.00x (10 rps)", capacity.scenario_report(m))
        m["baseline"]["status"] = "guessed"
        with self.assertRaises(ValueError):
            capacity.analyze(m)

    def test_component_evidence_passthrough_and_concurrency_warning(self):
        m = model()
        m["baseline"] = {"load": 10, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second"}
        m["components"][0].update(evidence=["app/api.py:12", "infra/main.tf:3-9"], basis="documented")
        m["components"].append({"name": "pool", "type": "concurrency", "per_request": 1, "hold_ms": 50,
                                "limit": 10, "basis": "assumed"})
        result = capacity.analyze(m)
        for s in result["scenarios"]:
            api, pool = s["components"]
            self.assertEqual(api["evidence"], ["app/api.py:12", "infra/main.tf:3-9"])
            self.assertEqual(api["basis"], "documented")
            self.assertEqual(pool["evidence"], [])
            self.assertIsNone(pool["verify_with"])
        self.assertTrue(any("'pool'" in w for w in result["warnings"]))
        m["components"][1]["verify_with"] = "load test at 2x with pool wait metrics"
        result = capacity.analyze(m)
        self.assertFalse(any("'pool'" in w for w in result["warnings"]))
        self.assertEqual(result["scenarios"][0]["components"][1]["verify_with"], m["components"][1]["verify_with"])
        for field, value in (("evidence", "app.py:1"), ("evidence", [1]), ("basis", "guess"), ("verify_with", 3)):
            bad = copy.deepcopy(m)
            bad["components"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                capacity.analyze(bad)

    def test_conditional_step_applied_and_counted(self):
        plan = {"target": 100, "steps": [step(limit=50, delta=None, cost_status="unknown", price_refs=[]),
                                         step(limit=1000, delta=None, cost_status="unknown", price_refs=[],
                                              status="conditional", condition="pool wait p99 > 50 ms in load test")]}
        result = capacity.analyze(model(), plan)["plan"]
        self.assertEqual(result["applied_step_count"], 2)
        self.assertEqual(result["conditional_step_count"], 1)
        self.assertEqual(result["steps"][0]["status"], "planned")
        self.assertEqual(result["steps"][1]["status"], "conditional")
        self.assertEqual(result["steps"][1]["condition"], "pool wait p99 > 50 ms in load test")
        self.assertTrue(result["target_ready"])
        self.assertIn("conditional: pool wait", capacity.plan_report(model(), plan))
        for bad in ({"status": "conditional"}, {"status": "conditional", "condition": " "},
                    {"status": "maybe", "condition": "x"}, {"condition": 5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                capacity.analyze(model(), {"steps": [step(**bad)]})

    def test_plan_complete_requires_target_or_max_scenario(self):
        result = capacity.analyze(model(), {"steps": [step(limit=50, delta=0)]})["plan"]
        self.assertEqual(result["stop_reason"], "steps_exhausted")
        self.assertEqual(result["max_scenario"], "100x")
        self.assertFalse(result["reaches_max_scenario"])
        self.assertFalse(result["plan_complete"])
        self.assertTrue(any("Plan ends before 100x" in w for w in result["warnings"]))
        self.assertEqual([s["name"] for s in result["scenarios"]], ["1x", "10x", "100x"])
        result = capacity.analyze(model(), {"steps": [step(limit=120, delta=0)]})["plan"]
        self.assertTrue(result["reaches_max_scenario"])
        self.assertFalse(result["max_scenario_ready"])
        self.assertFalse(result["plan_complete"])
        result = capacity.analyze(model(), {"target": 10, "steps": [step(limit=100, delta=0)]})["plan"]
        self.assertEqual(result["stop_reason"], "target_ready")
        self.assertTrue(result["plan_complete"])
        self.assertFalse(result["reaches_max_scenario"])
        self.assertEqual([s["name"] for s in result["scenarios"]], ["1x", "10x", "100x"])
        result = capacity.analyze(model(), {"steps": [step(limit=1000, delta=0), step(limit=10000, delta=0)]})["plan"]
        self.assertTrue(result["plan_complete"])

    def test_json_cli_and_invalid_input_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.json"
            path.write_text(json.dumps(model()))
            run = subprocess.run([sys.executable, str(SCRIPT), str(path), "--format", "json"], text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)["schema_version"], 1)
            path.write_text('{"baseline":{"rps":true},"components":[]}')
            run = subprocess.run([sys.executable, str(SCRIPT), str(path), "--format", "json"], text=True, capture_output=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(run.stdout, "")
            self.assertIn("error:", run.stderr)
            self.assertNotIn("Traceback", run.stderr)


class DataScenarioCompletenessTests(unittest.TestCase):
    def test_plan_complete_requires_every_scenario_ready(self):
        m = {"baseline": {"load": 10, "load_unit": "rps", "data_gb": 10, "status": "assumed"},
             "scenarios": [1, {"name": "traffic 100x", "load_factor": 100},
                           {"name": "data 100x", "load_factor": 1, "data_factor": 100}],
             "components": [{"name": "api", "type": "throughput", "per_request": 1, "limit": 100},
                            {"name": "disk", "type": "storage", "per_gb": 1, "limit": 1000}]}
        p = {"steps": [{"title": "Scale API", "changes": {"api": {"limit": 10000}},
                        "monthly_cost_delta_usd": None, "cost_status": "unknown"}]}
        self.assertFalse(capacity.analyze(m, p)["plan"]["plan_complete"])
        p["steps"].append({"title": "Grow disk", "changes": {"disk": {"limit": 10000}},
                           "monthly_cost_delta_usd": None, "cost_status": "unknown"})
        self.assertTrue(capacity.analyze(m, p)["plan"]["plan_complete"])


if __name__ == "__main__":
    unittest.main()
