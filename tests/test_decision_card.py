"""check_artifacts --mode card on the docker fixture: a keep, a change and a measure-first decision.

The fixture: 20 rps today. The app DB connection pool (40 connections, held 40 ms) breaks at 1000 rps and
Postgres max_connections (50) at 1250 rps. The target decides which decision the calculator supports.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import support
import capacity_calc
import check_artifacts
from test_check_artifacts import ArtifactCase

POOL_NAME, POSTGRES_NAME = "app DB connection pool", "Postgres max_connections"  # as model.json names them
POOL, POSTGRES = "database connection pool", "database connection limit"  # their labels: what a card calls them
CITE = "`app/db.py:6` sets `pool_size=10, max_overflow=0`"
CHECK32 = ("mean pool checkout time per request from pg_stat_statements over the daily peak hour. Below 32 ms the "
           "database connection limit fails first; above, the pool.")
CHECK = ("mean time a request holds a connection, from a load test of GET /items. "
         "Above 80 ms this is not enough.")


def card(decision, why, change="none", cost="unknown", check=CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target", since=None):
    lines = [f"## Decision: {decision}", "", f"- **Why:** {why}", f"- **Change:** {change}", f"- **Cost:** {cost}",
             f"- **Check first:** {check}", f"- **Next limit after this:** {after}"]
    return "\n".join(lines + ([f"- **Since last run:** {since}"] if since else [])) + "\n"


# Target 100x (2000 rps): the pool is at 200% of its limit.
CHANGE = card("change a setting", f"{POOL} breaks first at 1000 rps; the target is 2000 rps. {CITE}.",
              "`app/db.py:6` `pool_size` from `10` to `25`")
# Target 10x (200 rps): the pool is at 20%, Postgres at 16%.
KEEP = card("keep", f"{POOL} is the first limit, at 1000 rps; the target is 200 rps. {CITE}.",
            cost="USD 0.00 per month", check="peak requests per second from 24 hours of access logs. "
            "Above 700 rps reverses this.", after=f"{POOL} at 1000 rps")
# Target 50x (1000 rps) with the hold time assumed between 20 and 80 ms: the pool breaks at 500 to 2000 rps.
MEASURE = card("measure first", f"{POOL} breaks at 500 rps to 2000 rps, and the target is 1000 rps, so the assumed "
               f"40 ms hold time decides it. {CITE}.", "none until measured",
               check=CHECK32)
HOLD = {"hold_ms": {"low": 20, "high": 80}}
# 35 to 80 ms: the pool breaks at 500 to 1143 rps, always before Postgres (1250 rps), so the action is stable.
HOLD_STABLE = {"hold_ms": {"low": 35, "high": 80}}
CASES = {"keep": ("10x", None, KEEP), "change a setting": ("100x", None, CHANGE), "measure first": (50, HOLD, MEASURE)}


def card_run(target, text, ranges=None, keep=(), model=None):
    """A change(repo, out) that turns the fixture into a default run: model.json with a target, capacity.json
    and decision.md, and none of the full-report artifacts except those in `keep`."""
    def apply(repo, out):
        for name in ("plan.json", "prices.json", "deployment.json", "infra-coverage.json", "architecture.md",
                     "REPORT.md"):
            if name not in keep:
                (out / name).unlink()
        if "prices.json" not in keep:
            shutil.rmtree(out / "pages")

        def edit(m):
            if target is not None:
                m["target"] = target
            if ranges:
                m["components"][0]["ranges"] = ranges
            if model:
                model(m)
        support.edit_json(out / "model.json", edit)
        support.refresh_capacity(out)
        (out / "decision.md").write_text(text)
    return apply


class CardCase(ArtifactCase):
    def run_card(self, target, text, ranges=None, mode="card", **kwargs):
        return self.check("docker_postgres", card_run(target, text, ranges, **kwargs), mode=mode)

    def assert_card_fails(self, fragment, target, text, ranges=None, only=True, **kwargs):
        code, checks, _ = self.run_card(target, text, ranges, **kwargs)
        self.assertEqual(code, 1)
        self.assertTrue(any(fragment in f for f in checks["failures"]), f"{fragment!r} not in {checks['failures']}")
        if only:
            self.assertEqual(len(checks["failures"]), 1, checks["failures"])
        return checks


class DecisionTests(CardCase):
    def test_keep_change_and_measure_first_pass(self):
        for decision, (target, ranges, text) in CASES.items():
            with self.subTest(decision=decision):
                code, checks, out = self.run_card(target, text, ranges)
                self.assertEqual((code, checks["failures"]), (0, []))
                self.assertEqual((checks["status"], checks["mode"]), ("pass", "card"))
                (one,) = checks["computed"]["decision"]["cards"]
                self.assertEqual((one["decision"], one["component"]), (decision, POOL_NAME))
                self.assertLessEqual(one["words"], 150)
                self.assertEqual(checks["computed"]["plan"], {"skipped": "card mode"})
                self.assertEqual(checks["computed"]["coverage"]["status"], "not reviewed")
                self.assertIn("checks: pass (0 failures); mode: card (no report, prices or plan)", self.stdout)
                self.assertFalse((out / "REPORT.md").exists())

    def test_keep_needs_every_component_under_the_warn_level(self):
        want = "decision 'keep' does not match capacity.json: every modelled component must stay under the warn level"
        checks = self.assert_card_fails(want, "100x", KEEP)  # 2000 rps: both components fail
        self.assertIn(f"{POOL_NAME} at 200%, {POSTGRES_NAME} at 160% of its limit", checks["failures"][0])
        checks = self.assert_card_fails(want, 40, KEEP)  # 800 rps: the pool is at 80%, over the 70% warn level
        self.assertIn(f"{POOL_NAME} at 80% of its limit", checks["failures"][0])
        code, checks, _ = self.run_card(30, KEEP)  # 600 rps: 60% and 48%
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_change_is_not_supported_when_everything_holds(self):
        checks = self.assert_card_fails("decision 'change a setting' does not match capacity.json", "10x", CHANGE)
        self.assertIn(f"'{POOL_NAME}' stays under the warn level at the target (20% of its limit); the decision is keep",
                      checks["failures"][0])

    def test_range_that_spans_the_target_requires_measure_first(self):
        for decision in ("keep", "change a setting", "add capacity"):
            with self.subTest(decision=decision):
                text = MEASURE.replace("## Decision: measure first", f"## Decision: {decision}").replace(
                    "none until measured", "none" if decision == "keep" else
                    "`app/db.py:6` `pool_size` from `10` to `25`")
                checks = self.assert_card_fails(f"decision '{decision}' does not hold across the assumed ranges", 50,
                                                text, HOLD)
                self.assertIn("the decision is measure first", checks["failures"][0])
        checks = self.assert_card_fails("decision 'add capacity' does not hold across the assumed ranges", 50,
                                        MEASURE.replace("measure first", "add capacity", 1).replace(
                                            "none until measured", "one more app host"), HOLD)
        self.assertIn(f"with '{POOL}' hold_ms below 32 ms the action is raise the limit on '{POSTGRES}', not raise "
                      f"the limit on '{POOL}'; the decision is measure first", checks["failures"][0])

    def test_range_wholly_below_or_above_the_target_is_not_measure_first(self):
        ranged = CHANGE.replace("breaks first at 1000 rps", "breaks first at 500 rps to 1143 rps")
        code, checks, _ = self.run_card("100x", ranged, HOLD_STABLE)  # at 2000 rps it fails even at the high end
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x",
                               MEASURE.replace("500 rps to 2000 rps", "500 rps to 1143 rps").replace("1000 rps", "2000 rps"),
                               HOLD_STABLE, only=False)
        code, checks, _ = self.run_card("10x", KEEP.replace("at 1000 rps; the", "at 500 rps to 2000 rps; the"), HOLD)
        self.assertEqual((code, checks["failures"]), (0, []))  # 200 rps: 40% of the limit at the low end

    def test_measure_first_is_allowed_when_the_load_itself_is_assumed(self):
        def guess(m):
            m["baseline"].update(status="assumed", source="scenario: launch day")
            for c in m["components"]:  # a guessed load needs a range on every assumed input
                c["ranges"] = {"hold_ms": {"low": 35, "high": 45}, "per_request": {"low": 1, "high": 1}}
        text = card("measure first", f"{POOL} breaks first at 888.9 rps to 1143 rps; the target is 2000 rps, from an "
                    f"assumed 20 rps today. {CITE}.", check="peak requests per second from 24 hours of access logs. "
                    "At or above 8.889 rps today, the target may reach the pool limit.")
        code, checks, _ = self.run_card("100x", text, model=guess)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x",
                               text.replace("888.9 rps to 1143 rps", "1000 rps"))

    def test_decision_must_be_one_of_the_four(self):
        self.assert_card_fails("decision 'scale up' is not one of: keep, change a setting, add capacity, change the code, measure first",
                               "100x", CHANGE.replace("change a setting", "scale up"))
        code, checks, _ = self.run_card("100x", CHANGE.replace("## Decision: change a setting",
                                                               "### **Decision:** Change a setting."))
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_card_needs_a_target(self):
        self.assert_card_fails("model.json has no target; a decision card needs the load the decision is for",
                               None, CHANGE)


class EvidenceTests(CardCase):
    def test_break_point_must_be_the_calculators(self):
        want = f"card 1 Why does not state the break point of '{POOL_NAME}' as capacity_calc.py prints it: '1000 rps'"
        for wrong in ("900 rps", "1,000 rps", "1000 requests per second", "50x"):
            with self.subTest(wrong=wrong):
                self.assert_card_fails(want, "100x", CHANGE.replace("at 1000 rps", f"at {wrong}"))
        for right in ("**1000 rps**", "1000 arrivals/s", "1000  RPS"):
            with self.subTest(right=right):
                code, checks, _ = self.run_card("100x", CHANGE.replace("at 1000 rps", f"at {right}"))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_range_needs_both_ends(self):
        want = f"Why does not state the break point of '{POOL_NAME}' as capacity_calc.py prints it: '500 rps to 2000 rps'"
        for wrong in ("breaks at 1000 rps", "breaks at 500 rps or more", "breaks at 500 to 2000 rps"):
            with self.subTest(wrong=wrong):
                self.assert_card_fails(want, 50, MEASURE.replace("breaks at 500 rps to 2000 rps", wrong), HOLD)

    def test_why_must_name_a_modelled_component(self):
        self.assert_card_fails("card 1 Why does not name a modelled component by its label in model.json", "100x",
                               CHANGE.replace(POOL, "the database pool", 1))

    def test_first_card_is_about_the_first_failure(self):
        text = card("keep", f"{POSTGRES} breaks at 1250 rps; the target is 200 rps. "
                    "`docker-compose.yml:12` sets `command: postgres -c max_connections=50`.", after=f"{POOL} at 1000 rps")
        self.assert_card_fails(f"card 1 is about '{POSTGRES_NAME}'; the first card is about the first failure '{POOL_NAME}'",
                               "10x", text)

    def test_citation_quote_must_be_in_the_file(self):
        cases = (("`pool_size=10, max_overflow=0`", "`pool_size=20, max_overflow=0`", "quote is not in the cited lines"),
                 ("`app/db.py:6`", "`app/db.py:2`", "quote is not in the cited lines"),
                 ("`app/db.py:6`", "`app/db.py:60`", "is outside lines"),
                 ("`app/db.py:6`", "`app/pool.py:6`", "does not resolve to a file under the repo"),
                 ("`pool_size=10, max_overflow=0`", "`pool`", "quote has 4 non-space characters; at least 8 are needed"))
        for old, new, error in cases:
            with self.subTest(new=new):
                self.assert_card_fails(f"card 1 Why: citation", "10x", KEEP.replace(old, new))
                self.assertIn(error, self.last_failures()[0])

    def last_failures(self):
        return json.loads((self.out_dir / "checks.json").read_text())["failures"]

    def run_card(self, *args, **kwargs):
        code, checks, out = super().run_card(*args, **kwargs)
        self.out_dir = out
        return code, checks, out

    def test_citation_is_required_in_backticks(self):
        want = "card 1 Why needs one citation: `path:line` and then the quoted text, each in backticks"
        self.assert_card_fails(want, "10x", KEEP.replace(CITE, "app/db.py:6 sets pool_size=10, max_overflow=0"))
        self.assert_card_fails(want, "10x", KEEP.replace(CITE, "See `app/db.py:6`"))

    def test_quote_with_a_backtick_or_double_quotes(self):
        text = KEEP.replace(CITE, '`Dockerfile:6` runs ``"--workers", "4"``')
        code, checks, _ = self.run_card("10x", text)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_old_value_must_be_on_the_cited_line(self):
        cases = (("`10` to `25`", "`20` to `25`", "'pool_size' with the old value '20' is not on app/db.py:6"),
                 ("`pool_size`", "`pool_max`", "'pool_max' with the old value '10' is not on app/db.py:6"),
                 ("`app/db.py:6` `pool_size`", "`app/db.py:5` `pool_size`",
                  "'pool_size' with the old value '10' is not on app/db.py:5"),
                 ("`10` to `25`", "`1` to `25`", "'pool_size' with the old value '1' is not on app/db.py:6"),
                 ("`10` to `25`", "`10` to `10`", "the new value is the old value"),
                 ("`app/db.py:6` `pool_size`", "`app/db.py:99` `pool_size`", "is outside lines"),
                 ("`app/db.py:6` `pool_size` from `10` to `25`", "raise pool_size to 25 in app/db.py",
                  "Change needs `path:line`, the `setting`, its `old value` and the `new value`"))
        for old, new, error in cases:
            with self.subTest(new=new):
                checks = self.assert_card_fails("card 1 Change", "100x", CHANGE.replace(old, new))
                self.assertIn(error, checks["failures"][0])

    def test_add_capacity_names_the_resource_and_keep_changes_nothing(self):
        add = CHANGE.replace("change a setting", "add capacity")
        code, checks, _ = self.run_card("100x", add.replace("`app/db.py:6` `pool_size` from `10` to `25`",
                                                            "one more app container, 4 workers, same image"))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("card 1 Change must name the exact resource to add", "100x",
                               add.replace("`app/db.py:6` `pool_size` from `10` to `25`", "none"))
        self.assert_card_fails("card 1 decision 'keep' changes nothing; Change must be 'none'", "10x",
                               KEEP.replace("**Change:** none", "**Change:** raise the pool anyway"))


class ShapeTests(CardCase):
    def test_word_limit(self):
        filler = " ".join(["really"] * 150)
        checks = self.assert_card_fails("words; at most 150", "100x", CHANGE.replace("Above 80 ms", f"Above {filler} 80 ms"))
        self.assertRegex(checks["failures"][0], r"^decision\.md card 1 has \d{3} words; at most 150$")
        words = check_artifacts.parse_cards(CHANGE)[0][0]["text"].split()
        used = sum(1 for w in words if any(ch.isalnum() for ch in w))
        exact = CHANGE.replace("Above 80 ms", " ".join(["really"] * (150 - used)) + " Above 80 ms")
        code, checks, _ = self.run_card("100x", exact)
        self.assertEqual((code, checks["computed"]["decision"]["cards"][0]["words"]), (0, 150))
        self.assert_card_fails("has 151 words; at most 150", "100x", exact.replace("really", "really really", 1))

    def test_every_field_is_required(self):
        for label in ("Why", "Change", "Cost", "Check first", "Next limit after this"):
            with self.subTest(label=label):
                text = "\n".join(l for l in CHANGE.splitlines() if f"**{label}:**" not in l) + "\n"
                self.assert_card_fails(f"card 1 has no '{label}' line", "100x", text, only=label != "Why")

    def test_file_must_hold_cards_and_nothing_else(self):
        self.assert_card_fails("decision.md has no card; start one with '## Decision: '", "100x",
                               "# Decision\n\nRaise the pool.\n", only=False)
        self.assert_card_fails("decision.md has text outside a card: 'Here is my analysis", "100x",
                               "Here is my analysis of the system.\n\n" + CHANGE)
        code, checks, _ = self.run_card("100x", "# items-api\n\n" + CHANGE)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_check_first_and_next_limit(self):
        self.assert_card_fails("card 1 Check first must name one measurement", "100x", CHANGE.replace(CHECK, "none"))
        self.assert_card_fails("card 1 Next limit after this must name a modelled component by its label, or say none or unknown",
                               "100x", CHANGE.replace(f"{POSTGRES} at 1250 rps", "the database"))
        for fine in ("none modelled", "unknown until measured", f"{POOL} again, at 2500 rps"):
            with self.subTest(after=fine):
                code, checks, _ = self.run_card("100x", CHANGE.replace(f"{POSTGRES} at 1250 rps", fine))
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_cost_is_unknown_without_a_verified_price(self):
        want = "card 1 Cost needs billing evidence for this setting change in its plan step; write 'unknown'"
        paid = CHANGE.replace("**Cost:** unknown", "**Cost:** USD 40.00 per month")
        self.assert_card_fails(want, "100x", paid)
        self.assert_card_fails("card 1 Cost must be a monthly amount or 'unknown'", "100x",
                               CHANGE.replace("**Cost:** unknown", "**Cost:** cheap"))
        self.assert_card_fails(want, "100x", paid.replace("40.00", "0.00"))
        self.assert_card_fails(want, "100x", paid, keep=("prices.json",))  # a price for another change

    def test_user_numbers_and_traffic_claims_follow_the_report_rules(self):
        self.assert_card_fails("decision.md:3 states a number of users ('50,000 users') but model.json has no "
                               "baseline.users", "100x", CHANGE.replace("the target is 2000 rps", "about 50,000 users"))
        self.assert_card_fails("decision.md:3 describes traffic as measured", "100x",
                               CHANGE.replace("the target is 2000 rps", "measured peak traffic is 20 rps"))


class FurtherCardTests(CardCase):
    SECOND = card("change a setting", f"{POSTGRES} breaks at 1250 rps, under the 2000 rps target. "
                  "`docker-compose.yml:12` sets `command: postgres -c max_connections=50`.",
                  "`docker-compose.yml:12` `max_connections` from `50` to `200`", "unknown",
                  check="idle connections in pg_stat_activity at peak. Under 20 in use: leave it.", after="none modelled")

    def test_second_card_for_an_independent_decision(self):
        code, checks, _ = self.run_card("100x", CHANGE + "\n---\n\n" + self.SECOND)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertEqual([(c["decision"], c["component"]) for c in checks["computed"]["decision"]["cards"]],
                         [("change a setting", POOL_NAME), ("change a setting", POSTGRES_NAME)])

    def test_each_further_card_is_checked_too(self):
        self.assert_card_fails(f"card 2 Why does not state the break point of '{POSTGRES_NAME}'", "100x",
                               CHANGE + self.SECOND.replace("1250 rps", "1500 rps", 1))
        self.assert_card_fails("card 2 Change: 'max_connections' with the old value '100' is not on "
                               "docker-compose.yml:12", "100x", CHANGE + self.SECOND.replace("`50` to", "`100` to"))

    def test_no_second_card_for_the_same_component_and_no_further_keep(self):
        self.assert_card_fails(f"card 2 is about '{POOL_NAME}' again; further cards are for independent decisions",
                               "100x", CHANGE + CHANGE)
        keep = self.SECOND.replace("change a setting", "keep").replace(
            "`docker-compose.yml:12` `max_connections` from `50` to `200`", "none")
        self.assert_card_fails("card 2 decision 'keep' belongs on the first card only", "100x", CHANGE + keep)

    def test_at_most_three_cards(self):
        checks = self.assert_card_fails("decision.md has 4 cards; at most 3", "100x",
                                        CHANGE + self.SECOND + self.SECOND + self.SECOND, only=False)
        self.assertEqual(len(checks["computed"]["decision"]["cards"]), 3)


class ModeTests(CardCase):
    def test_card_mode_needs_the_card(self):
        def no_card(repo, out):
            card_run("100x", CHANGE)(repo, out)
            (out / "decision.md").unlink()
        code, checks, _ = self.check("docker_postgres", no_card, mode="card")
        self.assertEqual((code, checks["failures"]), (1, ["decision.md is missing"]))

    def test_evidence_and_capacity_checks_are_unchanged(self):
        cases = ((lambda m: m["components"][0].update(evidence=[{"cite": "app/db.py:6", "quote": "pool_size=99"}]),
                  "quote is not in the cited lines"),
                 (lambda m: m["components"][0].pop("verify_with"), "has no verify_with load test"))
        for change, failure in cases:
            with self.subTest(failure=failure):
                code, checks, _ = self.run_card("100x", CHANGE, model=change)
                self.assertEqual(code, 1)
                self.assertTrue(any(failure in f for f in checks["failures"]), checks["failures"])

        def stale(repo, out):
            card_run("100x", CHANGE)(repo, out)
            support.edit_json(out / "model.json", lambda m: m["components"][0].update(limit=80))
        code, checks, _ = self.check("docker_postgres", stale, mode="card")
        self.assertTrue(any("capacity.json first_failure differs" in f for f in checks["failures"]))

    def test_full_report_checks_the_card_when_it_has_one(self):
        def add(text):
            def apply(repo, out):
                support.edit_json(out / "model.json", lambda m: m.update(target="100x"))
                support.refresh_capacity(out)
                (out / "decision.md").write_text(text)
            return apply
        paid = card("add capacity", f"{POSTGRES} breaks at 1250 rps, under the 2000 rps target. "
                    "`docker-compose.yml:12` sets `command: postgres -c max_connections=50`.",
                    "a larger Postgres host with max_connections 300", "USD 40.00 per month",  # plan.json step 1
                    check="connections in use in pg_stat_activity at peak. Under 30: leave it.",
                    after=f"{POOL} at 1000 rps, not enough for the target")
        code, checks, _ = self.check("docker_postgres", add(paid))  # full mode: the fixture price verifies
        self.assertEqual((code, checks["failures"], checks["mode"]), (0, [], "full"))
        self.assertEqual(checks["computed"]["decision"]["cards"][0]["decision"], "add capacity")
        code, checks, _ = self.check("docker_postgres", add(KEEP))
        self.assertEqual(code, 1)
        self.assertIn("decision 'keep' does not match capacity.json", checks["failures"][0])
        code, checks, _ = self.check("docker_postgres")  # and a full report without a card is as before
        self.assertEqual((code, "decision" in checks["computed"]), (0, False))


class SinceLastRunTests(CardCase):
    LINE = "Since last run: no change in first failure, break point or cost."

    def with_previous(self, text, target="100x"):
        """A default run with an earlier run beside it: the same model, with no card."""
        def apply(repo, out):
            card_run(target, text)(repo, out)
            previous = out.parent / "earlier"
            previous.mkdir()
            for name in ("model.json", "capacity.json"):
                shutil.copy(out / name, previous / name)
            os.utime(previous / "capacity.json", (1_700_000_000, 1_700_000_000))
        return apply

    def test_line_is_required_when_a_previous_run_exists(self):
        code, checks, out = self.check("docker_postgres", self.with_previous(CHANGE), mode="card")
        self.assertEqual(checks["failures"], [
            f"decision.md card 1 needs the line compare_runs.py prints for the previous run: '{self.LINE}'"])
        self.assertEqual(checks["computed"]["decision"]["previous_run"], str(out.parent / "earlier"))

    def test_line_copied_from_compare_runs_passes(self):
        for since in (self.LINE.split(": ", 1)[1], self.LINE.split(": ", 1)[1].rstrip(".").upper()):
            with self.subTest(since=since):
                text = card("change a setting", f"{POOL} breaks first at 1000 rps; the target is 2000 rps. {CITE}.",
                            "`app/db.py:6` `pool_size` from `10` to `25`", since=since)
                code, checks, _ = self.check("docker_postgres", self.with_previous(text), mode="card")
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_a_line_that_is_not_the_comparison_fails(self):
        text = CHANGE + "- **Since last run:** much better than before.\n"
        code, checks, _ = self.check("docker_postgres", self.with_previous(text), mode="card")
        self.assertIn("needs the line compare_runs.py prints", checks["failures"][0])

    def test_line_without_a_previous_run_fails(self):
        self.assert_card_fails("card 1 has a 'Since last run' line but there is no previous run next to this one",
                               "100x", CHANGE + "- **Since last run:** no change.\n")
        code, checks, _ = self.run_card("100x", CHANGE)
        self.assertIsNone(checks["computed"]["decision"]["previous_run"])


if __name__ == "__main__":
    unittest.main()


def fill(text, **fields):
    """The draft with each <fill: ...> field replaced: change=, check=, after= give the new field text."""
    names = {"change": "Change", "check": "Check first", "after": "Next limit after this"}
    lines = []
    for line in text.splitlines():
        for key, label in names.items():
            if line.startswith(f"- **{label}:**") and "<fill" in line and key in fields:
                line = f"- **{label}:** {fields[key]}"
        lines.append(line)
    return "\n".join(lines) + "\n"


LIVE_CHECK = "connections in use at the daily peak, from pg_stat_activity. Above 35 of 40 confirms it."


class RelativeTargetCommandTests(unittest.TestCase):
    """Exercise the installed card commands with the repository and artifacts in their normal locations."""

    def run_directory(self, fixture, model):
        repo, _ = support.workspace(self, fixture)
        out = repo / ".scale-plan" / "20261121T090000Z"
        out.mkdir(parents=True)
        (out / "model.json").write_text(json.dumps(model))
        return repo, out

    def emit(self, out):
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "capacity_calc.py", out / "model.json",
                                 "--format", "json", "--emit-card", out / "decision.draft.md"],
                                cwd=out.parent.parent, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (out / "capacity.json").write_text(result.stdout)
        return (out / "decision.draft.md").read_text()

    def check(self, repo, out, card, success=True):
        (out / "decision.md").write_text(card)
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "check_artifacts.py",
                                 "--repo", repo, "--out", out, "--mode", "card"],
                                cwd=repo, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return json.loads((out / "checks.json").read_text())["failures"]

    def test_unused_prometheus_dependency_does_not_establish_todays_traffic(self):
        model = support.artifact("terraform_lambda", "model.json")
        model["target"] = "10x"
        repo, out = self.run_directory("terraform_lambda", model)
        (repo / "requirements.txt").write_text("prometheus-client==0.20.0\n")
        for status in ("unknown", "assumed"):
            with self.subTest(status=status):
                model["baseline"].update(status=status, source="illustrative scenario")
                (out / "model.json").write_text(json.dumps(model))
                draft = self.emit(out)
                self.assertTrue(draft.startswith("## Decision: measure first\n"), draft)
                fields = check_artifacts.parse_cards(draft)[0][0]["fields"]
                self.assertIn("25 rps", fields["Why"])
                self.assertIn("10x", fields["Why"])
                self.assertIn("conditional", fields["Why"])
                self.assertNotIn("the target is 20 rps", fields["Why"])
                self.assertIn("Today's threshold is 2.5 rps", fields["Check first"])
                self.check(repo, out, draft)
                failures = self.check(repo, out, draft.replace("2.5 rps", "25 rps"), success=False)
                self.assertTrue(any("2.5 rps" in failure for failure in failures), failures)

    def test_independent_traffic_and_data_targets_select_the_failing_resource(self):
        traffic = {"name": "traffic surge", "load_factor": 10, "data_factor": 1}
        data = {"name": "data growth", "load_factor": 1, "data_factor": 10}
        model = {"name": "events", "scenarios": [1, traffic, data],
                 "baseline": {"load": 10, "load_unit": "rps", "data_gb": 10, "status": "user-provided",
                              "source": "user reported 10 rps and 10 GB"},
                 "components": [
                     {"name": "writes", "label": "table writes", "type": "throughput", "limit": 50, "per_request": 1,
                      "limit_basis": "assumed", "evidence": [{"cite": "events.md:1", "quote": "one write per event"}]},
                     {"name": "volume", "label": "database storage", "type": "storage", "limit": 25, "per_gb": 1,
                      "limit_basis": "assumed", "evidence": [{"cite": "events.md:2", "quote": "one GB stored per GB ingested"}]}]}
        cases = ((traffic, "writes", "table writes", "Add two provisioned write partitions for 150 rps total."),
                 (data, "volume", "database storage", "Add 125 GB to the database volume for 150 GB total."))
        cards = []
        for target, subject, label, proposal in cases:
            with self.subTest(target=target["name"]):
                model["target"] = target["name"]
                repo, out = self.run_directory("terraform_lambda", model)
                (repo / "events.md").write_text("one write per event\none GB stored per GB ingested\n")
                step = {"title": proposal, "changes": {subject: {"limit": 150}}, "monthly_cost_delta": None,
                        "cost_status": "unknown"}
                (out / "next.json").write_text(json.dumps({"steps": [step]}))
                draft = self.emit(out)
                capacity = json.loads((out / "capacity.json").read_text())
                self.assertEqual(capacity["first_failure"]["component"], "volume")
                self.assertEqual(capacity["target"]["failed_components"], [subject])
                why = check_artifacts.parse_cards(draft)[0][0]["fields"]["Why"]
                self.assertIn(label, why)
                self.assertIn("100 rps" if subject == "writes" else "100 GB", why)
                self.check(repo, out, draft)
                checked = json.loads((out / "checks.json").read_text())
                self.assertEqual(checked["computed"]["decision"]["cards"][0]["component"], subject)
                cards.append((repo, out, draft))
        for (repo, out, _), (_, _, other_card) in zip(cards, reversed(cards)):
            failures = self.check(repo, out, other_card, success=False)
            self.assertTrue(any("first card is about" in failure for failure in failures), failures)

        model["baseline"].update(status="assumed", source="conditional traffic scenario")
        for target, subject, label, _ in cases:
            with self.subTest(conditional=target["name"]):
                model["target"] = target["name"]
                repo, out = self.run_directory("terraform_lambda", model)
                (repo / "events.md").write_text("one write per event\none GB stored per GB ingested\n")
                draft = self.emit(out)
                self.assertIn("## Decision: measure first", draft)
                self.assertIn(label, check_artifacts.parse_cards(draft)[0][0]["fields"]["Why"])
                self.check(repo, out, draft)

    def test_relative_target_uses_the_peak_from_an_observed_window(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "10x"
        repo, out = self.run_directory("docker_postgres", model)
        shutil.copy(support.FIXTURES / "metrics" / "hourly_counts.csv", repo / "items-api.csv")
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "ingest_metrics.py", "items-api.csv",
                                 "--workload", "items-api", "--timestamp", "ts", "--count", "requests",
                                 "--bucket-seconds", "3600"],
                                cwd=repo, check=True, capture_output=True, text=True)
        model["baseline"] = json.loads(result.stdout)["baseline"]
        (out / "model.json").write_text(json.dumps(model))
        draft = self.emit(out)
        self.assertIn("## Decision: keep", draft)
        self.assertIn("400 rps (10x the measured baseline of 40 rps from items-api.csv", draft)
        self.check(repo, out, fill(draft, check=LIVE_CHECK))

    def test_dockerfile_cannot_establish_a_measured_peak_of_20_rps(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "10x"
        model["baseline"].update(status="measured", source="Dockerfile:6")
        repo, out = self.run_directory("docker_postgres", model)
        failures = self.check(repo, out, fill(self.emit(out), check=LIVE_CHECK), success=False)
        self.assertTrue(any("measured baseline" in failure for failure in failures), failures)
        model["baseline"].update(status="user-provided", source="user: items-api peaks at 20 rps")
        (out / "model.json").write_text(json.dumps(model))
        self.check(repo, out, fill(self.emit(out), check=LIVE_CHECK))

    def test_measured_20_rps_matches_the_exported_series_and_window(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "10x"
        repo, out = self.run_directory("docker_postgres", model)
        export = repo / "traffic.csv"
        export.write_text("time,workload,rps\n" + "".join(
            f"2026-10-01T{hour:02d}:00:00Z,items-api,{20 if hour == 18 else 8}\n" for hour in range(24)))
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "ingest_metrics.py", export.name,
                                 "--timestamp", "time", "--rate", "rps", "--bucket-seconds", "3600"],
                                cwd=repo, check=True, capture_output=True, text=True)
        base = json.loads(result.stdout)["baseline"]
        self.assertEqual(base["load"], 20)
        model["baseline"] = base
        (out / "model.json").write_text(json.dumps(model))
        card = fill(self.emit(out), check=LIVE_CHECK)
        self.check(repo, out, card)
        for field, value in (("workload", "billing-jobs"), ("window_end", "2026-10-03T00:00:00Z")):
            with self.subTest(field=field):
                changed = {**base, "observation": {**base["observation"], field: value}}
                (out / "model.json").write_text(json.dumps({**model, "baseline": changed}))
                failures = self.check(repo, out, fill(self.emit(out), check=LIVE_CHECK), success=False)
                self.assertTrue(any("measured baseline" in failure for failure in failures), failures)
        (out / "model.json").write_text(json.dumps(model))
        export.write_text(export.read_text().replace("items-api,20", "items-api,30"))
        failures = self.check(repo, out, card, success=False)
        self.assertTrue(any("measured baseline" in failure and "30" in failure for failure in failures), failures)

    def test_saved_peak_observation_must_support_the_claimed_value_and_unit(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "10x"
        repo, _ = self.run_directory("docker_postgres", model)
        quote = "items-api 2026-10-01 to 2026-10-02 observed peak 20 rps, average 8 rps, target peak 50 rps"
        (repo / "traffic.log").write_text(quote + "\n")
        model["baseline"].update(status="measured", source="traffic.log:1", observation={
            "workload": "items-api", "window_start": "2026-10-01", "window_end": "2026-10-02", "quote": quote})
        self.assertEqual(check_artifacts.check_traffic(repo, model, {}), [])
        for change in ({"load": 8}, {"load": 50}, {"load_unit": "jobs/hour"}):
            with self.subTest(change=change):
                altered = {**model, "baseline": {**model["baseline"], **change}}
                self.assertTrue(check_artifacts.check_traffic(repo, altered, {}))

    def test_a_peak_file_written_into_the_run_folder_is_not_a_measurement(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "10x"
        repo, out = self.run_directory("docker_postgres", model)
        peak = {"workload": "items-api", "window": "2026-11-20T12:00:00Z/PT1H", "peak_requests_per_second": 20}
        (out / "peak.json").write_text(json.dumps(peak))
        model["baseline"].update(status="measured", source=f"{out.relative_to(repo)}/peak.json")
        (out / "model.json").write_text(json.dumps(model))
        card = fill(self.emit(out), check=LIVE_CHECK)
        failures = self.check(repo, out, card, success=False)
        self.assertTrue(any("measured baseline" in f and "run folder" in f for f in failures), failures)
        # The same summary committed to the repository is evidence.
        (repo / "ops").mkdir()
        (repo / "ops" / "peak.json").write_text(json.dumps(peak))
        model["baseline"]["source"] = "ops/peak.json"
        (out / "model.json").write_text(json.dumps(model))
        self.check(repo, out, fill(self.emit(out), check=LIVE_CHECK))

    def test_provisioned_write_capacity_uses_supplied_peak_and_unknown_cost(self):
        model = support.artifact("terraform_lambda", "model.json")
        model["target"] = "10x"
        model["baseline"].update(load=4, status="user-provided", source="user: peak of 4 rps")
        repo, out = self.run_directory("terraform_lambda", model)
        change = "`infra/main.tf:25` `write_capacity` from `25` to `100`"
        draft = self.emit(out)
        self.assertTrue(draft.startswith("## Decision: change a setting\n"), draft)
        self.assertIn("40 rps", draft)
        self.assertIn("- **Cost:** unknown", draft)
        completed = fill(draft, change=change, check="Table writes from the daily peak hour. Below 25 rps it holds.",
                         after="unknown")
        self.check(repo, out, completed)
        free = completed.replace("**Cost:** unknown", "**Cost:** USD 0.00 per month")
        self.check(repo, out, free, success=False)
        # A verified price without the link to this component's billed units cannot price the change.
        artifacts = support.FIXTURES / "terraform_lambda" / "artifacts"
        shutil.copy(artifacts / "plan.json", out / "next.json")
        shutil.copy(artifacts / "prices.json", out)
        shutil.copytree(artifacts / "pages", out / "pages")
        support.edit_json(out / "next.json", lambda p: p["steps"][0].pop("provided_by"))
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, completed)
        self.check(repo, out, completed.replace("**Cost:** unknown", "**Cost:** USD 37.50 per month"), success=False)
        # A free price for something else (inbound transfer) does not make the 75 extra write units free.
        quote = "Inbound data transfer: USD 0.00 per GB."
        (out / "pages" / "transfer.txt").write_text(quote)
        transfer = {"id": "transfer-in", "sku": "data-transfer-in", "unit": "GB", "currency": "USD",
                    "region": "us-east-1", "unit_price": 0, "price_excerpt": quote,
                    "source_url": "https://cloud.example.com/transfer", "fetched_at": "2026-11-01T12:00:00Z",
                    "page_path": "transfer.txt", "page_sha256": hashlib.sha256(quote.encode()).hexdigest()}
        support.edit_json(out / "prices.json", lambda p: p["entries"].append(transfer))
        support.edit_json(out / "next.json", lambda p: p["steps"][0].update(price_refs=["transfer-in"]))
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, free, success=False)
        support.edit_json(out / "next.json", lambda p: p["steps"][0].update(
            provided_by={"units_per_host": 1, "count": 100, "existing_count": 25, "price_ref": "wcu-month"}))
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, free, success=False)
        shutil.copy(artifacts / "plan.json", out / "next.json")
        (out / "pages" / "table-pricing.html").write_text("pricing evidence no longer available")
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, completed)

    def test_write_capacity_cost_is_calculated_through_both_card_commands(self):
        model = support.artifact("terraform_lambda", "model.json")
        model["target"] = "10x"
        model["baseline"].update(load=4, status="user-provided", source="user: peak of 4 rps")
        artifacts = support.FIXTURES / "terraform_lambda" / "artifacts"
        for filename in ("next.json", "plan.json"):
            with self.subTest(filename=filename):
                repo, out = self.run_directory("terraform_lambda", model)
                shutil.copytree(artifacts / "pages", out / "pages")
                shutil.copy(artifacts / "prices.json", out)
                path = out / filename
                shutil.copy(artifacts / "plan.json", path)
                draft = self.emit(out)
                self.assertIn("## Decision: change a setting", draft)
                self.assertIn("- **Cost:** USD 37.50 per month", draft)
                priced = fill(draft, change="`infra/main.tf:25` `write_capacity` from `25` to `100`",
                              check="Table writes from the daily peak hour. Below 25 rps it holds.", after="unknown")
                self.check(repo, out, priced)
                forged = priced.replace("37.50", "9,999.00")
                self.check(repo, out, forged, success=False)
                support.edit_json(path, lambda p: p["steps"][0].update(monthly_cost_delta=9999))
                self.assertIn("- **Cost:** USD 37.50 per month", self.emit(out))
                for card in (priced, forged):
                    failures = self.check(repo, out, card, success=False)
                    self.assertTrue(any("9,999.00" in f and "37.50" in f for f in failures), failures)
                support.edit_json(path, lambda p: p["steps"][0].update(monthly_cost_delta=0))
                self.assertIn("- **Cost:** USD 37.50 per month", self.emit(out))
                self.check(repo, out, priced.replace("37.50", "0.00"), success=False)
                # Inconsistent counts cannot explain the configured increase from 25 to 100.
                plan = json.loads(path.read_text())
                plan["steps"][0]["provided_by"]["DynamoDB write capacity"]["existing_count"] = 50
                path.write_text(json.dumps(plan))
                self.assertIn("- **Cost:** unknown", self.emit(out))
                self.check(repo, out, priced.replace("USD 37.50 per month", "unknown"))
                self.check(repo, out, forged, success=False)

    def test_setting_cost_uses_the_rates_billing_period_and_tiers(self):
        plan = support.artifact("terraform_lambda", "plan.json")
        del plan["steps"][0]["monthly_cost_delta"]
        component = next(c for c in support.artifact("terraform_lambda", "model.json")["components"]
                         if c["name"] == "DynamoDB write capacity")
        tiers = [{"up_to": 50, "unit_price": 0.5}, {"up_to": None, "unit_price": 0.25}]
        for rate, delta in (({"unit": "unit-hour", "unit_price": 0.5}, 75 * 0.5 * 730),
                            ({"unit": "request", "unit_price": 0.5}, None),
                            ({"unit": "unit-month", "tiers": tiers}, 25 * 0.5 + 50 * 0.25),
                            ({"unit": "unit-month", "tiers": tiers[:1]}, None)):
            with self.subTest(rate=rate):
                verified = {"wcu-month": {**rate, "currency": "USD"}}
                self.assertEqual(check_artifacts.setting_delta(plan, component, verified), delta)

    def test_zero_incremental_cost_on_existing_hosts(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        repo, out = self.run_directory("docker_postgres", model)
        step = support.artifact("docker_postgres", "plan.json")["steps"][1]
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        draft = self.emit(out)
        self.assertTrue(draft.startswith("## Decision: change a setting\n"), draft)
        self.assertIn("- **Cost:** USD 0.00 per month", draft)
        completed = fill(draft, change="`app/db.py:6` `pool_size` from `10` to `50`", check=LIVE_CHECK,
                         after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.check(repo, out, completed)
        # The paid host covers 200 connections in total, or 50 per worker across four workers.
        larger = completed.replace("from `10` to `50`", "from `10` to `200`")
        failures = self.check(repo, out, larger, success=False)
        self.assertTrue(any("new limit next.json step 1 sets" in f for f in failures), failures)
        del step["provided_by"]
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, completed, success=False)

    def test_a_verified_zero_rate_covers_a_setting_change(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        repo, out = self.run_directory("docker_postgres", model)
        quote = "Additional database pool connections cost USD 0.00 per connection-month."
        (out / "pages").mkdir()
        page = out / "pages" / "pool.txt"
        page.write_text(quote)
        price = {"id": "pool-connection", "sku": "additional-pool-connection", "unit": "connection-month",
                 "currency": "USD", "region": "fixture", "unit_price": 0, "price_excerpt": quote,
                 "source_url": "https://billing.example.com/pool", "fetched_at": "2026-11-01T12:00:00Z",
                 "page_path": page.name, "page_sha256": hashlib.sha256(page.read_bytes()).hexdigest()}
        (out / "prices.json").write_text(json.dumps({"entries": [price]}))
        billed = {"units_per_host": 1, "count": 100, "existing_count": 40, "price_ref": price["id"]}
        step = {"title": "Raise pool_size to 25", "changes": {POOL_NAME: {"limit": 100}},
                "monthly_cost_delta": 0, "price_refs": [price["id"]]}
        # Cited but not named as what bills the pool: the zero rate establishes nothing.
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        draft = self.emit(out)
        self.assertIn("- **Cost:** unknown", draft)
        completed = fill(draft, change="`app/db.py:6` `pool_size` from `10` to `25`", check=LIVE_CHECK,
                         after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.check(repo, out, completed)
        self.check(repo, out, completed.replace("**Cost:** unknown", "**Cost:** USD 0.00 per month"), success=False)
        step["provided_by"] = billed
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        draft = self.emit(out)
        self.assertIn("## Decision: change a setting", draft)
        self.assertIn("- **Cost:** USD 0.00 per month", draft)
        completed = completed.replace("**Cost:** unknown", "**Cost:** USD 0.00 per month")
        self.check(repo, out, completed)
        page.write_text("Additional database pool connections have a monthly charge.")
        self.assertIn("- **Cost:** unknown", self.emit(out))
        self.check(repo, out, completed, success=False)


class DraftCardTests(CardCase):
    """capacity_calc.py --emit-card: the parts the calculator decides are already right, so filling the three
    <fill: ...> fields gives a card that passes --mode card."""

    def draft_run(self, target, ranges=None, model=None, previous=False, before=None, **fields):
        def apply(repo, out):
            if before:
                before(repo, out)
            card_run(target, "", ranges, model=model)(repo, out)
            if previous:
                earlier = out.parent / "earlier"
                earlier.mkdir()
                for name in ("model.json", "capacity.json"):
                    shutil.copy(out / name, earlier / name)
                os.utime(earlier / "capacity.json", (1_700_000_000, 1_700_000_000))
            with open(out / "capacity.json", "w") as stdout, contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(io.StringIO()):
                code = capacity_calc.main([str(out / "model.json"), "--format", "json",
                                           "--emit-card", str(out / "decision.draft.md")])
            self.assertEqual(code, 0)
            self.draft = (out / "decision.draft.md").read_text()
            (out / "decision.md").write_text(fill(self.draft, **fields))
        return self.check("docker_postgres", apply, mode="card")

    def test_change_draft_filled_passes(self):
        code, checks, _ = self.draft_run("100x", change="`app/db.py:6` `pool_size` from `10` to `25`",
                                         check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertTrue(self.draft.startswith("## Decision: change a setting\n"))
        self.assertIn(f"- **Why:** {POOL} breaks first at 1000 rps; the target is 2000 rps "
                      "(100x the user-provided baseline of 20 rps). `Dockerfile:6` sets", self.draft)
        self.assertIn("- **Cost:** unknown", self.draft)
        self.assertEqual(len(self.draft.splitlines()), 6)

    def test_keep_draft_needs_only_check_first(self):
        code, checks, _ = self.draft_run("10x", check=LIVE_CHECK)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: keep", self.draft)
        self.assertIn("- **Change:** none", self.draft)
        self.assertIn(f"- **Next limit after this:** {POOL} at 1000 rps", self.draft)
        self.assertEqual(self.draft.count("<fill"), 1)

    def test_measure_first_draft_gives_the_range(self):
        code, checks, _ = self.draft_run(50, HOLD, check=CHECK32, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: measure first", self.draft)
        self.assertIn(f"{POOL} breaks first at 500 rps to 2000 rps", self.draft)

    def test_failing_today_is_measure_first(self):
        def busy(m):
            m["baseline"]["load"] = 600  # above the 500 rps low end of the pool's range
        code, checks, _ = self.draft_run("10x", HOLD, model=busy, check=CHECK32, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: measure first", self.draft)
        self.assertIn("not a load test", self.draft)

    def test_assumed_limit_says_so_and_cites_no_file(self):
        def assumed(m):
            m["components"][0]["limit_basis"] = "assumed"
        code, checks, _ = self.draft_run("100x", model=assumed, change="`app/db.py:6` `pool_size` from `10` to `25`",
                                         check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("Its limit of 40 is assumed.", self.draft)
        self.assertNotIn("Dockerfile:6", self.draft)

    def test_users_wording_is_the_calculators(self):
        def users(m):
            m["baseline"]["users"] = {"active_users": 21600, "requests_per_user_per_day": 40, "peak_to_average": 2,
                                      "status": "user-provided", "source": "user: 21,600 people a day"}
        code, checks, _ = self.draft_run("100x", model=users, change="`app/db.py:6` `pool_size` from `10` to `25`",
                                         check=LIVE_CHECK, after=f"{POSTGRES} at about 1,400,000 active users, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("breaks first at about 1,100,000 active users; the target is 100x.", self.draft)

    def test_since_last_run_line_comes_from_compare_runs(self):
        code, checks, _ = self.draft_run("100x", previous=True, change="`app/db.py:6` `pool_size` from `10` to `25`",
                                         check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("- **Since last run:** no change in first failure, break point or cost.", self.draft)

    def test_an_unfilled_draft_fails_on_its_placeholders_only(self):
        code, checks, _ = self.draft_run("100x")
        self.assertEqual(code, 1)
        self.assertEqual(len(checks["failures"]), sum(1 for f in checks["failures"] if "placeholder" in f)
                         + sum(1 for f in checks["failures"] if "Change needs" in f or "Next limit after this" in f))
        self.assertEqual(sum("placeholder" in f for f in checks["failures"]), 3)

    def test_no_target_no_draft(self):
        import tempfile
        model = json.loads((support.FIXTURES / "docker_postgres" / "artifacts" / "model.json").read_text())
        model.pop("target", None)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "no target"):
            check_artifacts.card_draft(model, capacity_calc.analyze(model), Path(tmp))


# ---------------------------------------------------------------- a change that does not reach the target

SETTING = "`app/db.py:6` `pool_size` from `10` to `25`"
SHORT_CHANGE = card("change a setting", f"{POOL} breaks first at 1000 rps; the target is 2000 rps. {CITE}.",
                    SETTING, "unknown", check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps")


def with_next(target, text, steps, model=None):
    """card_run plus <out>/next.json: card 1's change as a one-step plan."""
    def apply(repo, out):
        card_run(target, text, model=model)(repo, out)
        (out / "next.json").write_text(json.dumps({"steps": steps}))
    return apply


RAISE_POOL = [{"title": "pool_size 25", "changes": {POOL_NAME: {"limit": 100}}, "monthly_cost_delta": 0}]


POOL_FROM_ENV = 'pool_size=int(os.getenv("POOL_SIZE", "10"))'
ENV_CHECK = ("the deployed POOL_SIZE, from the app container's environment, over the daily peak hour; a pool under "
             "80 connections fails at the target.")


def pool_from_env(repo, out):
    """The fixture's pool size read from the environment, with the code falling back to 10."""
    db = repo / "app/db.py"
    db.write_text(db.read_text().replace("pool_size=10", POOL_FROM_ENV))

    def cite(m):
        m["components"][0]["evidence"][1]["quote"] = POOL_FROM_ENV
    support.edit_json(out / "model.json", cite)


class EnvDefaultTests(CardCase):
    """A limit read from an environment lookup's fallback is the code's default, not the deployed value."""
    draft_run = DraftCardTests.draft_run

    def test_only_a_number_a_lookup_falls_back_to_counts(self):
        cases = {"workers ENV.fetch('WEB_CONCURRENCY') { 2 }.to_i": (2, ["WEB_CONCURRENCY"]),
                 "pool: <%= ENV[\"DB_POOL\"] || (if x then y else ENV['MAX_THREADS'] end) || 5 %>":
                     (5, ["DB_POOL", "MAX_THREADS"]),
                 POOL_FROM_ENV: (10, ["POOL_SIZE"]),
                 "max: Number(process.env.PG_MAX ?? 20)": (20, ["PG_MAX"]),
                 "--workers ${WEB_CONCURRENCY:-4}": (4, ["WEB_CONCURRENCY"]),
                 "'max' => env('DB_POOL', 25),": (25, ["DB_POOL"]),
                 "new Pool({ connectionString: process.env.DATABASE_URL, max: 16 })": (16, []),
                 "pool_size=10, max_overflow=0": (10, [])}
        for quote, (limit, names) in cases.items():
            with self.subTest(quote=quote):
                component = {"limit": limit, "evidence": [{"cite": "a:1", "quote": quote}]}
                self.assertEqual(check_artifacts.env_defaults(component), names)
        assumed = {"limit": 2, "limit_basis": "assumed", "evidence": [{"cite": "a:1", "quote": next(iter(cases))}]}
        self.assertEqual(check_artifacts.env_defaults(assumed), [])

    def test_the_draft_is_measure_first_and_names_the_variable(self):
        code, checks, _ = self.draft_run("100x", before=pool_from_env, check=ENV_CHECK,
                                         after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertTrue(self.draft.startswith("## Decision: measure first\n"), self.draft)
        self.assertIn("That is the code's default; the deployment's `POOL_SIZE` may set another", self.draft)
        self.assertIn("the deployed values of `POOL_SIZE`", self.draft)
        self.assertIn("a limit under 80 fails at the target", self.draft)

    def test_a_change_on_a_default_fails(self):
        why = f"{POOL} breaks first at 1000 rps; the target is 2000 rps. `app/db.py:6` sets `{POOL_FROM_ENV}`."
        text = card("change a setting", why, "`app/db.py:6` `pool_size` from `10` to `25`")

        def apply(repo, out):
            pool_from_env(repo, out)
            card_run("100x", text)(repo, out)
        code, checks, _ = self.check("docker_postgres", apply, mode="card")
        self.assertEqual(code, 1)
        self.assertTrue(any("rests on the code's defaults" in f and "POOL_SIZE" in f for f in checks["failures"]),
                        checks["failures"])

    def test_check_first_must_read_the_deployed_value(self):
        code, checks, _ = self.draft_run("100x", before=pool_from_env, check=LIVE_CHECK.replace(".", " over the daily peak hour.", 1),
                                         after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual(code, 1)
        self.assertIn("decision.md card 1 Check first must read the deployed value of POOL_SIZE: the limit of "
                      f"'{POOL_NAME}' is the code's default for it", checks["failures"])


class ShortfallTests(CardCase):
    """Card 1's change must reach the target, or the card must say it does not."""

    def test_next_limit_below_the_target_must_be_said(self):
        self.assert_card_fails(f"card 1 the change does not reach the target: '{POSTGRES}' still fails there "
                               "(breaks at 1250 rps)", "100x", SHORT_CHANGE)

    def test_saying_so_or_a_second_card_passes(self):
        for text in (SHORT_CHANGE.replace("at 1250 rps", "at 1250 rps, not enough for the target"),
                     SHORT_CHANGE.replace("at 1250 rps", "at 1250 rps, so this still fails at 2000 rps"),
                     SHORT_CHANGE + "\n" + FurtherCardTests.SECOND):
            with self.subTest(text=text[-80:]):
                code, checks, _ = self.run_card("100x", text)
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_next_json_shows_what_still_fails_even_when_the_card_hides_it(self):
        hidden = SHORT_CHANGE.replace(f"{POSTGRES} at 1250 rps", "none")
        code, checks, _ = self.check("docker_postgres", with_next("100x", hidden, RAISE_POOL), mode="card")
        self.assertEqual(code, 1)
        self.assertIn(f"'{POSTGRES}' still fails there (breaks at 1250 rps)", " ".join(checks["failures"]))

    def test_a_change_that_reaches_the_target_needs_no_note(self):
        # 60x is 1200 rps: the pool fails at 1000; once raised, Postgres is at 96% (warn) but holds.
        text = SHORT_CHANGE.replace("the target is 2000 rps", "the target is 1200 rps")
        code, checks, _ = self.check("docker_postgres", with_next(60, text, RAISE_POOL), mode="card")
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_keep_and_measure_first_are_not_judged(self):
        code, checks, _ = self.run_card("10x", KEEP)
        self.assertEqual((code, checks["failures"]), (0, []))


# ---------------------------------------------------------------- one endpoint driving the demand

def driven(m):
    """The pool's 40 ms is two endpoints: reads at 20 ms (90%) and POST /orders at 220 ms (10%), which then
    holds 55% of the pool's demand."""
    m["endpoints"] = [
        {"name": "GET /items", "share": 0.9, "components": {POOL_NAME: {"per_request": 1, "hold_ms": 20}}},
        {"name": "POST /orders", "share": 0.1, "components": {POOL_NAME: {"per_request": 1, "hold_ms": 220}}}]


class DriverTests(CardCase):
    def test_card_must_name_the_endpoint_that_drives_most_demand(self):
        text = SHORT_CHANGE.replace("at 1250 rps", "at 1250 rps, not enough for the target")
        self.assert_card_fails("card 1 'POST /orders' holds 55% of the demand on 'database connection pool'; name "
                               "it, and say whether cutting its demand", "100x", text, model=driven)
        named = text.replace("the target is 2000 rps.", "the target is 2000 rps. POST /orders holds 55% of it.")
        code, checks, _ = self.run_card("100x", named, model=driven)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_draft_names_the_driving_endpoint(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        driven(model)
        draft = check_artifacts.card_draft(model, capacity_calc.analyze(model))
        self.assertIn("the target is 2000 rps", draft)
        self.assertIn("POST /orders holds 55% of its demand.", draft)

    def test_without_endpoints_nothing_is_required(self):
        plain = SHORT_CHANGE.replace("at 1250 rps", "at 1250 rps, not enough for the target")
        code, checks, _ = self.run_card("100x", plain)
        self.assertEqual((code, checks["failures"]), (0, []))


# ---------------------------------------------------------------- change the code

CODE_CHANGE = card("change the code", f"{POOL} breaks first at 1000 rps; the target is 2000 rps. {CITE}.",
                   "`app/main.py:11` release the connection before building the response, not after",
                   "USD 0.00 per month", check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")


class ChangeTheCodeTests(CardCase):
    def test_a_code_change_with_its_place_and_what_changes_passes(self):
        code, checks, _ = self.run_card("100x", CODE_CHANGE)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertEqual(checks["computed"]["decision"]["cards"][0]["decision"], "change the code")

    def test_change_needs_a_real_place_and_a_description(self):
        for change, fragment in (("release the connection sooner", "Change needs the `path:line` of the code"),
                                 ("`app/main.py:11`", "Change must say what the code change does"),
                                 ("`app/nothing.py:3` move the call out", "does not resolve to a file")):
            with self.subTest(change=change):
                text = CODE_CHANGE.replace(
                    "`app/main.py:11` release the connection before building the response, not after", change)
                self.assert_card_fails(fragment, "100x", text)

    def test_not_a_decision_when_everything_holds(self):
        self.assert_card_fails("decision 'change the code' does not match capacity.json", "10x",
                               CODE_CHANGE.replace("the target is 2000 rps", "the target is 200 rps"))


# ---------------------------------------------------------------- cpu components

CPU_NAME, CPU = "app container CPU", "app server CPU"


def with_cpu(**fields):
    """The fixture model plus an app CPU quota of 1 vCPU at 1.5 ms of CPU per request (666.7 rps): it breaks
    before the pool's 1000 rps."""
    def change(m):
        m["components"].append({
            "name": CPU_NAME, "label": CPU, "type": "cpu", "limit": 1, "cpu_ms": 1.5, "limit_basis": "assumed",
            "limit_source": "assumed 1 vCPU per app container", "basis": "assumed",
            "verify_with": "container CPU seconds per request at peak", "ranges": {"cpu_ms": {"low": 1.5, "high": 3}},
            "evidence": [{"cite": "Dockerfile:6", "quote": "\"--workers\", \"4\""}], **fields})
    return change


def cpu_card(check):
    return card("add capacity", f"{CPU} breaks first at 333.3 rps to 666.7 rps; the target is 2000 rps. Its limit of 1 "
                "is assumed.", "a second app container with 1 vCPU", "unknown", check=check,
                after=f"{POOL} at 1000 rps, not enough for the target")


class CpuCardTests(CardCase):
    def test_assumed_cpu_time_needs_a_cpu_measurement_under_check_first(self):
        self.assert_card_fails("card 1 Check first must name the CPU measurement that replaces the assumed CPU time",
                               "100x", cpu_card(LIVE_CHECK), model=with_cpu())
        code, checks, _ = self.run_card("100x", cpu_card("container CPU seconds per request at peak, from cpu.stat. "
                                                         "Above 1.5 ms confirms it."), model=with_cpu())
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_draft_asks_for_the_cpu_measurement(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        with_cpu()(model)
        draft = check_artifacts.card_draft(model, capacity_calc.analyze(model))
        self.assertIn(f"{CPU} breaks first at 333.3 rps to 666.7 rps", draft)
        self.assertIn("<fill: the CPU measurement that replaces the assumed CPU time", draft)


class CheckCpuTests(unittest.TestCase):
    def model(self, **fields):
        model = support.artifact("docker_postgres", "model.json")
        with_cpu(**fields)(model)
        return model

    def test_a_clean_assumed_cpu_passes(self):
        self.assertEqual(check_artifacts.check_cpu(self.model(), None), [])

    def test_cpu_time_copied_from_a_hold_time_fails(self):
        failures = check_artifacts.check_cpu(self.model(cpu_ms=40, ranges={"cpu_ms": {"low": 20, "high": 80}}), None)
        self.assertEqual(len(failures), 1)
        self.assertIn(f"cpu_ms 40 is the hold time of '{POOL_NAME}'; CPU time is not wall time", failures[0])

    def test_missing_telemetry_needs_a_range_and_the_measurement(self):
        failures = check_artifacts.check_cpu(self.model(ranges={}, verify_with=""), None)
        self.assertEqual(failures, [f"model.json cpu component '{CPU_NAME}': CPU time is not measured, so it needs "
                                    "ranges.cpu_ms and verify_with (the CPU measurement that replaces the assumption)"])
        measured = self.model(basis="measured", cpu_source="ops/cpu.json", ranges={}, verify_with="")
        self.assertEqual(check_artifacts.check_cpu(measured, None), [])

    def test_a_verified_quota_needs_a_verified_deployment(self):
        model = self.model(quota_status="verified")
        self.assertIn("quota_status is verified but deployment.json does not show the live deployment verified",
                      check_artifacts.check_cpu(model, {"verified": {"status": "unverified"}})[0])
        self.assertEqual(check_artifacts.check_cpu(model, {"verified": {"status": "verified", "evidence": ["console"]}}),
                         [])

    def test_raising_a_cpu_limit_is_paid_capacity(self):
        self.assertIn("cpu", check_artifacts.PAID_TYPES)
        model = self.model()
        plan = {"steps": [{"title": "2 vCPU", "changes": {CPU_NAME: {"limit": 2}}, "monthly_cost_delta": 0}]}
        failures = check_artifacts.check_provided(model, plan, {"entries": []})
        self.assertTrue(any("without provided_by" in f for f in failures), failures)

    def test_full_checker_reports_cpu_failures(self):
        # model.json from the fixture plus a CPU component whose cpu_ms is the pool's 40 ms hold time
        bad = self.model(cpu_ms=40, ranges={"cpu_ms": {"low": 20, "high": 80}})
        self.assertTrue(any("CPU time is not wall time" in f for f in check_artifacts.check_cpu(bad, None)))


# ---------------------------------------------------------------- uncertainty that changes the action

# 35 to 400 ms: the pool breaks somewhere from 100 to 1143 rps, an 11x spread, but always first, always under the
# 2000 rps target, and always before Postgres (1250 rps): the action does not depend on where in the range it is.
WIDE_STABLE = {"hold_ms": {"low": 35, "high": 400}}
INSTRUMENTED = ("instrument the checkout with a timer around engine.connect() and read its mean from the app log over "
                "the daily peak hour. Below 32 ms the database connection limit fails first.")


class RobustnessTests(CardCase):
    def capacity(self, target, ranges, change=None):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = target
        model["components"][0]["ranges"] = ranges
        if change:
            change(model)
        return model, capacity_calc.analyze(model)

    def test_ranges_are_judged_without_the_sensitivity_flag(self):
        model, result = self.capacity(50, HOLD)
        self.assertNotIn("sensitivity", model)
        robust = result["robustness"]
        self.assertEqual((robust["first_failure_changes"], robust["action_changes"]), (True, True))
        self.assertEqual(robust["deciding_input"]["threshold"], 32.0)
        self.assertEqual(robust["cases"][0]["case"], "stated inputs")
        self.assertNotIn("robustness", capacity_calc.analyze(support.artifact("docker_postgres", "model.json")))

    def test_a_bottleneck_flip_forces_measure_first_and_the_draft_drafts_it(self):
        self.assert_card_fails("decision 'change a setting' does not hold across the assumed ranges", 50,
                               MEASURE.replace("measure first", "change a setting", 1).replace(
                                   "none until measured", SETTING), HOLD)
        model, result = self.capacity(50, HOLD)
        draft = check_artifacts.card_draft(model, result)
        self.assertTrue(draft.startswith("## Decision: measure first\n"))
        self.assertIn(f"The assumed hold_ms of {POOL} decides it: below 32 ms the action changes.", draft)
        self.assertIn("the threshold: below 32 ms changes the action>", draft)

    def test_an_intervention_flip_forces_measure_first(self):
        # POST /orders drives 55% of the pool: the stated fix is to cut its demand. With a 20 ms hold the database
        # connection limit fails first instead, and the fix becomes raising that limit.
        model, result = self.capacity(50, HOLD, driven)
        robust = result["robustness"]
        self.assertEqual(robust["cases"][0]["intervention"], "cut the demand of POST /orders")
        self.assertTrue(robust["intervention_changes"])
        text = MEASURE.replace("measure first", "change the code", 1).replace(
            "none until measured", "`app/main.py:11` release the connection before building the response, not after")
        text = text.replace("so the assumed", "POST /orders holds 55% of it, so the assumed")
        checks = self.assert_card_fails("does not hold across the assumed ranges", 50, text, HOLD, model=driven)
        self.assertIn("not cut the demand of POST /orders on 'database connection pool'", checks["failures"][0])

    def test_a_wide_range_that_leaves_the_action_unchanged_keeps_it(self):
        model, result = self.capacity("100x", WIDE_STABLE)
        robust = result["robustness"]
        self.assertEqual((robust["first_failure_changes"], robust["target_ready_changes"],
                          robust["intervention_changes"], robust["action_changes"]), (False, False, False, False))
        self.assertIsNone(robust["deciding_input"])
        draft = check_artifacts.card_draft(model, result)
        self.assertTrue(draft.startswith("## Decision: change a setting\n"))
        self.assertIn(f"{POOL} breaks first at 100 rps to 1143 rps", draft)
        text = CHANGE.replace("breaks first at 1000 rps", "breaks first at 100 rps to 1143 rps")
        code, checks, _ = self.run_card("100x", text, WIDE_STABLE)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_check_first_for_measure_first_names_metric_source_window_and_threshold(self):
        def without(old, new):
            return MEASURE.replace(CHECK32, new)
        for check, fragment in (
                ("mean pool checkout time per request from pg_stat_statements. Below 32 ms it changes.",
                 "Check first must give the observation window"),
                ("mean pool checkout time per request over the daily peak hour. Below 32 ms it changes.",
                 "Check first must say where to read the metric"),
                ("connections in use from pg_stat_activity over the daily peak hour. Below 32 of 40 it changes.",
                 "Check first must measure what decides it: hold_ms of 'database connection pool'"),
                ("mean pool checkout time per request from pg_stat_statements over the daily peak hour. Below 40 ms "
                 "it changes.", "Check first must state the threshold that flips the decision: below 32 ms of hold_ms")):
            with self.subTest(fragment=fragment):
                self.assert_card_fails(fragment, 50, without(CHECK32, check), HOLD)

    def test_missing_telemetry_requires_instrumentation(self):
        prometheus = ("mean pool checkout time per request from the Prometheus histogram over the daily peak hour. "
                      "Below 32 ms the database connection limit fails first.")
        self.assert_card_fails("Check first reads 'Prometheus', but the repository sends nothing there; say what to "
                               "instrument", 50, MEASURE.replace(CHECK32, prometheus), HOLD)
        code, checks, _ = self.run_card(50, MEASURE.replace(CHECK32, INSTRUMENTED), HOLD)
        self.assertEqual((code, checks["failures"]), (0, []))

        def instrumented(repo, out):
            (repo / "app" / "metrics.py").write_text("from prometheus_client import Histogram\n"
                                                     "CHECKOUT = Histogram('pool_checkout_seconds', 'checkout')\n")
            card_run(50, MEASURE.replace(CHECK32, prometheus), HOLD)(repo, out)
        code, checks, _ = self.check("docker_postgres", instrumented, mode="card")
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_a_compiled_model_with_ranges_is_still_judged(self):
        # Regression: re-analysing a model compiled from endpoints at a range end once read as a conflict with the
        # endpoints, and the checker skipped every card rule.
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = 50
        model["components"][0]["ranges"] = HOLD
        driven(model)
        normal = json.loads(json.dumps(model))
        capacity_calc.validate_model(normal)
        self.assertEqual(check_artifacts.target_rows(normal, "low")[POOL_NAME]["status"], "fail")

    def test_telemetry_is_found_in_the_repository(self):
        repo = support.FIXTURES / "docker_postgres" / "repo"
        self.assertEqual(check_artifacts.telemetry_in(repo), [])

    def test_card_limit_still_150_words(self):
        long = MEASURE.replace(CHECK32, INSTRUMENTED + " " + "Read it again each week. " * 20)
        self.assert_card_fails("words; at most 150", 50, long, HOLD, only=False)


# ---------------------------------------------------------------- a guessed load and no telemetry

GUESS = {"status": "assumed", "source": "scenario: launch day"}
GUESS_CHECK = ("instrument request count and duration per route in the app log, then read the peak over 7 days. "
               "At or above 5 rps today, the target can reach the pool limit.")


def guessed(m):
    """The shape a skilled model had in a run that drafted a change: ranges on the assumed hold time, an action
    that does not flip across them, and a baseline load that is itself a guess. Every assumed input carries a
    range, as a guessed load requires; uses per request are counted from the code, so their ends are equal."""
    m["baseline"].update(GUESS)
    m["components"][0]["ranges"] = {**HOLD_STABLE, "per_request": {"low": 1, "high": 1}}
    m["components"][1]["ranges"] = {"hold_ms": {"low": 35, "high": 40}, "per_request": {"low": 1, "high": 1}}


GUESS_CHANGE = CHANGE.replace("breaks first at 1000 rps", "breaks first at 500 rps to 1143 rps")
GUESS_MEASURE = card("measure first", f"{POOL} has a modeled limit of 500 rps to 1143 rps for the conditional "
                     f"100x scenario. Today's peak is unknown. {CITE}.", check=GUESS_CHECK, after="unknown")


class GuessedLoadTests(CardCase):
    def test_ranges_alone_do_not_flip_the_action(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        guessed(model)
        self.assertFalse(capacity_calc.analyze(model)["robustness"]["action_changes"])

    def test_a_concrete_decision_on_a_guessed_load_without_telemetry_fails(self):
        for decision, text in (("change a setting", GUESS_CHANGE),
                               ("add capacity", GUESS_CHANGE.replace("change a setting", "add capacity", 1).replace(
                                   "`app/db.py:6` `pool_size` from `10` to `25`", "a second app host")),
                               ("keep", KEEP.replace("at 1000 rps; the", "at 500 rps to 1143 rps; the"))):
            with self.subTest(decision=decision):
                self.assert_card_fails(f"card 1 decision '{decision}' rests on a guessed load: baseline.status is "
                                       "assumed", "100x" if decision != "keep"
                                       else "10x", text, model=guessed, only=False)

    def test_measure_first_with_instrumentation_passes(self):
        code, checks, _ = self.run_card("100x", GUESS_MEASURE, model=guessed)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_instrumentation_without_a_reading_leaves_traffic_unknown(self):
        def with_metrics(repo, out):
            (repo / "app" / "metrics.py").write_text("from prometheus_client import Counter\n"
                                                     "REQUESTS = Counter('requests_total', 'requests')\n")
            card_run("100x", GUESS_CHANGE, model=guessed)(repo, out)
        code, checks, _ = self.check("docker_postgres", with_metrics, mode="card")
        self.assertEqual(code, 1)
        self.assertTrue(any("rests on a guessed load" in f for f in checks["failures"]))

    def test_a_measured_load_is_unaffected(self):
        text = CHANGE.replace("breaks first at 1000 rps", "breaks first at 500 rps to 1143 rps")
        code, checks, _ = self.run_card("100x", text, HOLD_STABLE)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_draft_is_measure_first_and_asks_what_to_instrument(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        guessed(model)
        result = capacity_calc.analyze(model)
        repo = support.FIXTURES / "docker_postgres" / "repo"
        for where in (repo, None):
            with self.subTest(repo=where):
                draft = check_artifacts.card_draft(model, result, repo=where)
                self.assertTrue(draft.startswith("## Decision: measure first\n"))
                self.assertIn("Today's peak traffic is unknown.", draft)
                self.assertIn("instrument request count and duration per route", draft)
                self.assertIn("modeled limit of 500 rps to 1143 rps", draft)
                self.assertIn("Today's threshold is 5 rps", draft)
        model["baseline"].update(status="user-provided", source="user: 20 rps at peak")
        self.assertTrue(check_artifacts.card_draft(model, capacity_calc.analyze(model), repo=repo).startswith(
            "## Decision: change a setting\n"))

    def test_emit_card_keeps_an_import_from_becoming_a_traffic_measurement(self):
        import contextlib
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            shutil.copytree(support.FIXTURES / "docker_postgres" / "repo", repo)
            out = repo / ".scale-plan" / "20261119T090000Z"
            out.mkdir(parents=True)
            model = support.artifact("docker_postgres", "model.json")
            model["target"] = "100x"
            guessed(model)
            (out / "model.json").write_text(json.dumps(model))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                capacity_calc.main([str(out / "model.json"), "--format", "json", "--emit-card", str(out / "draft.md")])
            self.assertTrue((out / "draft.md").read_text().startswith("## Decision: measure first\n"))
            (repo / "app" / "metrics.py").write_text("import prometheus_client\n")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                capacity_calc.main([str(out / "model.json"), "--format", "json", "--emit-card", str(out / "draft.md")])
            self.assertTrue((out / "draft.md").read_text().startswith("## Decision: measure first\n"))


class GuessedRangeTests(unittest.TestCase):
    """On a guessed load every assumed input carries a range, as in the model that drafted a change in run 2:
    ranged hold times but per_request with none."""

    def model(self, change=None):
        model = support.artifact("docker_postgres", "model.json")
        model["baseline"].update(GUESS)
        for c in model["components"]:
            c["ranges"] = {"hold_ms": {"low": 30, "high": 60}}  # hold times ranged; per_request left bare
        if change:
            change(model)
        return model

    def failures(self, model, repo=support.FIXTURES / "docker_postgres" / "repo"):
        return check_artifacts.check_guessed_ranges(model, repo, None)

    def test_an_assumed_input_without_a_range_fails(self):
        failures = self.failures(self.model())
        self.assertEqual(len(failures), 2)
        self.assertIn(f"component '{POOL_NAME}': per_request is assumed with no low and high", failures[0])

    def test_every_input_ranged_passes_and_a_counted_value_may_be_certain(self):
        def ranged(m):
            for c in m["components"]:
                c["ranges"]["per_request"] = {"low": 1, "high": 1}
        self.assertEqual(self.failures(self.model(ranged)), [])

    def test_a_guessed_time_with_equal_ends_fails(self):
        def flat(m):
            for c in m["components"]:
                c["ranges"] = {"hold_ms": {"low": 40, "high": 40}, "per_request": {"low": 1, "high": 1}}
        failures = self.failures(self.model(flat))
        self.assertEqual(len(failures), 2)
        self.assertIn("the range of hold_ms has equal ends, which is a single guessed value", failures[0])

    def test_user_provided_loads_are_exempt_but_instrumentation_does_not_exempt_a_guess(self):
        measured = self.model(lambda m: m["baseline"].update(status="user-provided", source="user: 20 rps"))
        self.assertEqual(self.failures(measured), [])
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "metrics.py").write_text("import prometheus_client\n")
            self.assertEqual(self.failures(self.model(), Path(tmp)), self.failures(self.model()))


class GuessedRangeCheckerTests(CardCase):
    def test_the_full_checker_reports_it(self):
        def bare(m):
            guessed(m)
            for c in m["components"]:
                c["ranges"].pop("per_request")
        checks = self.assert_card_fails("per_request is assumed with no low and high", "100x", GUESS_MEASURE,
                                        model=bare, only=False)
        self.assertEqual(sum("no low and high" in f for f in checks["failures"]), 2)



# ---------------------------------------------------------------- a measured mix with one driving endpoint

# The shape of a model that drafted measure first although every input was measured: per-route pool checkout
# times read from a metrics export, a new mix at today's peak (target 1x), and the report route holding 91% of the
# pool's demand. The pool (16 connections) breaks at 268.5 rps, below the 300 rps the decision is for.
MIX_POOL = "database connection pool"
MIX_DB = "module.exports = new Pool({ connectionString: process.env.DATABASE_URL, max: 16 });"
MIX_REPORT = 'app.get("/reports/sales", async (req, res) => {'


def mix_model(**baseline):
    return {
        "name": "store api", "target": "1x",
        "baseline": {"load": 300, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                     "status": "measured", "source": "ops/route-metrics.json peak; mix from the request", **baseline},
        "components": [
            {"name": "pg pool", "label": MIX_POOL, "type": "concurrency", "limit": 16, "basis": "measured",
             "verify_with": "pool checkout time per route", "evidence": [{"cite": "src/db.js:4", "quote": MIX_DB}]},
            {"name": "postgres max_connections", "label": "database connection limit", "type": "concurrency",
             "per_request": 1, "hold_ms": 59.6, "limit": 100, "basis": "measured",
             "verify_with": "pool checkout time", "evidence": [{"cite": "src/db.js:4", "quote": MIX_DB}]}],
        "endpoints": [{"name": "GET /orders/:id", "share": 0.7, "components": {"pg pool": {"hold_ms": 8}}},
                      {"name": "GET /reports/sales", "share": 0.3, "components": {"pg pool": {"hold_ms": 180}}}]}


MIX_CODE = card("change the code", f"{MIX_POOL} breaks first at 268.5 rps; the target is 300 rps. GET /reports/sales "
                "holds 91% of its demand. `src/db.js:4` sets `process.env.DATABASE_URL, max: 16`.",
                "`src/server.js:3` serve the sales report from a daily rollup table instead of scanning every order",
                "USD 0.00 per month", check="mean pool checkout time of GET /reports/sales from ops/route-metrics.json "
                "over the daily peak hour. Below 60 ms the pool holds at 300 rps.",
                after="database connection limit at 1678 rps")


class MeasuredMixTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "db.js").write_text('const { Pool } = require("pg");\n\n// one process\n' + MIX_DB + "\n")
        (self.repo / "src" / "server.js").write_text('const pool = require("./db");\nconst app = require("express")();\n'
                                                     + MIX_REPORT + "\n  res.json(await pool.query(\"SELECT 1\"));\n});\n")

    def metrics(self):
        (self.repo / "ops").mkdir()
        (self.repo / "ops" / "route-metrics.json").write_text(json.dumps(
            {"peak_requests_per_second": 300, "routes": {"GET /reports/sales": {"pool_checkout_ms_mean": 180}}}))

    def draft(self, model):
        return check_artifacts.card_draft(model, capacity_calc.analyze(model), repo=self.repo)

    def test_the_measured_mix_drafts_change_the_code(self):
        model = mix_model()
        result = capacity_calc.analyze(model)
        self.assertEqual((result["first_failure"]["component"], round(result["first_failure"]["break_load"], 1)),
                         ("pg pool", 268.5))
        self.assertIsNone(result.get("robustness"))  # measured inputs carry no ranges, so nothing can flip
        draft = self.draft(model)
        self.assertTrue(draft.startswith("## Decision: change the code\n"), draft)
        self.assertIn("GET /reports/sales holds 91% of its demand.", draft)
        self.assertIn("<fill: `path:line` of the code behind GET /reports/sales", draft)

    def test_a_filled_code_change_passes_and_measure_first_is_not_forced(self):
        model = mix_model()
        fresh = [capacity_calc.analyze(json.loads(json.dumps(model)))]
        failures, _ = check_artifacts.check_card(self.repo, self.repo / ".scale-plan", model, MIX_CODE, fresh, False)
        self.assertEqual(failures, [])
        setting = MIX_CODE.replace("change the code", "change a setting", 1)
        failures, _ = check_artifacts.check_card(self.repo, self.repo / ".scale-plan", model, setting, fresh, False)
        self.assertFalse(any("today's load" in f for f in failures), failures)

    def test_an_assumed_first_failure_below_todays_load_still_measures_first(self):
        model = mix_model()
        model["components"][0].update(basis="assumed", ranges={})
        self.assertTrue(self.draft(model).startswith("## Decision: measure first\n"))
        fresh = [capacity_calc.analyze(json.loads(json.dumps(model)))]
        failures, _ = check_artifacts.check_card(self.repo, self.repo / ".scale-plan", model, MIX_CODE, fresh, False)
        self.assertTrue(any("at or below today's load" in f for f in failures), failures)

    def test_measured_inputs_cannot_carry_ranges(self):
        model = mix_model()
        model["components"][1]["ranges"] = {"hold_ms": {"low": 30, "high": 120}}
        with self.assertRaisesRegex(ValueError, "ranges needs basis"):
            capacity_calc.analyze(model)

    def test_measured_export_replaces_the_assumed_load_before_modeling(self):
        model = mix_model(load=100, status="assumed", source="scenario: 100 rps")
        self.assertTrue(self.draft(model).startswith("## Decision: measure first\n"))
        self.metrics()
        self.assertTrue(self.draft(model).startswith("## Decision: measure first\n"))
        path = "ops/route-metrics.json"
        peak = json.loads((self.repo / path).read_text())["peak_requests_per_second"]
        model["baseline"].update(load=peak, status="measured", source=path)
        self.assertTrue(self.draft(model).startswith("## Decision: change the code\n"))
        self.assertIn("the target is 300 rps", self.draft(model))

    def test_without_a_driving_endpoint_the_draft_raises_the_limit(self):
        model = mix_model()
        model["endpoints"] = [  # demand per request: 4.8 + 5.4 + 1.0 ms, so no route holds half of it
            {"name": "GET /orders/:id", "share": 0.6, "components": {"pg pool": {"hold_ms": 8}}},
            {"name": "GET /reports/sales", "share": 0.3, "components": {"pg pool": {"hold_ms": 18}}},
            {"name": "GET /health", "share": 0.1, "components": {"pg pool": {"hold_ms": 10}}}]
        model["baseline"]["load"] = 1500  # the pool breaks at 1428.6 rps
        draft = self.draft(model)
        self.assertTrue(draft.startswith("## Decision: change a setting\n"), draft)
