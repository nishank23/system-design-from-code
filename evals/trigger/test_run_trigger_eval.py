import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import run_trigger_eval as runner

INIT = {"type": "system", "subtype": "init", "skills": [runner.SKILL], "tools": ["Skill", "Read"]}
RESULT = {"type": "result", "subtype": "success", "is_error": False}
QUOTA = {**RESULT, "is_error": True, "result": "You've hit your 5-hour limit"}
SKILL_CALL = {"type": "tool_use", "name": "Skill", "id": "skill-1", "input": {"skill": runner.SKILL}}
SKILL_RESULT = {"type": "tool_result", "tool_use_id": "skill-1", "content": f"Launching skill: {runner.SKILL}"}


def message(kind, *content):
    return {"type": kind, "message": {"content": list(content)}}


class TriggerEvalTests(unittest.TestCase):
    def test_counts_successful_skill_after_other_tools(self):
        read = {"type": "tool_use", "name": "Read", "id": "read-1", "input": {"file_path": "README.md"}}
        events = [INIT, message("assistant", read), message("assistant", SKILL_CALL), message("user", SKILL_RESULT)]
        self.assertEqual(runner.observe(events), {"status": "hit", "tools": ["Read", "Skill"]})

    def test_reading_the_skill_file_does_not_count(self):
        read = {
            "type": "tool_use", "name": "Read", "id": "read-1",
            "input": {"file_path": f".claude/skills/{runner.SKILL}/SKILL.md"},
        }
        self.assertEqual(runner.observe([INIT, message("assistant", read), RESULT])["status"], "miss")

    def test_quota_is_an_error_even_with_success_subtype(self):
        self.assertEqual(runner.observe([INIT, QUOTA])["status"], "error")

    def test_missing_discovery_and_interrupted_stream_are_errors(self):
        self.assertEqual(runner.observe([{**INIT, "skills": []}, RESULT])["status"], "error")
        self.assertEqual(runner.observe([INIT, message("assistant", SKILL_CALL)])["status"], "error")

    def test_denied_skill_is_not_a_hit(self):
        events = [INIT, message("assistant", SKILL_CALL), message("user", {**SKILL_RESULT, "is_error": True})]
        self.assertEqual(runner.observe(events)["status"], "error")

    def test_max_turns_records_bounded_miss(self):
        events = [INIT, message("assistant", {"type": "text", "text": "Answer"}), {
            "type": "result", "subtype": "error_max_turns", "is_error": True,
        }]
        self.assertEqual(runner.observe(events)["termination"], "error_max_turns")

    def test_stream_times_out_even_when_claude_writes_nothing(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE) as process:
            try:
                with self.assertRaises(TimeoutError):
                    list(runner.stream_events(process.stdout, time.monotonic() + 0.2))
            finally:
                process.kill()

    def test_errors_and_cancelled_trials_suppress_the_summary(self):
        for failed in (None, {"status": "error"}):
            rows = [{"should_trigger": True, "trials": [{"status": "hit"}, failed]}]
            self.assertIsNone(runner.summarize(rows))

    def test_reports_both_case_recall_and_raw_positive_hits(self):
        rows = [
            {"should_trigger": True, "trials": [{"status": "hit"}, {"status": "miss"}]},
            {"should_trigger": False, "trials": [{"status": "miss"}, {"status": "miss"}]},
        ]
        self.assertEqual(runner.summarize(rows), {
            "recall": 1, "false_positive_rate": 0, "accuracy": 1, "positive_trial_hit_rate": 0.5,
        })

    def test_failed_control_prevents_bulk_trials_and_persists_no_score(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            argv = ["run_trigger_eval", "--description-file", str(runner.HERE / "desc-v0.txt"), "--out", str(output)]
            with patch.object(sys, "argv", argv), patch("sys.stderr", new=io.StringIO()), \
                    patch.object(runner, "prepare_project"), patch.object(runner, "run_cases") as bulk, \
                    patch.object(runner, "run_once", return_value={"status": "error", "reason": "quota"}):
                self.assertEqual(runner.main(), 1)
                bulk.assert_not_called()
            saved = json.loads(output.read_text())
            self.assertEqual(saved["status"], "blocked")
            self.assertIsNone(saved["summary"])
            self.assertEqual(saved["rows"], [])


if __name__ == "__main__":
    unittest.main()
