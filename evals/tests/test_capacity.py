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
        self.assertEqual(result["stop_reason"], "baseline_spend_unknown")
        self.assertEqual(result["budget_status"], "unknown")
        self.assertIsNone(result["total_monthly_cost_usd"])
        self.assertEqual(result["applied_step_count"], 0)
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


if __name__ == "__main__":
    unittest.main()
