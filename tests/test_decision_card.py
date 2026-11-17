"""check_artifacts --mode card on the docker fixture: a keep, a change and a measure-first decision.

The fixture: 20 rps today. The app DB connection pool (40 connections, held 40 ms) breaks at 1000 rps and
Postgres max_connections (50) at 1250 rps. The target decides which decision the calculator supports.
"""
import contextlib
import io
import json
import os
import shutil
import unittest
from pathlib import Path

import support
import capacity_calc
import check_artifacts
from test_check_artifacts import ArtifactCase

POOL_NAME, POSTGRES_NAME = "app DB connection pool", "Postgres max_connections"  # as model.json names them
POOL, POSTGRES = "database connection pool", "database connection limit"  # their labels: what a card calls them
CITE = "`app/db.py:6` sets `pool_size=10, max_overflow=0`"
CHECK = ("mean time a request holds a connection, from a load test of GET /items. "
         "Above 80 ms this is not enough.")


def card(decision, why, change="none", cost="unknown", check=CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target", since=None):
    lines = [f"## Decision: {decision}", "", f"- **Why:** {why}", f"- **Change:** {change}", f"- **Cost:** {cost}",
             f"- **Check first:** {check}", f"- **Next limit after this:** {after}"]
    return "\n".join(lines + ([f"- **Since last run:** {since}"] if since else [])) + "\n"


# Target 100x (2000 rps): the pool is at 200% of its limit.
CHANGE = card("change a setting", f"{POOL} breaks first at 1000 rps; the target is 2000 rps. {CITE}.",
              "`app/db.py:6` `pool_size` from `10` to `25`", "USD 0.00 per month")
# Target 10x (200 rps): the pool is at 20%, Postgres at 16%.
KEEP = card("keep", f"{POOL} is the first limit, at 1000 rps; the target is 200 rps. {CITE}.",
            cost="USD 0.00 per month", check="peak requests per second from 24 hours of access logs. "
            "Above 700 rps reverses this.", after=f"{POOL} at 1000 rps")
# Target 50x (1000 rps) with the hold time assumed between 20 and 80 ms: the pool breaks at 500 to 2000 rps.
MEASURE = card("measure first", f"{POOL} breaks at 500 rps to 2000 rps, and the target is 1000 rps, so the assumed "
               f"40 ms hold time decides it. {CITE}.", "none until measured",
               check="mean pool checkout time under a load test of GET /items. Under 40 ms: keep. Over: raise pool_size.")
HOLD = {"hold_ms": {"low": 20, "high": 80}}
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
                checks = self.assert_card_fails("does not match capacity.json", 50, text, HOLD)
                if decision != "keep":  # keep fails on the level alone: the pool is at 100% at 1000 rps
                    self.assertIn("at the low end", checks["failures"][0])
        checks = self.assert_card_fails("decision 'add capacity' does not match capacity.json", 50,
                                        MEASURE.replace("measure first", "add capacity", 1).replace(
                                            "none until measured", "one more app host"), HOLD)
        self.assertIn("has an assumed input whose range spans the target: it fails at the low end and holds at the "
                      "high end; the decision is measure first", checks["failures"][0])

    def test_range_wholly_below_or_above_the_target_is_not_measure_first(self):
        ranged = CHANGE.replace("breaks first at 1000 rps", "breaks first at 500 rps to 2000 rps")
        code, checks, _ = self.run_card("100x", ranged, HOLD)  # at 2000 rps it fails even at the high end
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x",
                               MEASURE.replace("1000 rps", "2000 rps"), HOLD)
        code, checks, _ = self.run_card("10x", KEEP.replace("at 1000 rps; the", "at 500 rps to 2000 rps; the"), HOLD)
        self.assertEqual((code, checks["failures"]), (0, []))  # 200 rps: 40% of the limit at the low end

    def test_measure_first_is_allowed_when_the_load_itself_is_assumed(self):
        guess = lambda m: m["baseline"].update(status="assumed", source="scenario: launch day")  # noqa: E731
        text = card("measure first", f"{POOL} breaks first at 1000 rps; the target is 2000 rps, from an assumed "
                    f"20 rps today. {CITE}.", check="peak requests per second from 24 hours of access logs. "
                    "Under 10 rps today: keep.")
        code, checks, _ = self.run_card("100x", text, model=guess)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x", text)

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
        want = "card 1 Cost states an amount but this run has no verified price in prices.json; write 'unknown'"
        paid = CHANGE.replace("USD 0.00 per month", "USD 40.00 per month")
        self.assert_card_fails(want, "100x", paid)
        self.assert_card_fails("card 1 Cost must be a monthly amount or 'unknown'", "100x",
                               CHANGE.replace("USD 0.00 per month", "cheap"))
        for fine in ("unknown", "USD 0.00 per month", "Unknown: no price fetched"):
            code, checks, _ = self.run_card("100x", CHANGE.replace("USD 0.00 per month", fine))
            self.assertEqual((code, checks["failures"]), (0, []), fine)
        code, checks, _ = self.run_card("100x", paid, keep=("prices.json",))  # the fixture price verifies
        self.assertEqual((code, checks["failures"]), (0, []))
        stale = lambda repo, out: support.edit_json(out / "prices.json",  # noqa: E731
                                                    lambda p: p["entries"][0].update(unit_price=41.0))
        code, checks, _ = self.check("docker_postgres", lambda repo, out: (
            card_run("100x", paid, keep=("prices.json",))(repo, out), stale(repo, out)), mode="card")
        self.assertEqual(checks["failures"], [f"decision.md {want}"])

    def test_user_numbers_and_traffic_claims_follow_the_report_rules(self):
        self.assert_card_fails("decision.md:3 states a number of users ('50,000 users') but model.json has no "
                               "baseline.users", "100x", CHANGE.replace("the target is 2000 rps", "about 50,000 users"))
        self.assert_card_fails("decision.md:3 describes traffic as measured", "100x",
                               CHANGE.replace("the target is 2000 rps", "measured peak traffic is 20 rps"))


class FurtherCardTests(CardCase):
    SECOND = card("change a setting", f"{POSTGRES} breaks at 1250 rps, under the 2000 rps target. "
                  "`docker-compose.yml:12` sets `command: postgres -c max_connections=50`.",
                  "`docker-compose.yml:12` `max_connections` from `50` to `200`", "USD 0.00 per month",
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
    LINE = ("Since last run: first failure unchanged; break point unchanged; cost unknown -> USD 0.00 per month; "
            "no cited source line or model input changed.")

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
                            "`app/db.py:6` `pool_size` from `10` to `25`", "USD 0.00 per month", since=since)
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


class DraftCardTests(CardCase):
    """capacity_calc.py --emit-card: the parts the calculator decides are already right, so filling the three
    <fill: ...> fields gives a card that passes --mode card."""

    def draft_run(self, target, ranges=None, model=None, previous=False, **fields):
        def apply(repo, out):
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
        self.assertIn(f"- **Why:** {POOL} breaks first at 1000 rps; the target is 2000 rps. `Dockerfile:6` sets", self.draft)
        self.assertIn("- **Cost:** USD 0.00 per month", self.draft)
        self.assertEqual(len(self.draft.splitlines()), 6)

    def test_keep_draft_needs_only_check_first(self):
        code, checks, _ = self.draft_run("10x", check=LIVE_CHECK)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: keep", self.draft)
        self.assertIn("- **Change:** none", self.draft)
        self.assertIn(f"- **Next limit after this:** {POOL} at 1000 rps", self.draft)
        self.assertEqual(self.draft.count("<fill"), 1)

    def test_measure_first_draft_gives_the_range(self):
        code, checks, _ = self.draft_run(50, HOLD, check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: measure first", self.draft)
        self.assertIn(f"{POOL} breaks first at 500 rps to 2000 rps", self.draft)

    def test_failing_today_is_measure_first(self):
        def busy(m):
            m["baseline"]["load"] = 600  # above the 500 rps low end of the pool's range
        code, checks, _ = self.draft_run("10x", HOLD, model=busy, check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps, not enough for the target")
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
        self.assertIn("- **Since last run:** first failure unchanged; break point unchanged;", self.draft)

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
                    SETTING, "USD 0.00 per month", check=LIVE_CHECK, after=f"{POSTGRES} at 1250 rps")


def with_next(target, text, steps, model=None):
    """card_run plus <out>/next.json: card 1's change as a one-step plan."""
    def apply(repo, out):
        card_run(target, text, model=model)(repo, out)
        (out / "next.json").write_text(json.dumps({"steps": steps}))
    return apply


RAISE_POOL = [{"title": "pool_size 25", "changes": {POOL_NAME: {"limit": 100}}, "monthly_cost_delta": 0}]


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
        self.assertIn("the target is 2000 rps. POST /orders holds 55% of its demand.", draft)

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
