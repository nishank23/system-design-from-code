"""stage.py: UTC stage times appended to run.json, which check_artifacts reads."""
import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

import support
import check_artifacts
import stage

UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z")


class StageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "run"  # does not exist yet

    def run_stage(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return stage.main([*args, "--out", str(self.out)])

    def stages(self):
        return json.loads((self.out / "run.json").read_text())["stages"]

    def test_start_and_end_append_utc_times(self):
        self.assertEqual(self.run_stage("start", "1 read"), 0)
        self.assertEqual(self.run_stage("end", "1 read"), 0)
        self.assertEqual(self.run_stage("start", "2 traffic"), 0)
        rows = self.stages()
        self.assertEqual([r["stage"] for r in rows], ["1 read", "2 traffic"])
        self.assertRegex(rows[0]["start"], UTC)
        self.assertRegex(rows[0]["end"], UTC)
        self.assertNotIn("end", rows[1])

    def test_end_closes_the_latest_open_stage_and_keeps_other_keys(self):
        self.out.mkdir()
        (self.out / "run.json").write_text(json.dumps({"note": "x", "stages": [
            {"stage": "a", "start": "2026-11-15T07:00:00Z", "end": "2026-11-15T07:01:00Z"},
            {"stage": "a", "start": "2026-11-15T07:02:00Z"}]}))
        self.assertEqual(self.run_stage("end", "a"), 0)
        data = json.loads((self.out / "run.json").read_text())
        self.assertEqual(data["note"], "x")
        self.assertEqual(data["stages"][0]["end"], "2026-11-15T07:01:00Z")
        self.assertRegex(data["stages"][1]["end"], UTC)

    def test_refuses_what_cannot_be_recorded(self):
        self.assertEqual(self.run_stage("end", "1 read"), 2)  # never started
        self.assertFalse((self.out / "run.json").exists())
        self.run_stage("start", "1 read")
        self.assertEqual(self.run_stage("start", "1 read"), 2)  # already open
        self.run_stage("end", "1 read")
        self.assertEqual(self.run_stage("end", "1 read"), 2)  # already ended
        self.assertEqual(len(self.stages()), 1)
        for text in ("not json", "[]", '{"stages": "soon"}'):
            with self.subTest(text=text):
                (self.out / "run.json").write_text(text)
                self.assertEqual(self.run_stage("start", "x"), 2)
                self.assertEqual((self.out / "run.json").read_text(), text)

    def test_the_checker_reads_what_stage_wrote(self):
        for action, name, at in (("start", "1 read", "2026-11-15T07:44:00Z"), ("end", "1 read", "2026-11-15T07:51:30Z")):
            stage.record(action, name, self.out, at)
        timings = check_artifacts.check_timings(json.loads((self.out / "run.json").read_text()))
        self.assertEqual((timings["total_seconds"], timings["notes"]), (450, []))


if __name__ == "__main__":
    unittest.main()
