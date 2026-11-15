"""Rules the skill's documents must keep stating; each was added after a real run went wrong without it."""
import unittest

import support

SKILL = support.SCRIPTS.parent
RUN_DIRECTORY = "`.scale-plan/<UTC timestamp>/`"


def text(path):
    return " ".join(path.read_text().split())


class RunDirectoryTests(unittest.TestCase):
    def test_skill_and_readme_define_the_run_directory(self):
        for path in (SKILL / "SKILL.md", SKILL.parent / "README.md", SKILL / "references" / "reporting.md"):
            with self.subTest(file=path.name):
                self.assertIn(RUN_DIRECTORY, text(path))
        self.assertIn("--out <repo>/.scale-plan/<UTC timestamp>", text(SKILL.parent / "README.md"))


class SizeTests(unittest.TestCase):
    def test_report_is_capped_and_detail_stays_in_the_json_files(self):
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("Keep `REPORT.md` to about 3,000 words", reporting)
        self.assertIn("leave the detail in the JSON files", reporting)

    def test_agent_uses_the_skill_scripts(self):
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("Do not write your own scripts or reimplement theirs", reporting)
        for script in sorted(p.name for p in support.SCRIPTS.glob("*.py")):
            self.assertIn(f"`{script}`", reporting)

    def test_saved_pages_are_limited_to_the_quoted_response_and_2_mb(self):
        pricing = text(SKILL / "references" / "pricing.md")
        self.assertIn("Save only the page or response that holds the quoted price", pricing)
        self.assertIn("A saved page is at most 2 MB", pricing)
        self.assertIn("save only the matching record", pricing)
        self.assertIn("say so in the entry", pricing)


class RangeAndTierTests(unittest.TestCase):
    def test_report_gives_the_range_when_an_assumed_input_drives_the_first_failure(self):
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("When `first_failure.assumed_inputs` is not empty", reporting)
        self.assertIn("The headline in section 1 and **For the owner** then give the range", reporting)
        self.assertIn("name each as a possible first failure", reporting)
        self.assertIn("Write no sensitivity or costing file", reporting)

    def test_no_document_says_tiers_are_not_modelled(self):
        for path in (*sorted((SKILL / "references").glob("*.md")), SKILL / "SKILL.md", SKILL.parent / "README.md"):
            with self.subTest(file=path.name):
                self.assertNotIn("tiers are not", text(path))
        self.assertIn("A price entry with `tiers` is billed across them", text(SKILL / "references" / "model-schema.md"))
        self.assertIn("| `tiers` |", (SKILL / "references" / "pricing.md").read_text())


if __name__ == "__main__":
    unittest.main()
