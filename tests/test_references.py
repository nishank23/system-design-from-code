"""Rules the skill's documents must keep stating; each was added after a real run went wrong without it."""
import json
import re
import unittest

import support
import capacity_calc  # noqa: E402
import check_artifacts  # noqa: E402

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


class SpeedTests(unittest.TestCase):
    def test_skill_records_stage_times(self):
        skill = text(SKILL / "SKILL.md")
        self.assertIn("Record when each stage starts and ends, in UTC, in `<out>/run.json`", skill)
        self.assertIn('python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>', skill)
        self.assertIn('python3 "<skill>/scripts/stage.py" end "<stage>" --out <out>', skill)
        self.assertIn("no time is written by hand", skill)
        self.assertIn('{"stages": [{"stage": "1 read", "start": "2026-11-15T07:44:00Z"', skill)

    def test_stage_1_runs_the_scan_first_and_treats_it_as_candidates(self):
        full = (SKILL / "references" / "full-report.md").read_text()
        stage = full[full.index("## 1. Read the code and infrastructure"):full.index("## 2.")]
        self.assertLess(stage.index('python3 "<skill>/scripts/scan_repo.py" <target> --out <out>'), stage.index("infra-review.md"))
        self.assertIn("places to look, not findings", stage)
        self.assertIn("read the code around each one and decide", stage)

    def test_default_run_is_a_decision_card_and_the_report_is_on_request(self):
        skill, reporting = text(SKILL / "SKILL.md"), text(SKILL / "references" / "reporting.md")
        self.assertIn("Unless the user asks for the full report or a costed plan, run stages 1 to 3 only and answer "
                      "with a decision card", skill)
        self.assertIn("--mode card", skill)
        self.assertIn("Every rule on evidence, provenance and ranges still applies", skill)
        self.assertIn('python3 "<skill>/scripts/compare_runs.py" <out>', skill)
        self.assertIn("For the full report, a costed plan or a scaling roadmap, read [full-report.md]", skill)
        full = text(SKILL / "references" / "full-report.md")
        for heading in ("## 4. Fetch live prices (full report only)", "## Report (full report only)",
                        "## 5. Produce an ordered plan with cost per step (full report only)"):
            self.assertIn(heading, full)
        self.assertIn("written only when the user asks for the full report or a costed plan", reporting)
        self.assertIn("an offer of the full report", reporting)

    def test_card_rules_match_the_checker(self):
        import check_artifacts
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn(f"Each card is at most {check_artifacts.MAX_CARD_WORDS} words", reporting)
        for decision in check_artifacts.DECISIONS:
            self.assertIn(f"`{decision}`", reporting)
        for label in ("Why", "Change", "Cost", "Check first", "Next limit after this", "Since last run"):
            self.assertIn(f"- **{label}:**", reporting)
        self.assertIn("has an assumed input whose range spans the target", reporting)
        self.assertIn("Every modelled component stays under the warn level", reporting)

    def test_card_example_in_the_document_passes_the_checker(self):
        import json
        import shutil
        import tempfile
        from pathlib import Path
        import check_artifacts
        import decision_card
        raw = (SKILL / "SKILL.md").read_text()
        document = json.loads(raw.rsplit("```json\n", 1)[1].split("```")[0])
        example = decision_card.render(document)
        self.assertEqual(document["cards"][0]["check_first"]["method"], "live")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            shutil.copytree(support.FIXTURES / "docker_postgres" / "artifacts", out)
            support.edit_json(out / "model.json", lambda m: m.update(target="100x"))
            support.refresh_capacity(out)
            (out / "plan.json").unlink()  # a default run has no plan for the card to agree with
            (out / "decision.json").write_text(json.dumps(document))
            (out / "decision.md").write_text(example)
            repo = support.FIXTURES / "docker_postgres" / "repo"
            code, _, _ = support.run_main(check_artifacts.main, ["--repo", str(repo), "--out", str(out), "--mode", "card",
                                                                  "--since", support.SINCE])
            self.assertEqual(json.loads((out / "checks.json").read_text())["failures"], [])
            self.assertEqual(code, 0)

    def test_price_fetcher_never_stands_in_for_a_price(self):
        pricing = text(SKILL / "references" / "pricing.md")
        self.assertIn('python3 "<skill>/scripts/fetch_prices.py" --provider aws', pricing)
        self.assertIn('python3 "<skill>/scripts/fetch_prices.py" --provider azure', pricing)
        self.assertIn('python3 "<skill>/scripts/fetch_prices.py" --url <official URL>', pricing)
        self.assertIn("never hash a page by hand", pricing)
        self.assertIn("record that blocker and leave the price `null`", pricing)

    def test_ci_workflows_are_read_only_when_they_build_or_deploy(self):
        review = text(SKILL / "references" / "infra-review.md")
        self.assertIn("only when it builds, deploys or sets runtime resources", review)
        self.assertIn("`ci_non_deploy_files`", review)
        self.assertIn("`ci-non-deploy`", review)


class PlausibilityTests(unittest.TestCase):
    """Rules added after a run passed every check with an unusable card and an implausible plan."""

    def test_card_language(self):
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("call a component by its `label` in `model.json`", reporting)
        self.assertIn("break points are in active users only, to two significant figures", reporting)
        self.assertIn("No rps or other rate anywhere on the card", reporting)
        self.assertIn("A storage limit is given in GB", reporting)

    def test_card_agrees_with_the_plan_and_measures_first_when_the_model_fails_today(self):
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("the first card and step 1 are the same change", reporting)
        self.assertIn("The low end of the first failure's range is at or below today's load", reporting)
        self.assertIn("never a load test, and the threshold that confirms or clears the problem", reporting)

    def test_limits_follow_from_evidence_and_capacity_is_paid_for(self):
        schema = text(SKILL / "references" / "model-schema.md")
        self.assertIn("fails a limit that claims code evidence its quotes do not contain", schema)
        for word in ("`limit_factors`", "`limit_basis`", "`source_url`", "`checked`", "`provided_by`",
                     "`units_per_host`", "`existing_count`", "`price_ref`"):
            self.assertIn(word, schema)
        self.assertIn("A card cites a file only for an `evidence` limit", schema)
        self.assertIn("times 730 for an hourly price", schema)


if __name__ == "__main__":
    unittest.main()


class PathTests(unittest.TestCase):
    """Commands must work from <target>: scripts by <skill>, artifacts by <out>."""
    DOCS = (SKILL / "SKILL.md", *sorted((SKILL / "references").glob("*.md")))

    def test_skill_defines_skill_and_out(self):
        skill = text(SKILL / "SKILL.md")
        head = skill[:skill.index("## Default run")]
        self.assertIn("`<skill>` is the directory that holds this `SKILL.md`", head)
        self.assertIn("`<out>` is `<target>/.scale-plan/<UTC timestamp>`", head)

    def test_every_command_runs_scripts_from_skill(self):
        for path in self.DOCS:
            body = path.read_text()
            with self.subTest(file=path.name):
                self.assertNotRegex(body, r"python3\s+scripts/")
                for command in re.findall(r"python3 [^`]*", body):
                    self.assertTrue(command.startswith('python3 "<skill>/scripts/'), command)

    def test_artifacts_are_passed_by_out_path(self):
        for path in self.DOCS:
            for command in re.findall(r"python3 \"<skill>/scripts/(?:capacity_calc|check_prices)\.py\"[^`]*", path.read_text()):
                with self.subTest(file=path.name, command=command):
                    for name in re.findall(r"(?<![\w/>.])(model|capacity|plan|prices|next)\.json", command):
                        self.fail(f"{name}.json without <out>/ in {command}")
        skill = (SKILL / "SKILL.md").read_text()
        for artifact in ("<out>/model.json", "<out>/capacity.json", "<out>/next.json"):
            self.assertIn(artifact, skill)
        full = (SKILL / "references" / "full-report.md").read_text()
        for artifact in ("<out>/model.json", "<out>/capacity.json", "<out>/plan.json", "<out>/prices.json"):
            self.assertIn(artifact, full)


class FastPathTests(unittest.TestCase):
    """A default card run reads SKILL.md alone: its model shape must be valid and its card template exact."""

    def section(self):
        skill = (SKILL / "SKILL.md").read_text()
        start = skill.index("### Default card fast-path")
        end = re.search(r"\n## (?!Decision:)", skill[start:])  # the card template's heading is not a section
        return skill[start:start + end.start() if end else len(skill)]

    def test_example_model_passes_the_calculator_and_the_limit_check(self):
        section = self.section()
        block = section[section.index("```json\n") + 8:]
        model = json.loads(block[:block.index("```")])
        for key in ("name", "target", "baseline", "components"):
            self.assertIn(key, model)
        for key in ("label", "type", "limit", "limit_basis", "limit_factors", "per_request", "hold_ms", "ranges",
                    "evidence"):
            self.assertIn(key, model["components"][0])
        self.assertEqual(capacity_calc.analyze(model)["first_failure"]["component"], "app db pool")
        self.assertEqual(check_artifacts.check_limits(model), [])
        self.assertEqual(check_artifacts.check_labels(model), [])

    def test_card_template_is_six_lines_in_the_checker_order(self):
        section = self.section()
        import decision_card
        document = json.loads(section.rsplit("```json\n", 1)[1].split("```")[0])
        lines = decision_card.render(document).splitlines()
        self.assertEqual(lines[0], "## Decision: change a setting")
        self.assertEqual([line.partition(":**")[0] for line in lines[1:]],
                         ["- **Why", "- **Change", "- **Cost", "- **Check first", "- **Next limit after this"])

    def test_default_run_starts_from_the_bootstrap_and_the_draft(self):
        section = " ".join(self.section().split())
        self.assertIn('python3 "<skill>/scripts/scan_repo.py" <target> --out <out> --bootstrap --brief', section)
        self.assertIn("--emit-card <out>/decision.draft.json > <out>/capacity.json", section)
        self.assertIn('python3 "<skill>/scripts/decision_card.py" <out>/decision.json', section)
        self.assertIn("--plan <out>/next.json", section)
        reporting = text(SKILL / "references" / "reporting.md")
        self.assertIn("Start from the draft `capacity_calc.py --emit-card <out>/decision.draft.json` writes", reporting)
        self.assertIn("requires an exact match with the rendered Markdown", reporting)

    def test_default_run_reads_the_long_references_only_when_needed(self):
        skill = text(SKILL / "SKILL.md")
        self.assertIn("only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs "
                      "more than one card", skill)
