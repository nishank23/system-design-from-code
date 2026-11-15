"""compare_runs: what changed between two runs, and which cited source lines explain it."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import support
import capacity_calc
import compare_runs

POOL, POSTGRES = "app DB connection pool", "Postgres max_connections"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def run_dir(self, name, change=None, fixture="docker_postgres", keep=("model.json", "capacity.json")):
        """A run directory holding the fixture's artifacts named in `keep`, after change(model)."""
        run = self.base / name
        shutil.copytree(support.FIXTURES / fixture / "artifacts", run)
        for path in run.iterdir():
            if path.name not in keep and path.name != "pages":
                path.unlink()
        if change:
            support.edit_json(run / "model.json", change)
        support.refresh_capacity(run)
        return run

    @staticmethod
    def bigger_pool(model):
        """The source now says pool_size=50: the pool holds 200 connections."""
        pool = model["components"][0]
        pool["limit"] = 200
        pool["evidence"][1] = {"cite": "app/db.py:6", "quote": "pool_size=50, max_overflow=0"}


class CompareTests(Case):
    def test_changed_source_line_explains_a_new_first_failure(self):
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", self.bigger_pool))
        self.assertEqual(result["first_failure"], {"old": POOL, "new": POSTGRES, "changed": True})
        self.assertEqual(result["break_point"], {"old": "1000 rps", "new": "1250 rps", "changed": True})
        self.assertEqual(result["cost"], {"old": "unknown", "new": "unknown", "changed": False})
        self.assertEqual(result["changed_lines"], [{
            "component": POOL, "old_cite": "app/db.py:6", "old_quote": "pool_size=10, max_overflow=0",
            "new_cite": "app/db.py:6", "new_quote": "pool_size=50, max_overflow=0"}])
        self.assertEqual(result["changed_inputs"], [{"where": POOL, "field": "limit", "old": 40, "new": 200}])
        self.assertEqual(result["since_last_run"],
                         f"Since last run: first failure {POOL} -> {POSTGRES}; break point 1000 rps -> 1250 rps; "
                         "cost unchanged; explained by app/db.py:6.")

    def test_no_change(self):
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new"))
        self.assertEqual((result["changed_lines"], result["changed_inputs"]), ([], []))
        self.assertEqual(result["since_last_run"], "Since last run: no change in first failure, break point or cost.")

    def test_quote_that_only_moved_is_not_a_changed_line(self):
        def moved(model):
            model["components"][0]["evidence"][1]["cite"] = "app/db.py:9"
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", moved))
        self.assertEqual(result["changed_lines"], [])
        self.assertEqual(result["since_last_run"], "Since last run: no change in first failure, break point or cost.")

    def test_model_input_changed_without_a_source_line(self):
        def slower(model):
            model["components"][0]["hold_ms"] = 80
            model["baseline"]["load"] = 30
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", slower))
        self.assertEqual(result["break_point"], {"old": "1000 rps", "new": "500 rps", "changed": True})
        self.assertEqual(result["changed_inputs"], [{"where": "baseline", "field": "load", "old": 20, "new": 30},
                                                    {"where": POOL, "field": "hold_ms", "old": 40, "new": 80}])
        self.assertEqual(result["since_last_run"],
                         "Since last run: first failure unchanged; break point 1000 rps -> 500 rps; cost unchanged; "
                         f"no cited source line changed; model inputs changed: baseline load, {POOL} hold_ms.")

    def test_range_is_printed_as_the_calculator_prints_it(self):
        def ranged(model):
            model["components"][0]["ranges"] = {"hold_ms": {"low": 20, "high": 80}}
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", ranged))
        self.assertEqual(result["break_point"]["new"], "500 rps to 2000 rps")
        self.assertEqual(result["break_point"]["new"], capacity_calc.fmt_range(
            json.loads((self.base / "new" / "capacity.json").read_text())["first_failure"]["break_load_range"], "rps"))

    def test_added_removed_and_newly_cited(self):
        def reshape(model):
            model["components"].pop()
            model["components"].append({"name": "queue", "type": "throughput", "per_request": 1, "limit": 500,
                                        "evidence": [{"cite": "app/main.py:11-12", "quote": "with engine.connect() as conn:"}]})
            model["components"][0]["evidence"].pop(0)
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", reshape))
        self.assertEqual(result["first_failure"]["new"], "queue")
        self.assertIn({"where": POSTGRES, "field": "component", "old": "present", "new": "absent"}, result["changed_inputs"])
        self.assertIn({"where": "queue", "field": "component", "old": "absent", "new": "present"}, result["changed_inputs"])
        lines = {(r["component"], r["old_cite"], r["new_cite"]) for r in result["changed_lines"]}
        self.assertEqual(lines, {(POOL, "Dockerfile:6", None), (POSTGRES, "docker-compose.yml:12", None),
                                 ("queue", None, "app/main.py:11-12")})
        self.assertIn("explained by Dockerfile:6, app/main.py:11-12, docker-compose.yml:12.", result["since_last_run"])

    def test_at_most_three_lines_are_named(self):
        def rewrite(model):
            for i, component in enumerate(model["components"]):
                for j, entry in enumerate(component["evidence"]):
                    entry.update(quote=f"changed line {i}{j}")
        line = compare_runs.compare(self.run_dir("old"), self.run_dir("new", rewrite))["since_last_run"]
        self.assertTrue(line.endswith("explained by Dockerfile:6, app/db.py:6, app/main.py:11-12 and 1 more."), line)


class CostTests(Case):
    def test_cost_of_a_plan_is_the_calculators_total(self):
        full = ("model.json", "capacity.json", "plan.json", "prices.json")
        result = compare_runs.compare(self.run_dir("old"), self.run_dir("new", keep=full))
        self.assertEqual(result["cost"], {"old": "unknown", "new": "USD 40.00 per month", "changed": True})
        self.assertIn("cost unknown -> USD 40.00 per month", result["since_last_run"])

    def test_cost_without_a_plan_is_the_first_cards(self):
        old, new = self.run_dir("old"), self.run_dir("new")
        (old / "decision.md").write_text("## Decision: keep\n\n- **Cost:** unknown\n")
        (new / "decision.md").write_text("## Decision: change a setting\n\n- **Cost:** `USD 0.00` per month\n"
                                         "\n## Decision: add capacity\n\n- **Cost:** USD 99.00 per month\n")
        self.assertEqual(compare_runs.compare(old, new)["cost"],
                         {"old": "unknown", "new": "USD 0.00 per month", "changed": True})

    def test_plan_the_calculator_rejects_has_unknown_cost(self):
        new = self.run_dir("new", keep=("model.json", "capacity.json", "plan.json"))
        support.edit_json(new / "plan.json", lambda p: p["steps"][0].update(changes={"no such component": {"limit": 1}}))
        self.assertEqual(compare_runs.compare(self.run_dir("old"), new)["cost"]["new"], "unknown")


class PreviousRunTests(Case):
    def test_timestamped_runs_are_ordered_by_name(self):
        names = ("20261113T090000Z", "20261114T090000Z", "20261115T090000Z")
        runs = [self.run_dir(name) for name in names]
        (self.base / "notes").mkdir()
        (self.base / "20261114T230000Z").mkdir()  # no capacity.json: not a run
        self.assertEqual(compare_runs.previous_run(runs[2]), runs[1])
        self.assertEqual(compare_runs.previous_run(runs[1]), runs[0])  # a later run is never "previous"
        self.assertIsNone(compare_runs.previous_run(runs[0]))

    def test_other_folders_are_ordered_by_capacity_file_time(self):
        import os
        old, new = self.run_dir("first"), self.run_dir("second")
        os.utime(old / "capacity.json", (1_700_000_000, 1_700_000_000))
        self.assertEqual(compare_runs.previous_run(new), old)
        self.assertIsNone(compare_runs.previous_run(old))


class MainTests(Case):
    def test_two_runs_print_the_comparison(self):
        old, new = self.run_dir("old"), self.run_dir("new", self.bigger_pool)
        code, out, err = support.run_main(compare_runs.main, [str(old), str(new)])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), [
            f"First failure: {POOL} -> {POSTGRES}",
            "Break point: 1000 rps -> 1250 rps",
            "Cost: unchanged (unknown)",
            "Changed source lines:",
            f'  {POOL}: app/db.py:6 "pool_size=10, max_overflow=0" -> app/db.py:6 "pool_size=50, max_overflow=0"',
            "Changed model inputs:",
            f"  {POOL} limit: 40 -> 200",
            f"Since last run: first failure {POOL} -> {POSTGRES}; break point 1000 rps -> 1250 rps; cost unchanged; "
            "explained by app/db.py:6."])

    def test_one_run_is_compared_with_the_one_before_it(self):
        self.run_dir("20261114T090000Z")
        new = self.run_dir("20261115T090000Z", self.bigger_pool)
        code, out, _ = support.run_main(compare_runs.main, [str(new), "--format", "json"])
        result = json.loads(out)
        self.assertEqual((code, result["old_run"]), (0, str(self.base / "20261114T090000Z")))
        self.assertEqual(result["first_failure"]["new"], POSTGRES)

    def test_no_previous_run_exits_1(self):
        code, out, _ = support.run_main(compare_runs.main, [str(self.run_dir("20261115T090000Z"))])
        self.assertEqual(code, 1)
        self.assertIn("no previous run next to", out)

    def test_unreadable_input_exits_2(self):
        old, new = self.run_dir("old"), self.run_dir("new")
        (new / "capacity.json").write_text("{not json")
        cases = ([str(old), str(new)], [str(old), str(self.base / "absent")], [str(self.base / "notes"), str(old)],
                 [str(old), str(old), str(old)])
        (self.base / "notes").mkdir()
        for argv in cases:
            with self.subTest(argv=argv):
                code, out, err = support.run_main(compare_runs.main, argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("error: ", err)


if __name__ == "__main__":
    unittest.main()
