"""ingest_metrics on three small exports: a clean day, a gappy day and a window too short to hold a peak."""
import json
import tempfile
import unittest
from pathlib import Path

import support
import capacity_calc
import ingest_metrics

METRICS = support.FIXTURES / "metrics"
HOURLY = METRICS / "hourly_counts.csv"   # 26 hourly buckets of 36,000 requests, one of 144,000; dau 21,600
GAPPY = METRICS / "gappy_rates.json"     # 30 hours at 20 rps, one at 50; two hours missing, one value "n/a"
SHORT = METRICS / "short_window.csv"     # six one-minute buckets, Unix timestamps

POOL = {"name": "pool", "type": "throughput", "per_request": 1, "limit": 400}


def hourly(**kwargs):
    return ingest_metrics.ingest(HOURLY, "ts", 3600, count="requests", workload=HOURLY.stem, **kwargs)


def gappy():
    return ingest_metrics.ingest(GAPPY, "time", 3600, rate="rps", workload=GAPPY.stem)


def short():
    return ingest_metrics.ingest(SHORT, "epoch", 60, count="count")


def export(case, text, name="export.csv"):
    """Write a throwaway export; return its path."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / name
    path.write_text(text)
    return path


class CleanExportTests(unittest.TestCase):
    def test_counts_become_per_second_rates(self):
        result = hourly()
        self.assertEqual(result["sample_count"], 26)
        self.assertEqual(result["peak_rps"], 40)  # 144,000 requests in 3,600 s
        self.assertAlmostEqual(result["average_rps"], 1044000 / (26 * 3600))
        self.assertAlmostEqual(result["peak_to_average"], 40 / (1044000 / (26 * 3600)))
        self.assertEqual((result["peak_at"], result["peak_row"]), ("2026-10-01T12:00:00Z", 14))

    def test_window_runs_to_the_end_of_the_last_bucket(self):
        result = hourly()
        self.assertEqual((result["window_start"], result["window_end"]),
                         ("2026-10-01T00:00:00Z", "2026-10-02T02:00:00Z"))
        self.assertEqual((result["window_seconds"], result["covered_seconds"]), (93600, 93600))
        self.assertEqual((result["gaps"], result["rejected_rows"]), ([], []))

    def test_baseline_is_measured_and_cites_file_and_rows(self):
        result = hourly()
        self.assertEqual(result["peak_source"], {"accepted": True, "reason": None})
        self.assertEqual(result["baseline"], {
            "load": 40, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
            "status": "measured", "source": f"{HOURLY.as_posix()}:2-27",  # line 1 is the header
            "observation": {"workload": HOURLY.stem, "window_start": result["window_start"], "window_end": result["window_end"],
                            "timestamp": "ts", "count": "requests", "bucket_seconds": 3600}})

    def test_baseline_pastes_into_the_calculator(self):
        result = capacity_calc.analyze({"name": "api", "baseline": hourly()["baseline"], "components": [POOL]})
        self.assertEqual(result["baseline"]["status"], "measured")
        self.assertEqual(result["first_failure"]["multiplier"], 10)

    def test_bucket_longer_than_a_second_is_flagged(self):
        self.assertIn("bursts inside a bucket are higher than peak_rps", " ".join(hourly()["warnings"]))


def minutes(case, spike_count):
    """A day of one-minute buckets at 600 requests (10 rps), with `spike_count` requests in line 702."""
    rows = [f"{1790000000 + 60 * i},{spike_count if i == 700 else 600}" for i in range(1440)]
    path = export(case, "epoch,count\n" + "\n".join(rows) + "\n", "items-api.csv")
    return ingest_metrics.ingest(path, "epoch", 60, count="count", workload="items-api")


class PercentileTests(unittest.TestCase):
    def test_percentiles_are_observed_bucket_rates(self):
        result = hourly()  # 25 buckets at 10 rps and one at 40: rank 25 of 26 is 10, rank 26 is the peak
        self.assertEqual((result["p95_rps"], result["p99_rps"]), (10, 40))
        self.assertEqual(gappy()["p95_rps"], 20)
        self.assertEqual(short()["p99_rps"], short()["peak_rps"])  # reported even when the peak is refused

    def test_peak_far_above_p99_is_flagged_as_a_possible_one_off(self):
        result = minutes(self, 6000)
        self.assertEqual((result["peak_rps"], result["p95_rps"], result["p99_rps"], result["peak_row"]), (100, 10, 10, 702))
        (warning,) = [w for w in result["warnings"] if "may be a one-off" in w]
        self.assertIn("peak_rps 100 (row 702, 2026-09-22T01:53:20Z)", warning)
        self.assertIn("is more than 3x p99_rps 10; that row may be a one-off", warning)

    def test_one_off_check_that_could_not_run_is_reported(self):
        result = hourly()  # 26 buckets: nearest-rank p99 is the peak itself
        self.assertEqual(result["p99_rps"], result["peak_rps"])
        self.assertIn("p99_rps equals the peak at 26 bucket(s), so the one-off check could not run; "
                      "export finer buckets (for example one-minute) for it.", result["warnings"])
        self.assertNotIn("could not run", " ".join(minutes(self, 600)["warnings"]))  # 1,440 buckets

    def test_flagged_peak_is_still_the_baseline_load(self):
        result = minutes(self, 6000)
        self.assertEqual(result["baseline"]["load"], 100)
        self.assertEqual(result["baseline"]["status"], "measured")

    def test_peak_at_three_times_p99_or_below_is_not_flagged(self):
        for result in (minutes(self, 1800), hourly(), gappy()):  # 1800 requests is exactly 3x the 10 rps p99
            self.assertNotIn("may be a one-off", " ".join(result["warnings"]))
        self.assertEqual(minutes(self, 1800)["peak_rps"], 30)


class UsersTests(unittest.TestCase):
    def test_users_block_reproduces_the_peak(self):
        users = hourly(users="dau")["baseline"]["users"]
        self.assertEqual(users["active_users"], 21600)
        self.assertAlmostEqual(users["requests_per_user_per_day"], 1044000 / (26 * 3600) * 86400 / 21600)
        self.assertEqual((users["status"], users["peak_to_average_status"]), ("measured", "measured"))
        self.assertEqual(users["source"], f"{HOURLY.as_posix()}:2-27")
        self.assertAlmostEqual(
            users["active_users"] * users["requests_per_user_per_day"] / 86400 * users["peak_to_average"], 40)

    def test_users_baseline_pastes_into_the_calculator(self):
        result = capacity_calc.analyze(
            {"name": "api", "baseline": hourly(users="dau")["baseline"], "components": [POOL]})
        self.assertEqual(result["baseline"]["users"]["load_status"], "measured")
        self.assertAlmostEqual(result["first_failure"]["break_users"], 216000)

    def test_bad_users_values_are_reported_and_left_out(self):
        path = export(self, HOURLY.read_text().replace("36000,21600\n", "36000,?\n", 1))
        result = ingest_metrics.ingest(path, "ts", 3600, count="requests", users="dau", workload="requests")
        self.assertEqual(result["sample_count"], 26)  # the row still counts as traffic
        self.assertEqual([(r["row"], r["column"], r["value"]) for r in result["rejected_rows"]], [(2, "dau", "?")])
        self.assertEqual(result["baseline"]["users"]["active_users"], 21600)

    def test_users_column_without_a_positive_number_is_an_error(self):
        path = export(self, HOURLY.read_text().replace(",21600\n", ",0\n"))
        with self.assertRaisesRegex(ValueError, "no positive number"):
            ingest_metrics.ingest(path, "ts", 3600, count="requests", users="dau", workload="requests")


class GapTests(unittest.TestCase):
    def test_gaps_and_bad_rows_are_reported(self):
        result = gappy()
        self.assertEqual(result["rejected_rows"],
                         [{"row": 8, "column": "rps", "value": "n/a", "reason": "not a nonnegative number"}])
        self.assertEqual(result["gaps"], [
            {"after_row": 5, "before_row": 6, "start": "2026-10-02T05:00:00Z", "end": "2026-10-02T07:00:00Z",
             "missing_seconds": 7200},
            {"after_row": 7, "before_row": 9, "start": "2026-10-02T09:00:00Z", "end": "2026-10-02T10:00:00Z",
             "missing_seconds": 3600}])

    def test_gaps_are_never_filled(self):
        result = gappy()
        self.assertEqual(result["sample_count"], 27)  # 30 hours less two missing and one rejected
        self.assertEqual((result["window_seconds"], result["covered_seconds"]), (108000, 97200))
        self.assertAlmostEqual(result["average_rps"], (26 * 20 + 50) / 27)  # missing hours are not zeros
        self.assertEqual(result["peak_rps"], 50)

    def test_baseline_survives_gaps_with_warnings(self):
        result = gappy()
        self.assertEqual(result["baseline"]["source"], f"{GAPPY.as_posix()}:1-28")  # JSON list positions
        text = " ".join(result["warnings"])
        self.assertIn("2 gap(s) left unfilled", text)
        self.assertIn("1 row value(s) rejected", text)

    def test_gaps_do_not_count_toward_24_hours(self):
        lines = HOURLY.read_text().splitlines(keepends=True)
        path = export(self, "".join(lines[:3] + lines[7:]))  # 26 h window, 22 h observed
        result = ingest_metrics.ingest(path, "ts", 3600, count="requests")
        self.assertEqual((result["window_seconds"], result["covered_seconds"]), (93600, 79200))
        self.assertIsNone(result["baseline"])


class ShortWindowTests(unittest.TestCase):
    def test_short_window_is_refused_as_a_peak_source(self):
        result = short()
        self.assertIsNone(result["baseline"])
        self.assertFalse(result["peak_source"]["accepted"])
        self.assertIn("0.1 hours of observed buckets", result["peak_source"]["reason"])
        self.assertIn("does not cover one daily cycle, so its maximum is not a peak", result["peak_source"]["reason"])

    def test_refused_export_still_reports_what_it_saw(self):
        result = short()
        self.assertEqual((result["sample_count"], result["peak_rps"]), (6, 20))
        self.assertAlmostEqual(result["average_rps"], 4500 / 360)
        self.assertEqual((result["window_start"], result["window_end"]),
                         ("2026-10-03T09:00:00Z", "2026-10-03T09:06:00Z"))

    def test_refusal_holds_with_users(self):
        path = export(self, SHORT.read_text().replace("count\n", "count,dau\n").replace("0\n", "0,10\n"))
        self.assertIsNone(ingest_metrics.ingest(path, "epoch", 60, count="count", users="dau")["baseline"])

    def test_all_zero_traffic_is_not_a_peak(self):
        path = export(self, HOURLY.read_text().replace("144000", "0").replace("36000", "0"))
        result = ingest_metrics.ingest(path, "ts", 3600, count="requests")
        self.assertIsNone(result["baseline"])
        self.assertIsNone(result["peak_to_average"])
        self.assertIn("no traffic", result["peak_source"]["reason"])


class BadInputTests(unittest.TestCase):
    def test_unusable_exports_are_errors(self):
        text = SHORT.read_text()
        first = text.splitlines()[1]
        cases = (
            (lambda: ingest_metrics.ingest(SHORT, "when", 60, count="count"), "no column 'when'"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 60, count="hits"), "no column 'hits'"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 60, count="count", users="dau"), "no column 'dau'"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 60), "exactly one of --count or --rate"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 60, count="count", rate="count"), "exactly one of"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 0, count="count"), "must be a positive number"),
            (lambda: ingest_metrics.ingest(SHORT, "epoch", 3600, count="count"), "less than --bucket-seconds 3600"),
            (lambda: ingest_metrics.ingest(export(self, text + first + "\n"), "epoch", 60, count="count"),
             "share a timestamp"),
            (lambda: ingest_metrics.ingest(export(self, "epoch,count\nsoon,many\n"), "epoch", 60, count="count"),
             "no row has a readable timestamp"),
            (lambda: ingest_metrics.ingest(export(self, '{"rows": []}', "export.json"), "t", 60, count="c"),
             "must be a list of objects"),
            (lambda: ingest_metrics.ingest(export(self, "[", "export.json"), "t", 60, count="c"), "cannot read"),
            (lambda: ingest_metrics.ingest(METRICS / "missing.csv", "t", 60, count="c"), "cannot read"),
        )
        for call, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    call()

    def test_negative_blank_and_non_finite_values_are_rejected_not_used(self):
        path = export(self, "epoch,count\n0,60\n60,-5\n120,\n180,nan\n240,inf\nlater,60\n300,120\n")
        result = ingest_metrics.ingest(path, "epoch", 60, count="count")
        self.assertEqual([(r["row"], r["column"]) for r in result["rejected_rows"]],
                         [(3, "count"), (4, "count"), (5, "count"), (6, "count"), (7, "epoch")])
        self.assertEqual((result["sample_count"], result["peak_rps"], result["average_rps"]), (2, 2, 1.5))
        self.assertEqual(result["gaps"][0]["missing_seconds"], 240)

    def test_rows_out_of_order_are_sorted_and_offsets_are_honoured(self):
        path = export(self, "ts,count\n2026-10-01T01:01:00+01:00,120\n2026-10-01 00:00:00,60\n")
        result = ingest_metrics.ingest(path, "ts", 60, count="count")  # no offset means UTC
        self.assertEqual((result["window_start"], result["window_end"]),
                         ("2026-10-01T00:00:00Z", "2026-10-01T00:02:00Z"))
        self.assertEqual((result["gaps"], result["peak_row"]), ([], 2))


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *argv):
        return support.run_main(ingest_metrics.main, [str(a) for a in argv])

    def test_accepted_export_exits_0_with_json(self):
        code, out, err = self.run_cli(HOURLY, "--timestamp", "ts", "--count", "requests", "--bucket-seconds", 3600,
                                      "--users", "dau", "--workload", HOURLY.stem)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), hourly(users="dau"))

    def test_rate_export_exits_0(self):
        code, out, _ = self.run_cli(GAPPY, "--timestamp", "time", "--rate", "rps", "--bucket-seconds", 3600,
                                    "--workload", GAPPY.stem)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["baseline"]["load"], 50)

    def test_refused_export_exits_1_and_says_why(self):
        code, out, _ = self.run_cli(SHORT, "--timestamp", "epoch", "--count", "count", "--bucket-seconds", 60)
        self.assertEqual(code, 1)
        self.assertIn("under 24 hours", json.loads(out)["peak_source"]["reason"])

    def test_unscoped_export_reports_peak_without_a_measured_baseline(self):
        code, out, _ = self.run_cli(HOURLY, "--timestamp", "ts", "--count", "requests", "--bucket-seconds", 3600)
        result = json.loads(out)
        self.assertEqual((code, result["peak_rps"], result["baseline"]), (1, 40, None))
        self.assertIn("workload", result["peak_source"]["reason"])

    def test_unusable_export_exits_2(self):
        code, out, err = self.run_cli(SHORT, "--timestamp", "when", "--count", "count", "--bucket-seconds", 60)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("error: ", err)
        self.assertIn("no column 'when'", err)


if __name__ == "__main__":
    unittest.main()
