"""Decision-card validation against the Docker fixture and the normal CLI."""
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import support
import capacity_calc
import card_run as card_workflow
import check_artifacts
import decision_card
from test_check_artifacts import ArtifactCase

POOL_NAME, POSTGRES_NAME = "app DB connection pool", "Postgres max_connections"
POOL, POSTGRES = "database connection pool", "database connection limit"
CITE = {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"}
DB_CITE = {"cite": "docker-compose.yml:12", "quote": "command: postgres -c max_connections=250"}
SETTING = {"path": "app/db.py:6", "setting": "pool_size", "old": "10", "new": "25"}
DB_SETTING = {"path": "docker-compose.yml:12", "setting": "max_connections", "old": "250", "new": "300"}
HOLD = {"hold_ms": {"low": 20, "high": 80}}
HOLD_STABLE = {"hold_ms": {"low": 35, "high": 80}}


def measurement(what="mean connection hold time", source="database logs", window="daily peak hour",
                operator="above", value=80, unit="ms", **fields):
    return {"what": what, "source": source, "window": window, "threshold": {"operator": operator, "value": value,
            "unit": unit}, "method": "live", "input": "hold_ms", "instrument": None, "environment": [],
            "outcome": "recheck capacity", **fields}


CHECK = measurement()
CHECK32 = measurement(f"mean hold time for {POOL}", source="pg_stat_statements", value=32, operator="below",
                      component=POOL_NAME, outcome={"action": "change", "component": POSTGRES_NAME,
                                                    "label": POSTGRES, "intervention": "raise the limit"})
LIVE_CHECK = measurement("connections in use", "pg_stat_activity", value=35, unit="connections", input=None)


def following(name=POSTGRES_NAME, label=POSTGRES, point="1250 rps", shortfall=True, status="known"):
    return {"component": name, "label": label, "break_point": point, "shortfall": shortfall, "status": status}


UNKNOWN_NEXT = following(None, None, None, False, "unknown")
NONE_NEXT = following(None, None, None, False, "none")


def card(decision, *, component=POOL_NAME, label=POOL, break_point="1000 rps", context="the target is 2000 rps.",
         evidence=CITE, change=None, amount=None, check=CHECK, after=None, **extra):
    return copy.deepcopy({"decision": decision, "component": component, "label": label, "break_point": break_point,
                          "context": context, "conditional": False, "evidence": evidence, "change": change,
                          "cost": {"currency": "USD", "amount": amount}, "check_first": check,
                          "next_limit": following() if after is None else after, **extra})


CHANGE = card("change a setting", change=SETTING)
KEEP = card("keep", context="the target is 200 rps.", amount=0, check=LIVE_CHECK,
            after=following(POOL_NAME, POOL, "1000 rps", False))
MEASURE = card("measure first", break_point="500 rps to 2000 rps", context="the target is 1000 rps.", check=CHECK32)
CASES = {"keep": ("10x", None, KEEP), "change a setting": ("100x", None, CHANGE), "measure first": (50, HOLD, MEASURE)}


def document(cards):
    return {"cards": cards if isinstance(cards, list) else [cards]}


def write_card(out, cards):
    doc = document(cards)
    (out / "decision.json").write_text(json.dumps(doc))
    try:
        md = decision_card.render(doc)
    except (ValueError, KeyError, TypeError):
        md = ""  # invalid JSON shape cannot be rendered; the checker reports the field error
    (out / "decision.md").write_text(md)


def use_threaded_pool(repo, model):
    """General card tests need a reachable pool and a separate downstream break at 1250 rps."""
    fixture = support.FIXTURES / "threaded_postgres"
    shutil.copytree(fixture / "repo", repo, dirs_exist_ok=True)
    pool, db = json.loads((fixture / "card-model.json").read_text())["components"]
    current = model["components"][0]
    current["checkout_pool"] = pool["checkout_pool"]
    del current["checkout_pool"]["contention"]  # These tests use the configured caller bound.
    current["evidence"][0] = pool["evidence"][1]
    # Independent DB work in these scenarios consumes 200 connection-ms per request.
    model["components"][1].update(db, hold_ms=200)


def card_run(target, cards, ranges=None, keep=(), model=None):
    """Prepare decision.json and its rendering in a copy of the Docker fixture."""
    def apply(repo, out):
        for name in ("plan.json", "prices.json", "deployment.json", "infra-coverage.json", "architecture.md",
                     "REPORT.md"):
            if name not in keep:
                (out / name).unlink()
        if "prices.json" not in keep:
            shutil.rmtree(out / "pages")

        def edit(m):
            use_threaded_pool(repo, m)
            if target is not None:
                m["target"] = target
            if ranges:
                m["components"][0]["ranges"] = ranges
            if model:
                model(m)
        support.edit_json(out / "model.json", edit)
        support.refresh_capacity(out)
        write_card(out, cards)
    return apply


class CardCase(ArtifactCase):
    def run_card(self, target, cards, ranges=None, mode="card", **kwargs):
        return self.check("docker_postgres", card_run(target, cards, ranges, **kwargs), mode=mode)

    def assert_card_fails(self, fragment, target, cards, ranges=None, only=True, **kwargs):
        code, checks, _ = self.run_card(target, cards, ranges, **kwargs)
        self.assertEqual(code, 1, checks["failures"])
        self.assertTrue(any(fragment in f for f in checks["failures"]), f"{fragment!r} not in {checks['failures']}")
        if only:
            self.assertEqual(len(checks["failures"]), 1, checks["failures"])
        return checks


class DecisionTests(CardCase):
    def test_keep_change_and_measure_first_pass(self):
        for decision, (target, ranges, c) in CASES.items():
            with self.subTest(decision=decision):
                code, checks, out = self.run_card(target, c, ranges)
                self.assertEqual((code, checks["failures"]), (0, []))
                self.assertEqual((checks["status"], checks["mode"]), ("pass", "card"))
                (one,) = checks["computed"]["decision"]["cards"]
                self.assertEqual((one["decision"], one["component"]), (decision, POOL_NAME))
                self.assertLessEqual(one["words"], 150)
                self.assertEqual(checks["computed"]["plan"], {"skipped": "card mode"})
                self.assertEqual(checks["computed"]["coverage"]["status"], "not reviewed")
                self.assertFalse((out / "REPORT.md").exists())

    def test_keep_needs_every_component_under_the_warn_level(self):
        want = "decision 'keep' does not match capacity.json"
        for target in ("100x", 40):
            self.assert_card_fails(want, target, KEEP)
        self.assertEqual(self.run_card(30, KEEP)[0], 0)

    def test_change_is_not_supported_when_everything_holds(self):
        checks = self.assert_card_fails("decision 'change a setting' does not match capacity.json", "10x", CHANGE)
        self.assertIn("the decision is keep", checks["failures"][0])

    def test_range_that_spans_the_target_requires_measure_first(self):
        for action, change in (("keep", None), ("change a setting", SETTING), ("add capacity", {"description":"one more app host"})):
            self.assert_card_fails("does not hold across the assumed ranges", 50,
                                   {**MEASURE, "decision": action, "change": change}, HOLD)

    def test_range_wholly_below_or_above_the_target_is_not_measure_first(self):
        ranged = {**CHANGE, "break_point": "500 rps to 1143 rps"}
        self.assertEqual(self.run_card("100x", ranged, HOLD_STABLE)[0], 0)
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x",
                               {**MEASURE, "break_point": ranged["break_point"]}, HOLD_STABLE, only=False)
        self.assertEqual(self.run_card("10x", {**KEEP, "break_point": MEASURE["break_point"]}, HOLD)[0], 0)

    def test_measure_first_is_allowed_when_the_load_itself_is_assumed(self):
        def guess(m):
            m["baseline"].update(status="assumed", source="scenario: launch day")
            for c in m["components"]:
                c["ranges"] = {"hold_ms": {"low": c["hold_ms"] * 0.875, "high": c["hold_ms"] * 1.125}, "per_request": {"low": 1, "high": 1}}
        c = card("measure first", conditional=True, break_point="888.9 rps to 1143 rps",
                 check=measurement("peak request rate", "access logs", "24 hours", "at least", 8.889, "rps",
                                   input="load"), after=UNKNOWN_NEXT)
        self.assertEqual(self.run_card("100x", c, model=guess)[0], 0)
        self.assert_card_fails("decision 'measure first' does not match capacity.json", "100x",
                               {**c, "break_point": "1000 rps", "conditional": False})

    def test_decision_must_be_one_of_the_four(self):
        self.assert_card_fails("decision 'scale up' is not one of", "100x", {**CHANGE, "decision": "scale up"})
        self.assertTrue(decision_card.render(document(CHANGE)).startswith("## Decision: change a setting\n"))

    def test_card_needs_a_target(self):
        self.assert_card_fails("model.json has no target", None, CHANGE)


class EvidenceTests(CardCase):
    def test_break_point_must_be_the_calculators(self):
        for wrong in ("900 rps", "1,000 rps", "1000 requests per second", "50x"):
            # Even a matching number in the explanatory context is not evidence for a wrong break_point field.
            self.assert_card_fails("break point", "100x", {**CHANGE, "break_point": wrong,
                                   "context": "also considered 1000 rps"})
        for right in ("1000 rps", "1000 arrivals/s", "1000  RPS"):
            self.assertEqual(self.run_card("100x", {**CHANGE, "break_point": right})[0], 0)

    def test_range_needs_both_ends(self):
        for wrong in ("1000 rps", "500 rps or more", "500 to 2000 rps"):
            self.assert_card_fails("break point", 50, {**MEASURE, "break_point": wrong}, HOLD)

    def test_why_must_name_a_modelled_component(self):
        self.assert_card_fails("component", "100x", {**CHANGE, "component": "the database pool"})

    def test_first_card_is_about_the_first_failure(self):
        c = card("keep", component=POSTGRES_NAME, label=POSTGRES, break_point="1250 rps", evidence=DB_CITE)
        self.assert_card_fails("first card is about", "10x", c)

    def test_citation_quote_must_be_in_the_file(self):
        for evidence, reason in (({**CITE, "quote":"pool_size=20, max_overflow=0"}, "quote is not in the cited lines"),
                                 ({**CITE, "cite":"app/db.py:2"}, "quote is not in the cited lines"),
                                 ({**CITE, "cite":"app/db.py:60"}, "is outside lines"),
                                 ({**CITE, "cite":"app/pool.py:6"}, "does not resolve to a file"),
                                 ({**CITE, "quote":"pool"}, "at least 8")):
            self.assert_card_fails(reason, "10x", {**KEEP, "evidence":evidence})

    def test_citation_is_required_in_backticks(self):
        for evidence in ({}, {"cite":"app/db.py:6"}):
            self.assert_card_fails("citation", "10x", {**KEEP, "evidence":evidence})
        self.assertIn("`app/db.py:6`", decision_card.render(document(KEEP)))

    def test_quote_with_a_backtick_or_double_quotes(self):
        c = {**KEEP, "evidence":{"cite":"Dockerfile:6", "quote":'"--workers", "4"'}}
        self.assertEqual(self.run_card("10x", c)[0], 0)

    def test_old_value_must_be_on_the_cited_line(self):
        for fields, reason in (({"old":"20"}, "is not on"), ({"setting":"pool_max"}, "is not on"),
                               ({"path":"app/db.py:5"}, "is not on"), ({"old":"1"}, "is not on"),
                               ({"new":"10"}, "new value is the old value"), ({"path":"app/db.py:99"}, "outside lines"),
                               ({"old":None}, "Change needs")):
            self.assert_card_fails(reason, "100x", {**CHANGE, "change":{**SETTING, **fields}})

    def test_add_capacity_names_the_resource_and_keep_changes_nothing(self):
        add = {**CHANGE, "decision":"add capacity", "change":{"description":"an app host with four workers"}}
        self.assertEqual(self.run_card("100x", add)[0], 0)
        self.assert_card_fails("exact resource", "100x", {**add, "change":None})
        self.assert_card_fails("keep", "10x", {**KEEP, "change":SETTING})


class ShapeTests(CardCase):
    def test_word_limit(self):
        def with_words(count):
            words = sum(any(ch.isalnum() for ch in w) for w in decision_card.render(document(CHANGE)).split())
            return {**CHANGE, "context":CHANGE["context"] + " further" * (count - words)}
        code, checks, _ = self.run_card("100x", with_words(150))
        self.assertEqual((code, checks["computed"]["decision"]["cards"][0]["words"]), (0, 150))
        self.assert_card_fails("151 words; at most 150", "100x", with_words(151))

    def test_every_field_is_required(self):
        for field in ("component", "break_point", "change", "cost", "check_first", "next_limit"):
            with self.subTest(field=field):
                c = dict(CHANGE)
                del c[field]
                code, checks, _ = self.run_card("100x", c)
                self.assertEqual(code, 1, checks)

    def test_file_must_hold_cards_and_nothing_else(self):
        self.assert_card_fails("no card", "100x", [], only=False)
        def stale(repo, out):
            card_run("100x", CHANGE)(repo, out)
            with (out / "decision.md").open("a") as stream:
                stream.write("Here is my analysis.\n")
        code, checks, _ = self.check("docker_postgres", stale, mode="card")
        self.assertEqual(code, 1)
        self.assertTrue(any("decision.md" in f for f in checks["failures"]))

    def test_check_first_and_next_limit(self):
        self.assert_card_fails("check_first", "100x", {**CHANGE, "check_first":None}, only=False)
        self.assert_card_fails("Next limit", "100x", {**CHANGE, "next_limit":following("bogus","other","1000 rps")})
        for after in (NONE_NEXT, UNKNOWN_NEXT, following(POOL_NAME,POOL,"2500 rps",True)):
            self.assertEqual(self.run_card("100x", {**CHANGE, "next_limit":{**after,"shortfall":True}})[0], 0)

    def test_cost_is_unknown_without_a_verified_price(self):
        for value in (0,40):
            for keep in ((), ("prices.json",)):
                self.assert_card_fails("billing evidence", "100x", {**CHANGE,"cost":{"currency":"USD","amount":value}}, keep=keep)
        self.assert_card_fails("cost.amount must be a finite number", "100x", {**CHANGE,"cost":{"currency":"USD","amount":"cheap"}},only=False)

    def test_user_numbers_and_traffic_claims_follow_the_report_rules(self):
        for claim, reason in (("about 50,000 users","states a number of users"), ("measured peak traffic is 20 rps","describes traffic as measured")):
            self.assert_card_fails(reason, "100x", {**CHANGE, "context":claim})


class FurtherCardTests(CardCase):
    SECOND = card("change a setting", component=POSTGRES_NAME, label=POSTGRES, break_point="1250 rps", evidence=DB_CITE,
                  change=DB_SETTING, after=NONE_NEXT)

    def test_second_card_for_an_independent_decision(self):
        code, checks, _ = self.run_card("100x", [CHANGE,self.SECOND])
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertEqual([c["component"] for c in checks["computed"]["decision"]["cards"]], [POOL_NAME,POSTGRES_NAME])

    def test_each_further_card_is_checked_too(self):
        self.assert_card_fails("card 2 Why", "100x",[CHANGE,{**self.SECOND,"break_point":"1500 rps"}])
        self.assert_card_fails("old value","100x",[CHANGE,{**self.SECOND,"change":{**DB_SETTING,"old":"100"}}])

    def test_no_second_card_for_the_same_component_and_no_further_keep(self):
        self.assert_card_fails("again; further cards", "100x",[CHANGE,CHANGE])
        self.assert_card_fails("belongs on the first card", "100x",[CHANGE,{**self.SECOND,"decision":"keep","change":None}])

    def test_at_most_three_cards(self):
        checks = self.assert_card_fails("at most 3", "100x",[CHANGE]+[self.SECOND]*3,only=False)
        self.assertEqual(len(checks["computed"]["decision"]["cards"]), 3)


class ModeTests(CardCase):
    def test_card_mode_needs_the_card(self):
        for filename in ("decision.json","decision.md"):
            def no_card(repo, out):
                card_run("100x", CHANGE)(repo, out)
                (out / filename).unlink()
            code, checks, _ = self.check("docker_postgres", no_card, mode="card")
            self.assertEqual(code, 1)
            self.assertIn(filename, " ".join(checks["failures"]))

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
                write_card(out, text)
            return apply
        paid = card("add capacity", component=POSTGRES_NAME, label=POSTGRES, break_point="1250 rps",
                    evidence={"cite": "docker-compose.yml:12", "quote": "command: postgres -c max_connections=50"},
                    change={"description":"a larger Postgres host", "limit":300}, amount=40,
                    after=following(POOL_NAME, POOL, "1000 rps"))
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
            f"decision.json card 1 needs the line compare_runs.py prints for the previous run: '{self.LINE}'; "
            "set since_last_run to the text after 'Since last run: '"])
        self.assertEqual(checks["computed"]["decision"]["previous_run"], str(out.parent / "earlier"))

    def test_line_copied_from_compare_runs_passes(self):
        for since in (self.LINE.split(": ", 1)[1], self.LINE.split(": ", 1)[1].rstrip(".").upper()):
            with self.subTest(since=since):
                text = {**CHANGE, "since_last_run":since}
                code, checks, _ = self.check("docker_postgres", self.with_previous(text), mode="card")
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_a_line_that_is_not_the_comparison_fails(self):
        text = {**CHANGE, "since_last_run":"much better than before."}
        code, checks, _ = self.check("docker_postgres", self.with_previous(text), mode="card")
        self.assertIn("needs the line compare_runs.py prints", checks["failures"][0])

    def test_line_without_a_previous_run_fails(self):
        self.assert_card_fails("card 1 has a 'Since last run' line but there is no previous run next to this one",
                               "100x", {**CHANGE, "since_last_run":"no change."})
        code, checks, _ = self.run_card("100x", CHANGE)
        self.assertIsNone(checks["computed"]["decision"]["previous_run"])


def fill(c, *, change=None, check=None, after=None):
    res = dict(c)
    if change is not None:
        res["change"] = change
    if check is not None:
        res["check_first"] = check
    if after is not None:
        res["next_limit"] = after
    return res


def priced_card(c, amount):
    return {**c, "cost": {"amount": amount, "currency": "USD"}}


class CardCommands:
    """Run the installed card commands with the repository and artifacts in their normal locations."""

    def run_directory(self, fixture, model):
        repo, _ = support.workspace(self, fixture)
        out = repo / ".scale-plan" / "20261121T090000Z"
        out.mkdir(parents=True)
        (out / "model.json").write_text(json.dumps(model))
        return repo, out

    def begin_read(self, out):
        """Record the '1 read' stage start in run.json, as stage.py does, at the next whole second, so every file
        already written predates it."""
        start = datetime.fromtimestamp(int(time.time()) + 1, timezone.utc)
        (out / "run.json").write_text(json.dumps({"stages": [{"stage": "1 read",
                                                              "start": f"{start:%Y-%m-%dT%H:%M:%SZ}"}]}))

    def emit(self, out):
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "capacity_calc.py", out / "model.json",
                                 "--format", "json", "--emit-card", out / "decision.draft.json"],
                                cwd=out.parent.parent, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (out / "capacity.json").write_text(result.stdout)
        return json.loads((out / "decision.draft.json").read_text())["cards"][0]

    def check(self, repo, out, card, success=True):
        write_card(out, card)
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "check_artifacts.py",
                                 "--repo", repo, "--out", out, "--mode", "card"],
                                cwd=repo, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return json.loads((out / "checks.json").read_text())["failures"]


class PoolCallerTests(CardCommands, unittest.TestCase):
    def workflow(self, model, threaded=False, shared=False, worker_sample=None):
        repo, out = self.run_directory("docker_postgres", model)
        if worker_sample is not None:
            (repo / "worker-sample.json").write_text(json.dumps(worker_sample))
        if threaded:
            shutil.copytree(support.FIXTURES / "threaded_postgres/repo", repo, dirs_exist_ok=True)
        if shared:
            shutil.copytree(support.FIXTURES / "threaded_postgres/shared", repo, dirs_exist_ok=True)
        def run(action):
            return support.run_main(card_workflow.main, [action, "--repo", str(repo), "--out", str(out)])
        for action in ("start", "traffic", "draft"):
            code, stdout, stderr = run(action)
            self.assertEqual(code, 0, stdout + stderr)
        def mark_read(coverage):
            for entry in coverage["files"]:
                entry["read_status"] = "complete"
        support.edit_json(out / "infra-coverage.json", mark_read)
        draft = json.loads((out / "decision.draft.json").read_text())["cards"][0]
        return out, draft, run

    def test_crossing_sync_worker_threshold_needs_causal_evidence(self):
        for case, queue, db_wait, db_util in (("worker queue", 3, 0, 0.35),
                                               ("database queue", 0, 1.2, 1),
                                               ("unknown", None, None, None)):
            with self.subTest(case=case):
                model = json.loads((support.FIXTURES / "docker_postgres/card-model.json").read_text())
                worker = model["components"][0]
                worker.update(hold_ms=1.6, basis="measured")
                del worker["ranges"]
                sample = None
                if queue is not None:
                    sample = {"workers": 4, "rps": 2000, "mean_worker_ms": 1.6, "dispatch_queue_ms": queue,
                              "downstream_queue_ms": db_wait, "cpu_utilization": 0.4, "database_utilization": db_util}
                    worker["worker_dispatch"] = {"cite": "worker-sample.json:1", "quote": json.dumps(sample)}
                out, draft, run = self.workflow(model, worker_sample=sample)
                row = next(r for r in json.loads((out / "capacity.json").read_text())["target"]["components"]
                           if r["name"] == worker["name"])
                self.assertAlmostEqual(row["utilization"], 0.8)
                self.assertEqual(draft["check_first"]["outcome"], row["worker_check"]["outcome"])
                if case == "worker queue":
                    self.assertEqual(draft["change"]["new"], 5)
                    (out / "next.json").write_text(json.dumps({"steps": [{"title": "trial five workers",
                        "changes": {worker["name"]: {"limit": 5}}, "monthly_cost_delta": None, "cost_status": "unknown"}]}))
                else:
                    self.assertEqual(draft["decision"], "measure first")
                write_card(out, draft)
                code, stdout, stderr = run("finish")
                self.assertEqual(code, 0, stdout + stderr)
                rendered = (out / "decision.md").read_text()
                self.assertIn("80% of worker capacity", rendered)
                if case == "worker queue":
                    self.assertIn("test 5 workers", rendered)
                elif case == "database queue":
                    self.assertIn("database 100%", rendered)
                    self.assertIn("measure database wait events", rendered)
                else:
                    self.assertIn("pre-dispatch queue delay versus downstream wait", rendered)
                if case != "worker queue":
                    rejected = {**draft, "decision": "change a setting",
                                "change": {"path": "Dockerfile:6", "setting": "workers", "old": 4, "new": 5}}
                    write_card(out, rejected)
                    self.assertNotEqual(run("finish")[0], 0)
                    draft["check_first"]["outcome"] = "raise the worker count"
                    write_card(out, draft)
                    self.assertNotEqual(run("finish")[0], 0)

    def test_ranged_sync_demo_rejects_an_unconditional_threshold_action(self):
        model = json.loads((support.FIXTURES / "docker_postgres/card-model.json").read_text())
        out, card, run = self.workflow(model)
        check = card["check_first"]
        cases = json.loads((out / "capacity.json").read_text())["robustness"]["cases"]
        worker_cases = [row for row in cases if row["component"] == card["component"]]
        self.assertTrue(worker_cases)
        self.assertTrue(all(row["action"] == "measure first" for row in worker_cases))
        self.assertEqual(check["threshold"]["value"], 1.4)
        self.assertEqual(check["outcome"]["action"], "measure first")
        check.update(source="worker traces", window="the peak hour", outcome="increase workers")
        write_card(out, card)
        self.assertNotEqual(run("finish")[0], 0)
        failures = json.loads((out / "checks.json").read_text())["failures"]
        self.assertTrue(any("Check first outcome does not follow" in msg for msg in failures), failures)

    def test_whoami_partial_improvement_from_frozen_evidence(self):
        case = support.TESTS.parent / "calibration/whoami"
        output = subprocess.check_output([sys.executable, "-B", case / "observed_card.py"], text=True)
        self.assertEqual(output, (case / "observed-card.md").read_text())
        self.assertIn("59.15 rps before the change and 118.3 rps after", output)
        self.assertIn("Median last pass 40 → 160 rps", output)
        self.assertIn("Median first failure 80 → 200 rps", output)
        self.assertIn("3/3 doubled-CPU ramps stopped below 1,600 rps", output)
        self.assertIn("Action score **miss**", output)

    def test_sync_workers_reject_the_old_pool_increase(self):
        # Replay the original 40 ms model, first with the source trace, then as a legacy input.
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        sync = json.loads((support.FIXTURES / "docker_postgres/card-model.json").read_text())
        pool = next(c["checkout_pool"] for c in sync["components"] if "checkout_pool" in c)
        for facts in (pool, None, {**pool, "worker_class": "gevent"}, {**pool, "additional_per_worker": None}):
            with self.subTest(facts=facts):
                component = model["components"][0]
                if facts is None:
                    component.pop("checkout_pool", None)
                else:
                    component["checkout_pool"] = facts
                out, draft, run = self.workflow(model)
                self.assertEqual(draft["decision"], "measure first")
                self.assertIn("waiters per worker", draft["check_first"]["what"])
                if facts is pool:
                    self.assertIn("4 simultaneous", draft["pool_note"])
                write_card(out, draft)
                self.assertEqual(run("finish")[0], 0)
                write_card(out, CHANGE)
                (out / "next.json").write_text(json.dumps({"steps": RAISE_POOL}))
                code, stdout, stderr = run("finish")
                self.assertEqual(code, 1, stdout + stderr)
                self.assertIn("pool_size increase unsupported", stdout)

    def shared_model(self):
        fixture = support.FIXTURES / "threaded_postgres"
        model = json.loads((fixture / "card-model.json").read_text())
        model["components"][0]["checkout_pool"]["proposed_pool_size"] = 25
        peer = copy.deepcopy(model["components"][0])
        peer.update(name="reports", label="report connections", per_request=0, limit=160,
                    limit_factors=[4, 4, 10])
        peer["evidence"] += [
            {"cite": "compose.reports.yml:4", "quote": "--workers 4 --worker-class gthread --threads 50"},
            {"cite": "compose.reports.yml:6", "quote": "replicas: 4"},
            {"cite": "compose.reports.yml:8", "quote": "@db:5432/app?application_name=reports"}]
        topology = peer["checkout_pool"]
        del topology["contention"], topology["proposed_pool_size"]
        topology.update(replicas=4, peak_sessions={"cite": "peak-sessions.json:1",
                        "quote": (fixture / "shared/peak-sessions.json").read_text().strip()})
        model["components"].append(peer)
        return model

    def test_shared_peak_limits_web_pool_through_finish(self):
        out, draft, run = self.workflow(self.shared_model(), threaded=True, shared=True)
        budget = json.loads((out / "capacity.json").read_text())["database_budgets"][POOL_NAME]
        self.assertEqual((budget["available"], budget["pool_size_ceiling"]), (80, 20))
        self.assertEqual(draft["decision"], "change a setting")
        self.assertEqual(draft["change"]["new"], 20)
        self.assertIn("less 160 for reports at peak = 80 across 4 pools", draft["pool_note"])
        for size in (25, 20):
            write_card(out, fill(draft, change={**SETTING, "new": size}, check=LIVE_CHECK))
            (out / "next.json").write_text(json.dumps({"steps": [{"title": "adjust web pool",
                "changes": {POOL_NAME: {"limit": 4 * size}}, "monthly_cost_delta": None, "cost_status": "unknown"}]}))
            code, stdout, stderr = run("finish")
            self.assertEqual(code, int(size == 25), stdout + stderr)
            self.assertIn("at most 20" if size == 25 else "pool_size ceiling 20", stdout)
        self.assertIn("from `10` to `20`", (out / "decision.md").read_text())

    def test_current_sessions_do_not_underbudget_reporting_at_target(self):
        fixture = support.FIXTURES / "threaded_postgres/shared"
        def receipt(name):
            return {"cite": f"{name}:1", "quote": (fixture / name).read_text().strip()}

        for overlap, per_request, demand, ceiling in ((True, 2, 160, 20), (False, 2, 160, 20),
                                                      (True, 1.5, 120, 30)):
            with self.subTest(target_overlap=overlap, modeled_sessions=demand):
                model = self.shared_model()
                reports = model["components"][-1]
                reports["per_request"] = per_request  # target rps × checkouts per request × hold seconds
                pool = reports["checkout_pool"]
                pool["peak_sessions"] = receipt("reporting-current.json")
                if overlap:
                    pool["target_overlap"] = receipt("reporting-overlap.json")
                out, draft, run = self.workflow(model, threaded=True, shared=True)
                result = json.loads((out / "capacity.json").read_text())
                budget = result["database_budgets"][POOL_NAME]
                self.assertEqual(next(r["demand"] for r in result["target"]["components"]
                                      if r["name"] == "reports"), demand)
                self.assertEqual(budget["guaranteed_pool_size_ceiling"], ceiling)
                self.assertEqual(budget["peak_sessions"], {})
                if overlap:
                    self.assertEqual(budget["modeled_peak_sessions"], {"reports": demand})
                    self.assertEqual(budget["available"], 240 - demand)
                    size = min(25, ceiling)
                    self.assertEqual(draft["change"]["new"], size)
                    write_card(out, fill(draft, change={**SETTING, "new": size}, check=LIVE_CHECK))
                    (out / "next.json").write_text(json.dumps({"steps": [{**RAISE_POOL[0],
                        "changes": {POOL_NAME: {"limit": 4 * size}}}]}))
                else:
                    self.assertEqual(draft["decision"], "measure first")
                    check = draft["check_first"]
                    self.assertEqual(check["threshold"]["value"], 140)
                    self.assertIn("application_name", check["source"])
                    self.assertIn("2000 rps", check["window"])
                    write_card(out, draft)
                code, stdout, stderr = run("finish")
                self.assertEqual(code, 0, stdout + stderr)
                card = (out / "decision.md").read_text()
                self.assertIn("40 at 20 rps", card)
                self.assertIn(f"{demand} modeled", card)
                if ceiling >= 25:
                    self.assertIn("from `10` to `25`", card)
                    continue
                write_card(out, fill({**draft, "decision": "change a setting"},
                                     change=SETTING, check=LIVE_CHECK))
                (out / "next.json").write_text(json.dumps({"steps": RAISE_POOL}))
                code, stdout, stderr = run("finish")
                self.assertEqual(code, 1, stdout + stderr)
                self.assertIn("at most 20", stdout)

    def test_sibling_config_without_overlap_asks_for_peak_sessions(self):
        model = self.shared_model()
        del model["components"][-1]["checkout_pool"]["peak_sessions"]
        out, draft, run = self.workflow(model, threaded=True, shared=True)
        self.assertEqual(draft["decision"], "measure first")
        self.assertIn("sessions by client", draft["check_first"]["what"])
        self.assertIn("pg_stat_activity", draft["check_first"]["source"])
        self.assertEqual(draft["check_first"]["threshold"]["value"], 140)
        write_card(out, draft)
        code, stdout, stderr = run("finish")
        self.assertEqual(code, 0, stdout + stderr)

    def test_shared_budget_includes_overflow_and_replica_bound(self):
        model = self.shared_model()
        web, db, peer = model["components"]
        # Existing pool size 10 plus 2 overflow, four processes on up to two replicas.
        web["checkout_pool"]["max_overflow"] = 2
        web.update(limit=48, limit_factors=[4, 12, {"replicas": 1, "max_replicas": 2,
                    "cite": "web.yml:1", "quote": "maxReplicas: 2"}])
        budget = capacity_calc.analyze(model)["database_budgets"][POOL_NAME]
        self.assertEqual(budget["pool_size_ceiling"], 8)  # floor(80 / 8) - 2
        peer["limit_factors"] = [4, 10, {"replicas": 4, "max_replicas": 5,
                                         "cite": "reports.yml:1", "quote": "maxReplicas: 5"}]
        at_scale = capacity_calc.analyze(model)["database_budgets"][POOL_NAME]
        self.assertEqual(at_scale["unverified_client_maxima"], {"reports": 200})
        del peer["checkout_pool"]["peak_sessions"]
        peer["checkout_pool"].update(replicas=2, max_overflow=2)
        peer.update(limit=96, limit_factors=[4, 12, 2])
        budget = capacity_calc.analyze(model)["database_budgets"][POOL_NAME]
        self.assertEqual(budget["unverified_client_maxima"], {"reports": 96})

    def test_three_clients_budget_target_overlap_and_autoscaling_together(self):
        model = self.shared_model()
        reports = model["components"][-1]
        exports = copy.deepcopy(reports)
        exports.update(name="exports", limit=24, limit_factors=[2, 12, {
            "replicas": 1, "max_replicas": 3, "cite": "exports.yml:1", "quote": "maxReplicas: 3"}])
        del exports["checkout_pool"]["peak_sessions"]
        exports["checkout_pool"].update(workers=2, replicas=1, max_overflow=2)
        model["components"].append(exports)
        reports["per_request"] = 1.5
        pool = reports["checkout_pool"]
        for key, name in (("peak_sessions", "reporting-current.json"), ("target_overlap", "reporting-overlap.json")):
            receipt = support.FIXTURES / "threaded_postgres/shared" / name
            pool[key] = {"cite": f"{name}:1", "quote": receipt.read_text().strip()}
        budget = capacity_calc.analyze(model)["database_budgets"][POOL_NAME]
        self.assertEqual(budget["modeled_peak_sessions"], {"reports": 120})
        self.assertEqual(budget["unverified_client_maxima"], {"exports": 72})
        self.assertEqual(budget["guaranteed_pool_size_ceiling"], 12)  # (250 - 10 - 120 - 72) / 4
        del pool["target_overlap"]
        budget = capacity_calc.analyze(model)["database_budgets"][POOL_NAME]
        self.assertEqual(budget["guaranteed_pool_size_ceiling"], 2)  # reserve all 160 report slots

    def test_unmeasured_overlap_irrelevant_to_a_safe_proposal(self):
        model = self.shared_model()
        web, _, peer = model["components"]
        del peer["checkout_pool"]["peak_sessions"]
        web["checkout_pool"]["proposed_pool_size"] = 18
        _, draft, _ = self.workflow(model, threaded=True, shared=True)
        self.assertEqual((draft["decision"], draft["change"]["new"]), ("change a setting", 18))

    def test_separate_instance_leaves_web_recommendation_intact(self):
        model = self.shared_model()
        peer = model["components"][-1]["checkout_pool"]
        del peer["peak_sessions"]
        peer["downstream"] = "Reporting Postgres"
        model["components"][-1]["evidence"][-1] = {
            "cite": "compose.separate.yml:4", "quote": "@reports-db:5432/app?application_name=reports"}
        model["components"].append({**model["components"][1], "name": peer["downstream"],
                                    "evidence": [{"cite": "compose.separate.yml:7", "quote": "max_connections=250"}]})
        out, draft, run = self.workflow(model, threaded=True, shared=True)
        self.assertEqual(draft["decision"], "change a setting")
        write_card(out, fill(draft, change=SETTING, check=LIVE_CHECK))
        (out / "next.json").write_text(json.dumps({"steps": RAISE_POOL}))
        code, stdout, stderr = run("finish")
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("250 less 10 reserved = 240", stdout)

    def test_threaded_pool_increase_fits_callers_and_database(self):
        model = json.loads((support.FIXTURES / "threaded_postgres/card-model.json").read_text())
        out, draft, run = self.workflow(model, threaded=True)
        self.assertEqual(draft["decision"], "change a setting")
        self.assertIn("10 checked out, 40 waiting", draft["pool_note"])
        completed = fill(draft, change=SETTING, check=LIVE_CHECK)
        write_card(out, completed)
        (out / "next.json").write_text(json.dumps({"steps": RAISE_POOL}))
        code, stdout, stderr = run("finish")
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("database connection pool at 2500 rps", stdout)
        # A full-pool sample establishes demand even for a custom worker class.
        sampled = copy.deepcopy(model)
        pool, db = sampled["components"]
        pool["checkout_pool"].update(worker_class="custom", threads=None)
        sizing = check_artifacts.pool_sizing(pool, {db["name"]: db})
        self.assertEqual(sizing.max_pool_size, 50)
        # Without that observation, additional callers must be traced to this engine.
        topology = pool["checkout_pool"]
        del topology["contention"]
        topology.update(worker_class="sync", threads=1, additional_per_worker=24)
        with self.assertRaisesRegex(ValueError, "additional_evidence"):
            capacity_calc.validate_model(sampled)
        topology["additional_evidence"] = {"cite": "jobs.py:5", "quote": "ThreadPoolExecutor(max_workers=24)"}
        capacity_calc.validate_model(sampled)
        self.assertEqual(check_artifacts.pool_sizing(pool, {db["name"]: db}).max_pool_size, 25)
        # Overflow consumes the same caller and database slots as persistent connections.
        topology["max_overflow"] = 5
        pool["limit"] = 60
        self.assertEqual(check_artifacts.pool_sizing(pool, {db["name"]: db}).max_pool_size, 20)
        # Six maximum replicas leave 240 / (4 × 6) = 10 slots per pool.
        pool = model["components"][0]
        pool["limit_factors"] = [10, 4, {"replicas": 1, "max_replicas": 6,
                                        "cite": "deploy.yaml:1-2", "quote": "minReplicas: 1\nmaxReplicas: 6"}]
        (out.parent.parent / "deploy.yaml").write_text("minReplicas: 1\nmaxReplicas: 6\n")
        (out / "model.json").write_text(json.dumps(model))
        self.assertEqual(run("draft")[0], 0)
        support.edit_json(out / "next.json", lambda p: p["steps"][0]["changes"][POOL_NAME].update(
            limit_factors=[25, 4, pool["limit_factors"][2]]))
        code, stdout, stderr = run("finish")
        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("pool_size increase unsupported", stdout)


class RelativeTargetCommandTests(CardCommands, unittest.TestCase):
    """Exercise the installed card commands with the repository and artifacts in their normal locations."""

    def read_infra(self, repo, out):
        coverage = json.loads((out / "infra-coverage.json").read_text())
        for entry in coverage["files"]:
            (repo / entry["path"]).read_text()
            entry["read_status"] = "complete"
        (out / "infra-coverage.json").write_text(json.dumps(coverage))

    def test_proposal_and_threshold_guidance_survive_draft_and_finish(self):
        model = support.artifact("terraform_lambda", "model.json")
        answer = "Raising concurrency alone leaves the write limit unchanged."
        model.update(target="10x", proposal_answer=answer)
        model["baseline"].update(load=1, status="user-provided", source="Operator reports one request/s.")
        repo, out = self.run_directory("terraform_lambda", model)

        def run(action):
            return support.run_main(card_workflow.main, [action, "--repo", str(repo), "--out", str(out)])

        for action in ("start", "traffic", "draft"):
            status, stdout, stderr = run(action)
            self.assertEqual(status, 0, stdout + stderr)
            if action == "start":
                self.read_infra(repo, out)
        card = json.loads(stdout)["cards"][0]
        self.assertNotIn(answer, card["context"])
        self.assertNotIn("interpretation", card)
        card["context"] += " Assumes a steady workload."
        self.assertIsNone(card["check_first"]["threshold"])
        self.assertIn(decision_card.THRESHOLD_HINT, stderr)
        card["check_first"] = measurement("requests per second", "ingress logs", "busiest minute",
                                          "at least", 1.75, "rps", outcome="recheck database headroom")
        for bad in ("1.75 rps", 1.75, {"value": 1.75}, {"value": True, "unit": "rps", "operator": ">"}):
            broken = fill(card, check={**card["check_first"], "threshold": bad})
            (out / "decision.json").write_text(json.dumps(document(broken)))
            status, _, stderr = run("finish")
            self.assertEqual(status, 1)
            self.assertIn(decision_card.THRESHOLD_HINT, stderr)
        write_card(out, card)
        status, stdout, stderr = run("finish")
        self.assertEqual(status, 0, stdout + stderr)
        self.assertNotIn(answer, (out / "decision.md").read_text())
        self.assertEqual(json.loads((out / "model.json").read_text())["proposal_answer"], answer)
        card["interpretation"] = answer
        write_card(out, card)
        status, stdout, _ = run("finish")
        self.assertEqual(status, 1)
        self.assertIn("proposal_answer", stdout)

    def test_null_peak_round_trip_on_same_source(self):
        model = support.artifact("terraform_lambda", "model.json")
        model.update(target="10x", proposal_answer="More concurrency would leave the write ceiling in place.")
        model["baseline"].update(load=None, status="unknown", source=None)
        repo, out = self.run_directory("terraform_lambda", model)
        source = (repo / "infra/main.tf").read_bytes()

        def run(action):
            status, stdout, stderr = support.run_main(card_workflow.main, [action, "--repo", str(repo), "--out", str(out)])
            self.assertEqual(status, 0, stdout + stderr)

        def draft():
            run("start")
            self.read_infra(repo, out)
            run("traffic")
            (out / "model.json").write_text(json.dumps(model))
            run("draft")
            return json.loads((out / "decision.draft.json").read_text())["cards"][0]

        unknown = draft()
        run("finish")
        self.assertNotIn(model["proposal_answer"], (out / "decision.md").read_text())
        self.assertEqual(json.loads((out / "model.json").read_text())["proposal_answer"], model["proposal_answer"])
        result = json.loads((out / "capacity.json").read_text())
        self.assertIsNone(result["baseline"]["load"])
        self.assertIsNone(result["target"]["load"])
        self.assertIsNone(result["target_ready"])
        self.assertTrue(all(r["utilization"] is None for r in result["target"]["components"]))
        self.assertEqual(unknown["decision"], "measure first")
        self.assertEqual(unknown["break_point"], "25 rps")
        self.assertEqual(unknown["check_first"]["threshold"]["value"], 2.5)
        self.assertEqual(unknown["check_first"]["input"], "baseline.load")
        forged = copy.deepcopy(result)
        forged["target_ready"] = True
        self.assertTrue(check_artifacts.check_capacity(forged, [result]))

        out = out.with_name("20261121T091000Z")
        model["baseline"].update(load=1, status="user-provided", source="Test operator: 60 requests in the busiest minute.")
        known = draft()
        self.assertEqual(known["decision"], "keep")
        known["check_first"] = measurement("requests per second", "ingress logs", "the busiest minute in 7 days",
                                           "at least", 1.75, "rps", outcome="recheck database headroom")
        write_card(out, known)
        run("finish")
        result = json.loads((out / "capacity.json").read_text())
        self.assertEqual(result["target"]["load"], 10)
        self.assertTrue(result["target_ready"])
        self.assertAlmostEqual(max(r["utilization"] for r in result["target"]["components"]), 0.4)
        self.assertEqual((repo / "infra/main.tf").read_bytes(), source)

    def test_missing_resource_limit_keeps_breakpoint_unknown(self):
        model = {"baseline": {"status": "unknown", "load": None}, "target": "10x", "components": []}
        result = capacity_calc.analyze(model)
        self.assertIsNone(result["first_failure"]["break_load"])
        self.assertIsNone(result["target_ready"])
        card = check_artifacts.card_document(model, result)["cards"][0]
        self.assertEqual(card["decision"], "measure first")
        self.assertIsNone(card["check_first"]["threshold"])
        self.assertIn("breakpoint and target readiness are unknown", decision_card.render_card(card))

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
                self.assertEqual(draft["decision"], "measure first")
                fields = decision_card.render(document(draft))
                self.assertIn("25 rps", fields)
                self.assertIn("10x", fields)
                self.assertIn("conditional", fields)
                self.assertNotIn("the target is 20 rps", fields)
                self.assertIn("Today's threshold is 2.5 rps", fields)
                self.check(repo, out, draft)
                failures = self.check(repo, out, {**draft, "check_first": {**draft["check_first"], "threshold":{**draft["check_first"]["threshold"],"value":25}}}, success=False)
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
                why = decision_card.render(document(draft)).splitlines()[1]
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
                self.assertEqual(draft["decision"], "measure first")
                self.assertEqual(label, draft["label"])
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
        self.begin_read(out)
        draft = self.emit(out)
        self.assertEqual(draft["decision"], "keep")
        self.assertIn("400 rps (10x the measured baseline of 40 rps from items-api.csv", draft["context"])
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
        self.begin_read(out)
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
        self.begin_read(out)
        self.check(repo, out, fill(self.emit(out), check=LIVE_CHECK))

    def test_provisioned_write_capacity_uses_supplied_peak_and_unknown_cost(self):
        model = support.artifact("terraform_lambda", "model.json")
        model["target"] = "10x"
        model["baseline"].update(load=4, status="user-provided", source="user: peak of 4 rps")
        repo, out = self.run_directory("terraform_lambda", model)
        change = {"path":"infra/main.tf:25", "setting":"write_capacity", "old":"25", "new":"100"}
        draft = self.emit(out)
        self.assertEqual(draft["decision"], "change a setting")
        self.assertIn("40 rps", draft["context"])
        self.assertEqual(draft["cost"]["amount"], None)
        completed = fill(draft, change=change, check=measurement("table writes","service logs",value=25,unit="rps",operator="below",input=None),
                         after=UNKNOWN_NEXT)
        self.check(repo, out, completed)
        free = priced_card(completed, 0)
        self.check(repo, out, free, success=False)
        # A verified price without the link to this component's billed units cannot price the change.
        artifacts = support.FIXTURES / "terraform_lambda" / "artifacts"
        shutil.copy(artifacts / "plan.json", out / "next.json")
        shutil.copy(artifacts / "prices.json", out)
        shutil.copytree(artifacts / "pages", out / "pages")
        support.edit_json(out / "next.json", lambda p: p["steps"][0].pop("provided_by"))
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
        self.check(repo, out, completed)
        self.check(repo, out, priced_card(completed, 37.5), success=False)
        # A free price for something else (inbound transfer) does not make the 75 extra write units free.
        quote = "Inbound data transfer: USD 0.00 per GB."
        (out / "pages" / "transfer.txt").write_text(quote)
        transfer = {"id": "transfer-in", "sku": "data-transfer-in", "unit": "GB", "currency": "USD",
                    "region": "us-east-1", "unit_price": 0, "price_excerpt": quote,
                    "source_url": "https://cloud.example.com/transfer", "fetched_at": "2026-11-01T12:00:00Z",
                    "page_path": "transfer.txt", "page_sha256": hashlib.sha256(quote.encode()).hexdigest()}
        support.edit_json(out / "prices.json", lambda p: p["entries"].append(transfer))
        support.edit_json(out / "next.json", lambda p: p["steps"][0].update(price_refs=["transfer-in"]))
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
        self.check(repo, out, free, success=False)
        support.edit_json(out / "next.json", lambda p: p["steps"][0].update(
            provided_by={"units_per_host": 1, "count": 100, "existing_count": 25, "price_ref": "wcu-month"}))
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
        self.check(repo, out, free, success=False)
        shutil.copy(artifacts / "plan.json", out / "next.json")
        (out / "pages" / "table-pricing.html").write_text("pricing evidence no longer available")
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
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
                self.assertEqual(draft["decision"], "change a setting")
                self.assertEqual(draft["cost"]["amount"], 37.5)
                priced = fill(draft, change={"path":"infra/main.tf:25","setting":"write_capacity","old":"25","new":"100"},
                              check=measurement("table writes","service logs",value=25,unit="rps",operator="below",input=None), after=UNKNOWN_NEXT)
                self.check(repo, out, priced)
                forged = priced_card(priced, 9999)
                self.check(repo, out, forged, success=False)
                support.edit_json(path, lambda p: p["steps"][0].update(monthly_cost_delta=9999))
                self.assertEqual(self.emit(out)["cost"]["amount"], 37.5)
                for card in (priced, forged):
                    failures = self.check(repo, out, card, success=False)
                    self.assertTrue(any("9,999.00" in f and "37.50" in f for f in failures), failures)
                support.edit_json(path, lambda p: p["steps"][0].update(monthly_cost_delta=0))
                self.assertEqual(self.emit(out)["cost"]["amount"], 37.5)
                self.check(repo, out, priced_card(priced, 0), success=False)
                # Inconsistent counts cannot explain the configured increase from 25 to 100.
                plan = json.loads(path.read_text())
                plan["steps"][0]["provided_by"]["DynamoDB write capacity"]["existing_count"] = 50
                path.write_text(json.dumps(plan))
                self.assertEqual(self.emit(out)["cost"]["amount"], None)
                self.check(repo, out, priced_card(priced, None))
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
        use_threaded_pool(repo, model)
        (out / "model.json").write_text(json.dumps(model))
        step = support.artifact("docker_postgres", "plan.json")["steps"][1]
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        draft = self.emit(out)
        self.assertEqual(draft["decision"], "change a setting")
        self.assertEqual(draft["cost"]["amount"], 0)
        completed = fill(draft, change={**SETTING,"new":"50"}, check=LIVE_CHECK,
                         after=following())
        self.check(repo, out, completed)
        # The paid host covers 200 connections in total, or 50 per worker across four workers.
        larger = fill(completed, change={**SETTING, "new":"200"})
        failures = self.check(repo, out, larger, success=False)
        self.assertTrue(any("new limit next.json step 1 sets" in f for f in failures), failures)
        del step["provided_by"]
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
        self.check(repo, out, completed, success=False)

    def test_a_verified_zero_rate_covers_a_setting_change(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        repo, out = self.run_directory("docker_postgres", model)
        use_threaded_pool(repo, model)
        (out / "model.json").write_text(json.dumps(model))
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
        self.assertEqual(draft["cost"]["amount"], None)
        completed = fill(draft, change=SETTING, check=LIVE_CHECK,
                         after=following())
        self.check(repo, out, completed)
        self.check(repo, out, priced_card(completed, 0), success=False)
        step["provided_by"] = billed
        (out / "next.json").write_text(json.dumps({"steps": [step]}))
        draft = self.emit(out)
        self.assertEqual(draft["decision"], "change a setting")
        self.assertEqual(draft["cost"]["amount"], 0)
        completed = priced_card(completed, 0)
        self.check(repo, out, completed)
        page.write_text("Additional database pool connections have a monthly charge.")
        self.assertEqual(self.emit(out)["cost"]["amount"], None)
        self.check(repo, out, completed, success=False)


class MeasuredRoutesCommandTests(CardCommands, unittest.TestCase):
    """measured_routes: today's peak comes from ingest_metrics.py over a committed export, and each route's rate and
    connection hold time from a committed route breakdown. GET /catalog/search holds most of the pool's demand."""
    SEARCH = "GET /catalog/search"
    CODE_CHANGE = {"path": "app/routes.py:19", "endpoint": SEARCH, "description": "serve catalog search from a "
                   "precomputed product rating column instead of joining reviews per request"}
    HOLD_CHECK = measurement(f"mean connection hold time of {SEARCH}", "the route breakdown exported to "
                             "metrics/route_peak.json", "the daily peak hour", value=120, outcome="the code change "
                             "alone may not reach the target")

    def setUp(self):
        self.model = support.artifact("measured_routes", "model.json")
        self.repo, self.out = self.run_directory("measured_routes", self.model)
        self.begin_read(self.out)

    def assume_hold(self, low, high):
        """The same model with the connection hold times assumed, not measured, within low and high."""
        pool = self.model["components"][0]
        pool.update(basis="assumed", ranges={"hold_ms": {"low": low, "high": high}},
                    verify_with="mean connection hold time per route at the daily peak hour")
        pool["evidence"] = pool["evidence"][:1]
        self.model["inputs"] = [{"name": "per-route request rates", "status": "measured",
                                 "source": "metrics/route_peak.json"}]
        (self.out / "model.json").write_text(json.dumps(self.model))

    def test_the_baseline_is_the_peak_ingest_metrics_reads_from_the_export(self):
        result = subprocess.run([sys.executable, "-B", support.SCRIPTS / "ingest_metrics.py", "metrics/requests.csv",
                                 "--timestamp", "ts", "--count", "requests", "--bucket-seconds", "3600"],
                                cwd=self.repo, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)["baseline"], self.model["baseline"])

    def test_measured_holds_locate_demand_but_need_evidence_for_a_code_change(self):
        draft = self.emit(self.out)
        capacity = json.loads((self.out / "capacity.json").read_text())
        self.assertNotIn("robustness", capacity)  # nothing is assumed, so no range can move the answer
        self.assertEqual(capacity["first_failure"]["top_driver"]["endpoint"], self.SEARCH)
        self.assertEqual(draft["decision"], "measure first")
        self.assertEqual(draft["break_point"], "253.2 rps")
        self.assertIsNone(draft["change"])
        self.assertIn(f"{self.SEARCH} holds 91% of its demand", draft["context"])
        self.assertIn("10x the measured baseline of 50 rps from metrics/requests.csv:2-25", draft["context"])
        self.check(self.repo, self.out, draft)
        failures = self.check(self.repo, self.out, dict(draft, decision="change the code", change=self.CODE_CHANGE),
                              success=False)
        self.assertTrue(any("demand share alone" in f for f in failures), failures)
        self.model["components"][0]["avoidable_work"] = dict(
            endpoint=self.SEARCH, cite="app/routes.py:9-10", quote="LEFT JOIN reviews r ON r.product_id = p.id",
            description=self.CODE_CHANGE["description"])
        (self.out / "model.json").write_text(json.dumps(self.model))
        supported = self.emit(self.out)
        self.assertEqual(supported["decision"], "change the code")
        self.assertEqual(supported["change"]["endpoint"], self.SEARCH)
        self.check(self.repo, self.out, supported)

    def test_an_assumed_hold_whose_range_flips_the_action_stays_measure_first(self):
        self.assume_hold(20, 200)
        draft = self.emit(self.out)
        self.assertEqual(draft["decision"], "measure first")
        self.assertEqual(draft["check_first"]["input"], "hold_ms")
        self.assertEqual(draft["check_first"]["threshold"], {"operator": "below", "value": 28.0, "unit": "ms"})
        self.assertIn("below 28 ms the action changes", draft["context"])
        check = {**draft["check_first"], "source": "the route breakdown exported to metrics/route_peak.json",
                 "window": "the daily peak hour"}
        self.check(self.repo, self.out, fill(draft, check=check, after=UNKNOWN_NEXT))
        failures = self.check(self.repo, self.out, fill(draft, check=self.HOLD_CHECK, after=UNKNOWN_NEXT,
                                                        change=self.CODE_CHANGE) | {"decision": "change the code"},
                              success=False)
        self.assertTrue(any("does not hold across the assumed ranges" in f for f in failures), failures)

    def test_stable_failure_does_not_establish_removable_work(self):
        self.assume_hold(60, 200)
        self.assertEqual(self.emit(self.out)["decision"], "measure first")


class ManagedDatabaseCommandTests(CardCommands, unittest.TestCase):
    """rds_micro: 4 workers x pool 30 = 120 connections against db.t4g.micro's documented default of at most 112."""

    def test_the_card_names_the_database_connection_limit_first(self):
        model = support.artifact("rds_micro", "model.json")
        repo, out = self.run_directory("rds_micro", model)
        draft = self.emit(out)
        capacity = json.loads((out / "capacity.json").read_text())
        self.assertEqual(capacity["first_failure"]["component"], "RDS max_connections")
        self.assertEqual((draft["component"], draft["label"]), ("RDS max_connections", "database connection limit"))
        self.assertEqual(draft["evidence"], {"basis": "documented", "url": model["components"][1]["source_url"]})
        failures = self.check(repo, out, draft, success=False)  # the draft's change and check are still to fill
        self.assertEqual([f for f in failures if f.startswith("model.json")], [])


class ReplicaBoundCommandTests(CardCommands, unittest.TestCase):
    """k8s_hpa: a pool of 10 per pod on 2 to 6 replicas against Postgres max_connections 50. At 2 replicas the pool
    breaks first, but scaled out to 6 its 60 connections exceed the 50 every replica shares."""

    def test_the_card_names_the_shared_limit_not_the_replicated_pool(self):
        model = support.artifact("k8s_hpa", "model.json")
        repo, out = self.run_directory("k8s_hpa", model)
        draft = self.emit(out)
        capacity = json.loads((out / "capacity.json").read_text())
        self.assertEqual(capacity["first_failure"]["component"], "app db pool")
        self.assertEqual((draft["component"], draft["label"]), ("Postgres max_connections", "database connection limit"))
        failures = self.check(repo, out, draft, success=False)  # the change and check are still to fill
        self.assertEqual([f for f in failures if f.startswith("model.json")], [])
        pool = {**draft, "component": "app db pool", "label": "database connection pool", "break_point": "400 rps",
                "evidence": {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"}}
        failures = self.check(repo, out, pool, success=False)
        self.assertIn("decision.json card 1 is about 'app db pool', but its 10 per replica x 6 replicas = 60 exceeds "
                      "the 50 of 'Postgres max_connections', which every replica shares: make the card about "
                      "'Postgres max_connections', labelled 'database connection limit'", failures)

    def test_a_replica_bound_must_quote_its_count_and_multiply_into_the_limit(self):
        model = support.artifact("k8s_hpa", "model.json")
        bound = model["components"][0]["limit_factors"][1]
        self.assertEqual(capacity_calc.shared_limit(model["components"], "app db pool"), "Postgres max_connections")
        with self.assertRaisesRegex(ValueError, "multiply to 20, not the limit 30; set limit to 20"):
            capacity_calc.analyze({**model, "components": [{**model["components"][0], "limit": 30},
                                                           model["components"][1]]})
        with self.assertRaisesRegex(ValueError, "max_replicas must be at least replicas"):
            capacity_calc.analyze({**model, "components": [{**model["components"][0], "limit_factors": [
                10, {**bound, "max_replicas": 1}]}, model["components"][1]]})
        quiet = {**model["components"][0], "limit_factors": [10, {**bound, "quote": "maxReplicas: 6"}]}
        self.assertIn("replica bound 2 is not a number in its own quote", check_artifacts.limit_error(quiet))
        self.assertIsNone(check_artifacts.limit_error(model["components"][0]))


class UnreadInfrastructureCommandTests(CardCommands, unittest.TestCase):
    """A card run fails while an infrastructure file that sets a limit of a modelled component type is unread."""

    def test_the_card_fails_until_the_file_with_a_modelled_limit_is_read(self):
        model = support.artifact("terraform_lambda", "model.json")
        model["target"] = "10x"
        repo, out = self.run_directory("terraform_lambda", model)
        subprocess.run([sys.executable, "-B", support.SCRIPTS / "scan_repo.py", repo, "--out", out, "--bootstrap",
                        "--brief"], cwd=repo, check=True, capture_output=True)
        draft = self.emit(out)
        failures = self.check(repo, out, draft, success=False)
        self.assertEqual(failures, ["infra-coverage.json lists infra/main.tf unread, but infra/main.tf:18 sets "
                                    "reserved_concurrent_executions=50, a concurrency limit model.json has components "
                                    "for; read it, then set its read_status to complete"])
        coverage = json.loads((out / "infra-coverage.json").read_text())
        for entry in coverage["files"]:
            if entry["path"] == "infra/main.tf":
                entry["read_status"] = "complete"
        (out / "infra-coverage.json").write_text(json.dumps(coverage))
        self.check(repo, out, draft)
        checks = json.loads((out / "checks.json").read_text())
        self.assertEqual(checks["computed"]["coverage"]["warnings"],
                         ["infra/variables.tf is unread; it holds no setting for a modelled component type"])


class MeasuredSourceCommandTests(CardCommands, unittest.TestCase):
    """A measured input read from a repository file holds only when that file predates the analysis: committed and
    unchanged in a git work tree, otherwise modified before the '1 read' stage. Limit evidence is not restricted."""
    UNCOMMITTED = "An uncommitted file is not a measurement: make the input user-provided"

    def setUp(self):
        model = support.artifact("measured_routes", "model.json")
        self.repo, self.out = self.run_directory("measured_routes", model)
        self.card = self.emit(self.out)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                        *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, *paths):
        self.git("init", "-q")
        self.git("add", "--", *paths)
        self.git("commit", "-q", "--no-verify", "-m", "fixture")

    def test_a_committed_export_is_a_measurement(self):
        self.commit("app", "metrics", "requirements.txt")
        self.assertEqual(self.check(self.repo, self.out, self.card), [])

    def test_an_untracked_export_is_not(self):
        self.commit("metrics/route_peak.json")  # app/ stays untracked: its limit quote still counts
        failures = self.check(self.repo, self.out, self.card, success=False)
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("model.json baseline is measured from metrics/requests.csv, but it is not tracked by git",
                      failures[0])
        self.assertIn(self.UNCOMMITTED, failures[0])

    def test_a_tracked_export_changed_since_head_is_not(self):
        self.commit("app", "metrics", "requirements.txt")
        export = self.repo / "metrics" / "requests.csv"
        export.write_text(export.read_text().replace("shop-api,21600", "shop-api,21601"))  # the peak is unchanged
        failures = self.check(self.repo, self.out, self.card, success=False)
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("baseline is measured from metrics/requests.csv, but it differs from HEAD", failures[0])
        self.assertIn(self.UNCOMMITTED, failures[0])

    def test_outside_git_the_export_must_predate_the_read_stage(self):
        failures = self.check(self.repo, self.out, self.card, success=False)
        self.assertTrue(all("no '1 read' stage start" in f and self.UNCOMMITTED in f for f in failures), failures)
        self.assertEqual(len(failures), 2, failures)  # the baseline export and the route breakdown
        self.begin_read(self.out)
        self.check(self.repo, self.out, self.card)
        later = time.time() + 5
        os.utime(self.repo / "metrics" / "route_peak.json", (later, later))
        failures = self.check(self.repo, self.out, self.card, success=False)
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("input 'per-route request rates and connection hold times' is measured from "
                      "metrics/route_peak.json, but this is not a git work tree and the file was modified at", failures[0])

    def test_a_measured_cpu_source_and_spend_source_are_held_to_the_same_rule(self):
        model = {"baseline": {"status": "assumed"}, "components": [
            {"name": "api cpu", "type": "cpu", "basis": "measured", "cpu_source": "metrics/route_peak.json:2"},
            {"name": "api cpu guess", "type": "cpu", "basis": "assumed", "cpu_source": "metrics/requests.csv"}]}
        deployment = {"spend_status": "measured", "spend_source": "metrics/requests.csv"}
        failures = check_artifacts.check_measured_sources(self.repo, self.out, model, deployment)
        self.assertEqual([f.split(" is measured")[0] for f in failures],
                         ["model.json component 'api cpu' cpu_source", "deployment.json spend_source"])


class DraftCardTests(CardCase):
    """capacity_calc.py --emit-card: the parts the calculator decides are already right, so filling the three
    <fill: ...> fields gives a card that passes --mode card."""

    def draft_run(self, target, ranges=None, model=None, previous=False, before=None, **fields):
        def apply(repo, out):
            if before:
                before(repo, out)
            card_run(target, [], ranges, model=model)(repo, out)
            if previous:
                earlier = out.parent / "earlier"
                earlier.mkdir()
                for name in ("model.json", "capacity.json"):
                    shutil.copy(out / name, earlier / name)
                os.utime(earlier / "capacity.json", (1_700_000_000, 1_700_000_000))
            with open(out / "capacity.json", "w") as stdout, contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(io.StringIO()):
                code = capacity_calc.main([str(out / "model.json"), "--format", "json",
                                           "--emit-card", str(out / "decision.draft.json")])
            self.assertEqual(code, 0)
            self.json_card = json.loads((out / "decision.draft.json").read_text())["cards"][0]
            self.draft = decision_card.render(document(self.json_card))
            write_card(out, fill(self.json_card, **fields))
        return self.check("docker_postgres", apply, mode="card")

    def test_change_draft_filled_passes(self):
        code, checks, _ = self.draft_run("100x", change=SETTING,
                                         check=LIVE_CHECK, after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertTrue(self.draft.startswith("## Decision: change a setting\n"))
        self.assertIn(f"- **Why:** {POOL} breaks first at 1000 rps; the target is 2000 rps "
                      "(100x the user-provided baseline of 20 rps).", self.draft)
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
        code, checks, _ = self.draft_run(50, HOLD, check=CHECK32, after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: measure first", self.draft)
        self.assertIn(f"{POOL} breaks first at 500 rps to 2000 rps", self.draft)

    def test_failing_today_is_measure_first(self):
        def busy(m):
            m["baseline"]["load"] = 600  # above the 500 rps low end of the pool's range
        code, checks, _ = self.draft_run("10x", HOLD, model=busy, check=CHECK32, after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("## Decision: measure first", self.draft)
        self.assertIn("not a load test", self.draft)

    def test_assumed_limit_says_so_and_cites_no_file(self):
        def assumed(m):
            m["components"][0]["limit_basis"] = "assumed"
        code, checks, _ = self.draft_run("100x", model=assumed, change={"description":"a second app host"},
                                         check=LIVE_CHECK, after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("Its limit of 40 is assumed.", self.draft)
        self.assertNotIn("Dockerfile:6", self.draft)

    def test_users_wording_is_the_calculators(self):
        def users(m):
            m["baseline"]["users"] = {"active_users": 21600, "requests_per_user_per_day": 40, "peak_to_average": 2,
                                      "status": "user-provided", "source": "user: 21,600 people a day"}
        code, checks, _ = self.draft_run("100x", model=users, change=SETTING,
                                         check=LIVE_CHECK, after=following(point="about 1,400,000 active users"))
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("breaks first at about 1,100,000 active users; the target is 100x.", self.draft)

    def test_since_last_run_line_comes_from_compare_runs(self):
        code, checks, _ = self.draft_run("100x", previous=True, change=SETTING,
                                         check=LIVE_CHECK, after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertIn("- **Since last run:** no change in first failure, break point or cost.", self.draft)

    def test_an_unfilled_draft_fails_on_its_placeholders_only(self):
        code, checks, _ = self.draft_run("100x")
        self.assertEqual(code, 1)
        failures = checks["failures"]
        for field in ("Change", "Check first", "Next limit after this"):
            self.assertTrue(any(field in message for message in failures), failures)
        self.assertTrue(all(any(field in message for field in ("Change", "Check first", "Next limit after this"))
                            for message in failures), failures)
        self.assertEqual(self.draft.count("<fill:"), 3)

    def test_no_target_no_draft(self):
        import tempfile
        model = json.loads((support.FIXTURES / "docker_postgres" / "artifacts" / "model.json").read_text())
        model.pop("target", None)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "no target"):
            check_artifacts.card_draft(model, capacity_calc.analyze(model), Path(tmp))


# ---------------------------------------------------------------- a change that does not reach the target

SHORT_CHANGE = {**CHANGE, "next_limit":following(shortfall=False), "check_first":LIVE_CHECK}


def with_next(target, text, steps, model=None):
    """card_run plus <out>/next.json: card 1's change as a one-step plan."""
    def apply(repo, out):
        card_run(target, text, model=model)(repo, out)
        (out / "next.json").write_text(json.dumps({"steps": steps}))
    return apply


RAISE_POOL = [{"title": "pool_size 25", "changes": {POOL_NAME: {"limit": 100}}, "monthly_cost_delta": 0}]


POOL_FROM_ENV = 'pool_size=int(os.getenv("POOL_SIZE", "10"))'
ENV_CHECK = measurement("deployed POOL_SIZE","app container environment",value=80,unit="connections",
                        operator="below",input=None,environment=["POOL_SIZE"])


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
                                         after=following())
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertTrue(self.draft.startswith("## Decision: measure first\n"), self.draft)
        self.assertIn("That is the code's default; the deployment's `POOL_SIZE` may set another", self.draft)
        self.assertIn("the deployed values of `POOL_SIZE`", self.draft)
        self.assertIn("a limit under 80 fails at the target", self.draft)

    def test_a_change_on_a_default_fails(self):
        text = {**CHANGE, "evidence":{**CITE,"quote":POOL_FROM_ENV}}

        def apply(repo, out):
            pool_from_env(repo, out)
            card_run("100x", text)(repo, out)
        code, checks, _ = self.check("docker_postgres", apply, mode="card")
        self.assertEqual(code, 1)
        self.assertTrue(any("rests on the code's defaults" in f and "POOL_SIZE" in f for f in checks["failures"]),
                        checks["failures"])

    def test_check_first_must_read_the_deployed_value(self):
        code, checks, _ = self.draft_run("100x", before=pool_from_env, check=LIVE_CHECK,
                                         after=following())
        self.assertEqual(code, 1)
        self.assertIn("decision.json card 1 Check first must read the deployed value of POOL_SIZE: the limit of "
                      f"'{POOL_NAME}' is the code's default for it; set check_first.environment to [\"POOL_SIZE\"]",
                      checks["failures"])


class ShortfallTests(CardCase):
    """Card 1's change must reach the target, or the card must say it does not."""

    def test_next_limit_below_the_target_must_be_said(self):
        self.assert_card_fails(f"card 1 the change does not reach the target: '{POSTGRES}' still fails there "
                               "(breaks at 1250 rps)", "100x", SHORT_CHANGE)

    def test_saying_so_or_a_second_card_passes(self):
        for text in (CHANGE, [SHORT_CHANGE, FurtherCardTests.SECOND]):
            with self.subTest(text=text):
                code, checks, _ = self.run_card("100x", text)
                self.assertEqual((code, checks["failures"]), (0, []))

    def test_next_json_shows_what_still_fails_even_when_the_card_hides_it(self):
        hidden = {**SHORT_CHANGE, "next_limit":NONE_NEXT}
        code, checks, _ = self.check("docker_postgres", with_next("100x", hidden, RAISE_POOL), mode="card")
        self.assertEqual(code, 1)
        self.assertIn(f"'{POSTGRES}' still fails there (breaks at 1250 rps)", " ".join(checks["failures"]))

    def test_a_change_that_reaches_the_target_needs_no_note(self):
        # 60x is 1200 rps: the pool fails at 1000; once raised, Postgres is at 96% (warn) but holds.
        text = {**SHORT_CHANGE,"context":"the target is 1200 rps."}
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
        text = CHANGE
        self.assert_card_fails("card 1 'POST /orders' holds 55% of the demand on 'database connection pool'; name "
                               "it, and say whether cutting its demand", "100x", text, model=driven)
        named = {**text,"context":"the target is 2000 rps. POST /orders holds 55% of it."}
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
        plain = CHANGE
        code, checks, _ = self.run_card("100x", plain)
        self.assertEqual((code, checks["failures"]), (0, []))


# ---------------------------------------------------------------- change the code

CODE_CHANGE = card("change the code", change={"path":"app/main.py:11",
                   "description":"release the connection before building the response"}, amount=0,check=LIVE_CHECK)


class ChangeTheCodeTests(CardCase):
    def test_a_code_change_with_its_place_and_what_changes_passes(self):
        code, checks, _ = self.run_card("100x", CODE_CHANGE)
        self.assertEqual((code, checks["failures"]), (0, []))
        self.assertEqual(checks["computed"]["decision"]["cards"][0]["decision"], "change the code")

    def test_change_needs_a_real_place_and_a_description(self):
        for change, fragment in (({"description":"release the connection sooner"}, "Change needs"),
                                 ({"path":"app/main.py:11"}, "Change must say what the code change does"),
                                 ({"path":"app/nothing.py:3","description":"move the call out"}, "does not resolve")):
            with self.subTest(change=change):
                self.assert_card_fails(fragment, "100x", {**CODE_CHANGE,"change":change})

    def test_not_a_decision_when_everything_holds(self):
        self.assert_card_fails("decision 'change the code' does not match capacity.json", "10x",
                               {**CODE_CHANGE, "context":"the target is 200 rps."})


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
    return card("add capacity", component=CPU_NAME, label=CPU, break_point="333.3 rps to 666.7 rps",
                evidence={"basis":"assumed","limit":1}, change={"description":"a second app container with 1 vCPU"},
                check=check, after=following(POOL_NAME,POOL,"1000 rps"))


class CpuCardTests(CardCase):
    def test_assumed_cpu_time_needs_a_cpu_measurement_under_check_first(self):
        self.assert_card_fails("card 1 Check first must name the CPU measurement that replaces the assumed CPU time",
                               "100x", cpu_card(LIVE_CHECK), model=with_cpu())
        code, checks, _ = self.run_card("100x", cpu_card(measurement("container CPU seconds per request","cpu.stat",value=1.5,unit="ms",input="cpu_ms")), model=with_cpu())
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
                                    "ranges.cpu_ms and verify_with (the CPU measurement that replaces the assumption): add "
                                    "them, taking the range from limits.md"])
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
INSTRUMENTED = {**CHECK32,"source":"app log","instrument":"a checkout timer around engine.connect()"}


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

    def test_threshold_at_the_only_changing_range_endpoint_includes_that_endpoint(self):
        _, result = self.capacity("10x", {"hold_ms": {"low": 20, "high": 140}})
        deciding = result["robustness"]["deciding_input"]
        self.assertEqual((deciding["direction"], deciding["threshold"]), ("at least", 140))
        self.assertEqual(deciding["outcome"]["component"], POOL_NAME)

    def test_a_bottleneck_flip_forces_measure_first_and_the_draft_drafts_it(self):
        self.assert_card_fails("decision 'change a setting' does not hold across the assumed ranges", 50,
                               {**MEASURE, "decision":"change a setting", "change":SETTING}, HOLD)
        model, result = self.capacity(50, HOLD)
        draft = check_artifacts.card_draft(model, result)
        self.assertTrue(draft.startswith("## Decision: measure first\n"))
        self.assertIn(f"The assumed hold_ms of {POOL} decides it: below 32 ms the action changes.", draft)
        self.assertIn("the threshold: below 32 ms changes the action>", draft)

    def test_an_intervention_flip_forces_measure_first(self):
        # Give the sensitivity analysis a specific source-backed action to compare against capacity.
        def supported(model):
            driven(model)
            model["components"][0]["avoidable_work"] = dict(endpoint="POST /orders", cite="app/main.py:11",
                quote="with engine.connect() as conn:", description="release the checkout before rendering")

        model, result = self.capacity(50, HOLD, supported)
        robust = result["robustness"]
        self.assertEqual(robust["cases"][0]["intervention"], "release the checkout before rendering")
        self.assertTrue(robust["intervention_changes"])
        text = {**MEASURE,"decision":"change the code","change":CODE_CHANGE["change"],"context":"POST /orders holds 55% of it."}
        checks = self.assert_card_fails("does not hold across the assumed ranges", 50, text, HOLD, model=supported)
        self.assertIn("not release the checkout before rendering on 'database connection pool'", checks["failures"][0])

    def test_a_wide_range_that_leaves_the_action_unchanged_keeps_it(self):
        model, result = self.capacity("100x", WIDE_STABLE)
        robust = result["robustness"]
        self.assertEqual((robust["first_failure_changes"], robust["target_ready_changes"],
                          robust["intervention_changes"], robust["action_changes"]), (False, False, False, False))
        self.assertIsNone(robust["deciding_input"])
        threaded = json.loads((support.FIXTURES / "threaded_postgres/card-model.json").read_text())
        model["components"][0]["checkout_pool"] = threaded["components"][0]["checkout_pool"]
        model["components"][1].update(threaded["components"][1], hold_ms=200)
        result = capacity_calc.analyze(model)
        draft = check_artifacts.card_draft(model, result)
        self.assertTrue(draft.startswith("## Decision: change a setting\n"))
        self.assertIn(f"{POOL} breaks first at 100 rps to 1143 rps", draft)
        text = {**CHANGE, "break_point":"100 rps to 1143 rps"}
        code, checks, _ = self.run_card("100x", text, WIDE_STABLE)
        self.assertEqual((code, checks["failures"]), (0, []))

    def test_check_first_for_measure_first_names_metric_source_window_and_threshold(self):
        for fields, fragment in (({"window":None}, "Check first must give the observation window"),
                                 ({"source":None}, "Check first must say where to read the metric"),
                                 ({"what":"connections in use", "input":None}, "Check first must measure what decides it"),
                                 ({"threshold":{**CHECK32["threshold"],"value":40}}, "Check first must state the threshold")):
            with self.subTest(fields=fields):
                self.assert_card_fails(fragment, 50, {**MEASURE,"check_first":{**CHECK32,**fields}}, HOLD)

    def test_missing_telemetry_requires_instrumentation(self):
        prometheus = {**CHECK32,"source":"Prometheus"}
        self.assert_card_fails("Check first reads 'Prometheus'", 50, {**MEASURE,"check_first":prometheus}, HOLD)
        self.assertEqual(self.run_card(50,{**MEASURE,"check_first":INSTRUMENTED},HOLD)[0],0)

        def instrumented(repo, out):
            definition = "CHECKOUT = Histogram('pool_checkout_seconds', 'checkout')"
            (repo / "app" / "metrics.py").write_text(f"from prometheus_client import Histogram\n{definition}\n")
            metric = {"name": "pool_checkout_seconds", "evidence": [{"cite": "app/metrics.py:2", "quote": definition}]}
            card_run(50, {**MEASURE, "check_first": {**prometheus, "metric": metric}}, HOLD)(repo, out)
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
        long = {**MEASURE,"check_first":{**INSTRUMENTED,"outcome":"Read it again each week. " * 28}}
        self.assert_card_fails("words; at most 150", 50, long, HOLD, only=False)


class MastodonDecisionTests(CardCommands, unittest.TestCase):
    POST = "POST /api/v1/statuses"

    def setUp(self):
        self.model = {
            "name": "Mastodon", "target": "10x",
            "baseline": {"load": 20, "load_unit": "rps", "status": "user-provided"},
            "components": [
                self.worker("Puma", "Puma requests", 10, 60, 35, 80, "config/puma.rb", "threads 10, 10"),
                self.worker("Sidekiq", "Sidekiq jobs", 5, 25, 15, 35, "config/sidekiq.yml", ":concurrency: 5"),
            ],
        }
        self.repo, self.out = self.run_directory("docker_postgres", self.model)
        (self.repo / "config").mkdir()
        for component in self.model["components"]:
            (evidence,) = component["evidence"]
            path, _ = evidence["cite"].split(":")
            (self.repo / path).write_text(evidence["quote"] + "\n")

    @staticmethod
    def worker(name, label, limit, hold, low, high, path, quote):
        return {"name": name, "label": label, "type": "concurrency", "limit": limit, "limit_source": path,
                "basis": "assumed", "per_request": 1, "hold_ms": hold, "ranges": {"hold_ms": {"low": low, "high": high}},
                "verify_with": f"mean hold time for {label}", "evidence": [{"cite": f"{path}:1", "quote": quote}]}

    def complete_measurement(self, draft):
        return fill(draft, check={**draft["check_first"], "source": "request and job logs",
                                   "window": "the daily peak hour"}, after=UNKNOWN_NEXT)

    def check(self, repo, out, card, success=True):
        (out / "decision.json").write_text(json.dumps(document(card)))
        code, stdout, stderr = support.run_main(card_workflow.main, ["finish", "--repo", str(repo), "--out", str(out)])
        self.assertEqual(code, 0 if success else 1, stdout + stderr)
        return json.loads((out / "checks.json").read_text())["failures"]

    def endpoint_model(self, *, puma_ms=40):
        for component in self.model["components"]:
            for key in ("per_request", "hold_ms", "ranges"):
                del component[key]
            component["basis"] = "measured"
        jobs = {"basis": "assumed", "value": 5, "range": {"low": 2, "high": 10}}
        self.model["endpoints"] = [
            {"name": self.POST, "share": 0.25, "success_rate": 0.8, "components": {
                "Puma": {"hold_ms": puma_ms}, "Sidekiq": {"jobs_per_success": jobs, "hold_ms": 15},
            }},
            {"name": "Other web requests", "share": 0.75, "components": {"Puma": {"hold_ms": puma_ms}}},
        ]
        (self.out / "model.json").write_text(json.dumps(self.model))
        return jobs

    def test_sidekiq_work_uses_successful_posts_and_ranged_jobs_per_post(self):
        self.endpoint_model(puma_ms=25)
        draft = self.complete_measurement(self.emit(self.out))
        result = json.loads((self.out / "capacity.json").read_text())
        puma, sidekiq = result["target"]["components"]
        self.assertEqual(result["target"]["load"], 200)
        self.assertEqual([item["traffic"] for item in puma["endpoint_work"]], [50, 150])
        self.assertAlmostEqual(sum(item["demand"] for item in puma["endpoint_work"]), puma["demand"])
        (posts,) = sidekiq["endpoint_work"]
        self.assertEqual((posts["successes_per_second"], posts["jobs_per_second"], posts["duration_ms"]), (40, 200, 15))
        self.assertAlmostEqual(sidekiq["utilization"], 0.60)
        self.assertAlmostEqual(sidekiq["break_range"]["low"], 200 * 5 / 6)
        self.assertEqual((draft["decision"], draft["component"]), ("measure first", "Sidekiq"))
        self.assertEqual(draft["check_first"]["input"], f"jobs_per_success:{self.POST}")
        self.check(self.repo, self.out, draft)
        rendered = (self.out / "decision.md").read_text()
        self.assertIn("40 successes/s, yielding 200 jobs/s with 5 jobs/success (2–10 assumed)", rendered)
        self.assertIn("At 15 ms/job, it uses 3 slots.", rendered)
        changed = {**draft, "work": {**draft["work"], "successes_per_second": 50}}
        failures = self.check(self.repo, self.out, changed, success=False)
        self.assertTrue(any("endpoint work differs" in f for f in failures), failures)

    def test_fixed_unmeasured_fanout_is_rejected(self):
        posts = self.repo / "app" / "services" / "post_status_service.rb"
        posts.parent.mkdir()
        posts.write_text("class PostStatusService\n  def distribute\n    ActivityPub::DistributionWorker.perform_async(status.id)\n  end\nend\n")
        flat = self.complete_measurement(self.emit(self.out))
        failures = self.check(self.repo, self.out, flat, success=False)
        self.assertTrue(any("fixed jobs-per-request estimate" in f for f in failures), failures)

        jobs = self.endpoint_model()
        self.check(self.repo, self.out, self.complete_measurement(self.emit(self.out)))
        for span in (None, {"low": 5, "high": 5}):
            with self.subTest(span=span), self.assertRaisesRegex(ValueError, "non-flat assumption range"):
                if span is None:
                    jobs.pop("range")
                else:
                    jobs["range"] = span
                capacity_calc.analyze(self.model)

    def test_fanout_marked_measured_needs_scoped_counts(self):
        jobs = self.endpoint_model()
        jobs.update(basis="measured", source="config/sidekiq.yml")
        del jobs["range"]
        self.assertIn("saved JSON observation", check_artifacts.check_fanout_sources(self.repo, self.model)[0])
        jobs["source"] = "fanout.json"
        record = {"endpoint": self.POST, "component": "Sidekiq", "window": "2026-11-21T10:00:00Z/PT1H",
                  "successful_requests": 40, "jobs_enqueued": 200}
        (self.repo / jobs["source"]).write_text(json.dumps(record))
        self.assertEqual(check_artifacts.check_fanout_sources(self.repo, self.model), [])
        jobs["value"] = 6
        self.assertIn("jobs_enqueued divided by successful_requests", check_artifacts.check_fanout_sources(self.repo, self.model)[0])

    def test_mastodon_request_timings_need_exporter_flags_and_fallback(self):
        path = "config/initializers/prometheus_exporter.rb"
        config = self.repo / path
        config.parent.mkdir()
        config.write_text(
            "if ENV['MASTODON_PROMETHEUS_EXPORTER_ENABLED'] == 'true'\n"
            "  if ENV['MASTODON_PROMETHEUS_EXPORTER_LOCAL'] == 'true'\n"
            "    LocalServer.port = ENV.fetch('MASTODON_PROMETHEUS_EXPORTER_PORT', '9394').to_i\n"
            "  end\n"
            "  if ENV['MASTODON_PROMETHEUS_EXPORTER_WEB_DETAILED_METRICS'] == 'true'\n"
            "    Rails.application.middleware.unshift PrometheusExporter::Middleware\n"
            "  else\n"
            "    Rails.application.middleware.unshift Mastodon::Middleware::PrometheusQueueTime, instrument: false\n"
            "  end\nend\n"
        )
        draft = self.complete_measurement(self.emit(self.out))
        check = {**draft["check_first"], "source": ":9394/metrics"}
        failures = self.check(self.repo, self.out, fill(draft, check=check), success=False)
        self.assertTrue(any("without citing a producer" in f and "WEB_DETAILED_METRICS" in f for f in failures), failures)
        port = {"cite": f"{path}:3", "quote": "ENV.fetch('MASTODON_PROMETHEUS_EXPORTER_PORT', '9394')"}
        detailed = {"cite": f"{path}:6", "quote": "Rails.application.middleware.unshift PrometheusExporter::Middleware"}
        queue = {"cite": f"{path}:8", "quote": "Mastodon::Middleware::PrometheusQueueTime, instrument: false"}
        flags = ["MASTODON_PROMETHEUS_EXPORTER_ENABLED", "MASTODON_PROMETHEUS_EXPORTER_LOCAL",
                 "MASTODON_PROMETHEUS_EXPORTER_WEB_DETAILED_METRICS"]
        metric = {"name": "http_request_duration_seconds", "evidence": [detailed, port], "flags": flags,
                  "fallback": "time Rack request handling with a start and end timer in Rails logs"}
        for change, diagnostic in (({"evidence": [queue, port]}, "does not provide 'http_request_duration_seconds'"),
                                   ({"flags": flags[:2]}, "unverified flags MASTODON_PROMETHEUS_EXPORTER_WEB_DETAILED_METRICS"),
                                   ({"fallback": None}, "needs a measurement fallback")):
            with self.subTest(change=change):
                failures = self.check(self.repo, self.out, fill(draft, check={**check, "metric": {**metric, **change}}),
                                      success=False)
                self.assertTrue(any(diagnostic in f for f in failures), failures)
        self.check(self.repo, self.out, fill(draft, check={**check, "metric": metric}))
        rendered = (self.out / "decision.md").read_text()
        self.assertIn("if `MASTODON_PROMETHEUS_EXPORTER_ENABLED`", rendered)
        self.assertIn("If unavailable, time Rack request handling", rendered)

        service = "dist/mastodon-prometheus-exporter.service"
        (self.repo / "dist").mkdir()
        command = "ExecStart=bundle exec bin/prometheus_exporter -p 9394 --prefix 'mastodon_'"
        (self.repo / service).write_text(command + "\n")
        external = {**metric, "evidence": [detailed, {"cite": f"{service}:1", "quote": command}],
                    "flags": [flags[0], flags[2]]}
        failures = self.check(self.repo, self.out, fill(draft, check={**check, "metric": external}), success=False)
        self.assertTrue(any("needs the configured exporter prefix 'mastodon_'" in f for f in failures), failures)
        external["name"] = "mastodon_http_request_duration_seconds"
        self.check(self.repo, self.out, fill(draft, check={**check, "metric": external}))

    def test_crossing_puma_threshold_still_requires_sidekiq_job_time(self):
        draft = self.complete_measurement(self.emit(self.out))
        check = draft["check_first"]
        self.assertEqual(draft["decision"], "measure first")
        self.assertEqual((check["component"], check["input"]), ("Puma", "hold_ms"))
        self.assertEqual(check["threshold"], {"operator": "below", "value": 50, "unit": "ms"})
        self.assertEqual(check["outcome"], {"action": "measure first", "measurements": [
            {"component": "Sidekiq", "label": "Sidekiq jobs", "input": "hold_ms"},
        ]})
        self.check(self.repo, self.out, draft)
        self.assertIn("Below 50 ms, measure mean hold time for Sidekiq jobs before choosing a change.",
                      (self.out / "decision.md").read_text())

        for outcome in (
            "scale Sidekiq",
            {"action": "change", "component": "Sidekiq", "label": "Sidekiq jobs", "intervention": "raise the limit"},
            {"action": "measure first", "measurements": [
                {"component": "Puma", "label": "Puma requests", "input": "hold_ms"},
            ]},
        ):
            with self.subTest(outcome=outcome):
                unsupported = fill(draft, check={**check, "outcome": outcome})
                failures = self.check(self.repo, self.out, unsupported, success=False)
                self.assertTrue(any("Check first outcome does not follow" in f for f in failures), failures)

        an_inclusive_threshold = {**check["threshold"], "operator": "at most"}
        failures = self.check(self.repo, self.out, fill(draft, check={**check, "threshold": an_inclusive_threshold}),
                              success=False)
        self.assertTrue(any("Check first must state the threshold" in f for f in failures), failures)

    def test_threshold_checks_the_whole_crossed_interval(self):
        # At 20 ms, Sidekiq is the top resource at every job time. Closer to 50 ms, Puma can still be the top one.
        self.model["warn_at"] = 0.5
        self.model["components"][0]["ranges"]["hold_ms"]["low"] = 20
        (self.out / "model.json").write_text(json.dumps(self.model))
        draft = self.complete_measurement(self.emit(self.out))
        self.assertEqual(draft["check_first"]["outcome"]["action"], "measure first")
        self.check(self.repo, self.out, draft)

    def test_observed_request_and_job_times_support_a_concrete_puma_change(self):
        for component, hold in zip(self.model["components"], (40, 15)):
            component.update(hold_ms=hold, basis="measured")
            del component["ranges"]
        (self.out / "model.json").write_text(json.dumps(self.model))
        draft = self.emit(self.out)
        target = json.loads((self.out / "capacity.json").read_text())["target"]
        self.assertEqual(target["load"], 200)
        utilization = {row["name"]: row["utilization"] for row in target["components"]}
        self.assertAlmostEqual(utilization["Puma"], 0.80)
        self.assertAlmostEqual(utilization["Sidekiq"], 0.60)
        self.assertEqual((draft["decision"], draft["component"]), ("change a setting", "Puma"))
        self.check(self.repo, self.out, fill(draft, after=UNKNOWN_NEXT,
                   change={"path": "config/puma.rb:1", "setting": "threads", "old": 10, "new": 15},
                   check=measurement("Puma threads in use", "Puma stats", value=7, unit="threads", input=None)))

    def test_measured_sidekiq_time_can_make_the_threshold_outcome_concrete(self):
        sidekiq = self.model["components"][1]
        sidekiq["basis"] = "measured"
        del sidekiq["ranges"]
        (self.out / "model.json").write_text(json.dumps(self.model))
        draft = self.complete_measurement(self.emit(self.out))
        self.assertEqual(draft["check_first"]["outcome"], {"action": "change", "component": "Sidekiq",
                                                        "label": "Sidekiq jobs", "intervention": "raise the limit"})
        self.check(self.repo, self.out, draft)
        self.assertIn("Below 50 ms, raise the limit for Sidekiq jobs.", (self.out / "decision.md").read_text())

    def test_joint_range_changes_can_require_both_measurements_without_one_threshold(self):
        puma, sidekiq = self.model["components"]
        puma.update(hold_ms=50, ranges={"hold_ms": {"low": 45, "high": 55}})
        sidekiq.update(hold_ms=20, ranges={"hold_ms": {"low": 15, "high": 24}})
        (self.out / "model.json").write_text(json.dumps(self.model))
        draft = self.complete_measurement(self.emit(self.out))
        self.assertEqual(draft["decision"], "measure first")
        self.assertIsNone(draft["check_first"]["threshold"])
        self.check(self.repo, self.out, draft)
        rendered = (self.out / "decision.md").read_text()
        self.assertIn("mean hold time for Puma requests", rendered)
        self.assertIn("Measure mean hold time for Sidekiq jobs before choosing a change.", rendered)


# ---------------------------------------------------------------- a guessed load and no telemetry

GUESS = {"status": "assumed", "source": "scenario: launch day"}
GUESS_CHECK = measurement("peak request rate","app logs","7 days","at least",5,"rps",
                          input="load",instrument="request count and duration per route")


def guessed(m):
    """The shape a skilled model had in a run that drafted a change: ranges on the assumed hold time, an action
    that does not flip across them, and a baseline load that is itself a guess. Every assumed input carries a
    range, as a guessed load requires; uses per request are counted from the code, so their ends are equal."""
    m["baseline"].update(GUESS)
    m["components"][0]["ranges"] = {**HOLD_STABLE, "per_request": {"low": 1, "high": 1}}
    db_hold = m["components"][1]["hold_ms"]
    m["components"][1]["ranges"] = {"hold_ms": {"low": db_hold * 0.875, "high": db_hold}, "per_request": {"low": 1, "high": 1}}


GUESS_CHANGE = {**CHANGE,"break_point":"500 rps to 1143 rps"}
GUESS_MEASURE = card("measure first", break_point=GUESS_CHANGE["break_point"], context="100x traffic",
                     conditional=True, check=GUESS_CHECK, after=UNKNOWN_NEXT)


class GuessedLoadTests(CardCase):
    def test_ranges_alone_do_not_flip_the_action(self):
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        guessed(model)
        self.assertFalse(capacity_calc.analyze(model)["robustness"]["action_changes"])

    def test_a_concrete_decision_on_a_guessed_load_without_telemetry_fails(self):
        for decision, text in (("change a setting", GUESS_CHANGE),
                               ("add capacity", {**GUESS_CHANGE,"decision":"add capacity","change":{"description":"a second app host"}}),
                               ("keep", {**KEEP,"break_point":GUESS_CHANGE["break_point"]})):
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
        text = {**CHANGE,"break_point":"500 rps to 1143 rps"}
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
            "## Decision: measure first\n"))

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
                capacity_calc.main([str(out / "model.json"), "--format", "json", "--emit-card", str(out / "draft.json")])
            self.assertEqual(json.loads((out / "draft.json").read_text())["cards"][0]["decision"],"measure first")
            (repo / "app" / "metrics.py").write_text("import prometheus_client\n")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                capacity_calc.main([str(out / "model.json"), "--format", "json", "--emit-card", str(out / "draft.json")])
            self.assertEqual(json.loads((out / "draft.json").read_text())["cards"][0]["decision"],"measure first")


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


MIX_CODE = card("change the code", component="pg pool",label=MIX_POOL,break_point="268.5 rps",
                context="the target is 300 rps. GET /reports/sales holds 91% of its demand.",
                evidence={"cite":"src/db.js:4","quote":"process.env.DATABASE_URL, max: 16"},
                change={"path":"src/server.js:3","description":"serve the sales report from a daily rollup table"},
                amount=0,check=measurement("mean pool checkout time","ops/route-metrics.json",value=60,operator="below"),
                after=following("postgres max_connections",POSTGRES,"1678 rps",False))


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

    def test_the_measured_mix_drafts_a_profile_without_an_avoidable_operation(self):
        model = mix_model()
        result = capacity_calc.analyze(model)
        self.assertEqual((result["first_failure"]["component"], round(result["first_failure"]["break_load"], 1)),
                         ("pg pool", 268.5))
        self.assertIsNone(result.get("robustness"))  # measured inputs carry no ranges, so nothing can flip
        draft = self.draft(model)
        self.assertTrue(draft.startswith("## Decision: measure first\n"), draft)
        self.assertIn("GET /reports/sales holds 91% of its demand.", draft)
        self.assertIn("removable work", draft)

    def test_a_handler_location_and_unsubstantiated_rollup_are_insufficient(self):
        model = mix_model()
        fresh = [capacity_calc.analyze(json.loads(json.dumps(model)))]
        failures, _ = check_artifacts.check_card(self.repo, self.repo / ".scale-plan", model, document(MIX_CODE), fresh, False)
        self.assertTrue(any("demand share alone" in f for f in failures), failures)
        self.assertFalse(any("today's load" in f for f in failures), failures)

    def test_an_assumed_first_failure_below_todays_load_still_measures_first(self):
        model = mix_model()
        model["components"][0].update(basis="assumed", ranges={})
        self.assertTrue(self.draft(model).startswith("## Decision: measure first\n"))
        fresh = [capacity_calc.analyze(json.loads(json.dumps(model)))]
        failures, _ = check_artifacts.check_card(self.repo, self.repo / ".scale-plan", model, document(MIX_CODE), fresh, False)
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
        self.assertTrue(self.draft(model).startswith("## Decision: measure first\n"))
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
