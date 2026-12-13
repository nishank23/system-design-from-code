"""No live calls. Verify the payload that would enter each isolated workspace."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from decision_review import prepare  # noqa: E402


class StagingTests(unittest.TestCase):
    def test_clean_pair_and_contamination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "kit"
            prepare.prepare(root)
            record = prepare.verify(root)
            self.assertEqual(record["model_calls"], 0)
            self.assertEqual(record["valid_pairs"], 0)
            arms = record["trials"]
            self.assertNotEqual(arms[0]["arm"], arms[2]["arm"])
            control = next(r for r in arms if r["arm"] == "without_skill")
            ws = root / "trials" / control["id"]
            self.assertFalse((ws / ".agents").exists())
            (ws / "scratch/answer-key.md").write_text("leaked")
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                prepare.verify(root)
            with self.assertRaises(FileExistsError):
                prepare.prepare(root)
