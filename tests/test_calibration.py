"""calibration/run.py: the scoring, the localhost guard and the k6 result parsing; no docker needed."""
import json
import sys
import unittest
from pathlib import Path

import support

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "calibration"))
import run as calibration  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "docker_postgres"


class ScoreTests(unittest.TestCase):
    def test_within_two_times_passes_either_way(self):
        for prediction, measured in ((1000, 500), (1000, 2000), (1000, 1000), (1000, 600)):
            with self.subTest(prediction=prediction, measured=measured):
                self.assertEqual(calibration.score(prediction, measured)["verdict"], "PASS")

    def test_beyond_two_times_fails(self):
        for prediction, measured in ((1000, 400), (1000, 2100)):
            with self.subTest(prediction=prediction, measured=measured):
                self.assertEqual(calibration.score(prediction, measured)["verdict"], "FAIL")
        self.assertEqual(calibration.score(1000, 250)["ratio"], 4.0)

    def test_nothing_to_compare_is_inconclusive(self):
        for prediction, measured in ((None, 500), (1000, None), (0, 500)):
            self.assertEqual(calibration.score(prediction, measured)["verdict"], "INCONCLUSIVE")

    def test_a_lower_bound_already_past_two_times_is_a_fail(self):
        self.assertEqual(calibration.break_at_least([15500, 13500, None], 16000), 15500)
        self.assertIsNone(calibration.break_at_least([400, 500], 2000))
        self.assertEqual(calibration.score(2000, None, at_least=15500), {"ratio": None, "ratio_at_least": 7.75,
                                                                         "verdict": "FAIL"})
        self.assertEqual(calibration.score(2000, None, at_least=3000)["verdict"], "INCONCLUSIVE")

    def test_median_needs_every_run_to_have_broken(self):
        self.assertEqual(calibration.median_break([400, 600, 500]), 500)
        self.assertIsNone(calibration.median_break([400, None, 500]))
        self.assertIsNone(calibration.median_break([]))


class LocalhostTests(unittest.TestCase):
    def test_only_this_machine_is_a_target(self):
        for url in ("http://127.0.0.1:18080", "http://localhost:8000/x", "http://[::1]:8000"):
            calibration.require_localhost(url)
        for url in ("http://example.com", "https://10.0.0.5:8000", "http://127.0.0.1.evil.test", "http://api:8000"):
            with self.subTest(url=url), self.assertRaises(calibration.Setup):
                calibration.require_localhost(url)

    def test_k6_command_refuses_a_remote_target(self):
        with self.assertRaises(calibration.Setup):
            calibration.k6_command("abc123", "http://staging.example.com", {})

    def test_k6_shares_the_app_container_network_and_sends_to_localhost(self):
        cmd = calibration.k6_command("abc123", "http://127.0.0.1:8000", {"MAX_RATE": 500})
        self.assertEqual(cmd[:2], ["docker", "run"])
        self.assertIn("container:abc123", cmd)
        self.assertIn("BASE_URL=http://127.0.0.1:8000", cmd)
        self.assertIn("MAX_RATE=500", cmd)
        self.assertNotIn("host.docker.internal", " ".join(cmd))


class ReliabilityTests(unittest.TestCase):
    def test_runs_that_disagree_are_unreliable(self):
        self.assertEqual(calibration.reliability([1700, 1800, 1800]), [])
        self.assertEqual(calibration.reliability([50, 75, 75]), [])  # 1.5x apart is the edge, still reliable
        self.assertIn("runs disagree: 100 to 300 rps", calibration.reliability([200, 100, 300])[0])
        self.assertEqual(calibration.reliability([500, None]), [])


class ResultTests(unittest.TestCase):
    def test_parses_the_result_line_among_k6_noise(self):
        out = 'running\nCALIBRATION_RESULT {"break_rate": 700, "last_ok_rate": 600}\n'
        self.assertEqual(calibration.parse_k6(out), {"break_rate": 700, "last_ok_rate": 600})
        with self.assertRaises(calibration.Setup):
            calibration.parse_k6("no result here")

    def test_prediction_is_read_from_the_fixture_capacity_json(self):
        capacity = json.loads((FIXTURE / "artifacts" / "capacity.json").read_text())
        found = calibration.predicted(capacity)
        self.assertEqual((found["component"], found["break_load"], found["unit"]),
                         ("app DB connection pool", 1000.0, "rps"))
        self.assertEqual(calibration.predicted({})["break_load"], None)

    def test_every_service_is_pinned_in_the_override(self):
        text = (Path(calibration.HERE) / "docker_postgres" / "compose.override.yml").read_text()
        for service in ("api", "db"):
            block = text[text.index(f"  {service}:"):]
            self.assertIn("cpus:", block)
            self.assertIn("memory:", block)
        self.assertIn('"127.0.0.1:${CAL_PORT}:8000"', text)


if __name__ == "__main__":
    unittest.main()


import hashlib  # noqa: E402
import tempfile  # noqa: E402

import summary  # noqa: E402


def result(name, verdict, ratio, source="calibration/x/capacity.json"):
    return {"fixture": name, "verdict": verdict, "ratio": ratio,
            "predicted": {"component": "pool", "break_load": 1000.0, "source": source},
            "measured": {"break_rate_rps": 500}}


class SummaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "calibration" / "x").mkdir(parents=True)
        self.capacity = self.root / "calibration" / "x" / "capacity.json"
        self.capacity.write_text('{"first_failure": {}}')
        self.hashes = {"calibration/x/capacity.json": hashlib.sha256(self.capacity.read_bytes()).hexdigest()}

    def lines(self, results):
        return summary.summarise(results, self.hashes, here=self.root / "calibration", root=self.root)

    def test_pass_rate_counts_pass_and_fail_only(self):
        lines, changed = self.lines([result("a", "PASS", 1.5), result("b", "FAIL", 3.0),
                                     result("c", "INCONCLUSIVE", None)])
        text = "\n".join(lines)
        self.assertIn("Pass rate (within 2x): 1/2 (50%); 1 inconclusive or unreliable, not counted", text)
        self.assertEqual(changed, 0)
        self.assertRegex(text, r"a\s+pool\s+1,000\s+500\s+1.5x\s+PASS")

    def test_unreliable_results_are_shown_but_not_counted(self):
        noisy = {**result("n", "FAIL", 5.0), "reliable": False, "unreliable_because": ["runs disagree: 100 to 300 rps"]}
        lines, _ = self.lines([result("a", "PASS", 1.5), noisy])
        text = "\n".join(lines)
        self.assertIn("Pass rate (within 2x): 1/1 (100%); 1 inconclusive or unreliable, not counted", text)
        self.assertIn("FAIL (unreliable)", text)
        self.assertIn("Note: n: unreliable, runs disagree: 100 to 300 rps", text)
        self.assertNotIn("Miss: n", text)

    def test_a_lower_bound_is_shown_as_such(self):
        bound = {**result("g", "FAIL", None), "ratio_at_least": 7.75,
                 "measured": {"break_rate_rps": None, "break_rate_at_least_rps": 15500}}
        self.assertRegex("\n".join(self.lines([bound])[0]), r"g\s+pool\s+1,000\s+>= 15,500\s+>= 7.75x\s+FAIL")

    def test_a_miss_prints_its_wrong_input_line(self):
        lines, _ = self.lines([result("x", "FAIL", 3.0)])
        self.assertIn("Miss: x: no diagnosis.md with a Wrong input line written yet", lines)
        (self.root / "calibration" / "x" / "diagnosis.md").write_text("# x\n\n**Wrong input:** hold_ms was 40, real 4.\n")
        lines, _ = self.lines([result("x", "FAIL", 3.0)])
        self.assertIn("Miss: x: Wrong input: hold_ms was 40, real 4.", lines)

    def test_a_prediction_edited_after_the_lock_is_flagged(self):
        self.capacity.write_text('{"first_failure": {"break_load": 500}}')
        lines, changed = self.lines([result("x", "PASS", 1.0)])
        self.assertEqual(changed, 1)
        self.assertIn("PASS (prediction CHANGED)", "\n".join(lines))
        self.assertEqual(summary.prediction_state("calibration/other.json", self.hashes, self.root), "not locked")

    def test_the_committed_predictions_still_match_their_lock(self):
        hashes = summary.locked_hashes()
        self.assertGreaterEqual(len(hashes), 4)
        for source in hashes:
            self.assertEqual(summary.prediction_state(source, hashes), "locked", source)


class ConfigTests(unittest.TestCase):
    def test_every_fixture_config_loads_and_pins_every_service(self):
        for name in ("docker_postgres", "rails_sidekiq", "node_redis", "go_pool"):
            with self.subTest(name=name):
                config = calibration.load_config(name)
                text = "\n".join(path.read_text() for path in config["compose"])
                self.assertIn("127.0.0.1:${CAL_PORT}:", text)
                self.assertEqual(text.count("cpus:"), text.count("memory:"))
                services = ("web", "worker", "db", "redis") if name == "rails_sidekiq" else ("api", "db") \
                    if name in ("docker_postgres", "go_pool") else ("api", "redis")
                self.assertGreaterEqual(text.count("cpus:"), len(services))

    def test_k6_settings_carry_the_request_and_probe(self):
        config = calibration.load_config("rails_sidekiq")
        env = calibration.k6_settings(config, config["ramp"])
        self.assertEqual((env["METHOD"], env["REQUEST_PATH"]), ("POST", "/statuses?account_id={id}"))
        self.assertEqual((env["PROBE_PATH"], env["PROBE_FIELD"], env["PROBE_LIMIT"]), ("/calibration/queue", "latency_s", 2))
        self.assertNotIn("PROBE_PATH", calibration.k6_settings(calibration.load_config("go_pool"), {"start": 1, "step": 1, "max": 1, "step_seconds": 1}))

    def test_docker_stats_lines_are_read_per_service(self):
        text = "proj-api-1 97.53% 120.5MiB / 512MiB\nproj-db-1 12.00% 1.2GiB / 1GiB\nother 50% 1MiB / 2MiB\n"
        self.assertEqual(calibration.parse_stats(text, {"proj-api-1": "api", "proj-db-1": "db"}),
                         {"api": (97.53, 120), "db": (12.0, 1229)})
