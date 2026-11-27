"""The words a default card run must read: SKILL.md, every reference its default-run section sends the agent to
without a condition, and the output of each command the fast-path runs, on the docker_postgres fixture.

Card runs once used 150,000 to 410,000 tokens against a 40,000-token budget. Most of it was turns spent finding
rules the skill did not state where the agent looked first (the checker's source, model-schema.md, --help), so
the count below must stay at most half of what it was before the default run was compacted.
"""
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import support
import card_run as workflow

SKILL = support.SCRIPTS.parent
# Measured with read_words() on the skill before the default run was compacted (2026-11-20).
WORDS_BEFORE = 8387
CONDITIONAL = re.compile(r"\bonly (?:when|for|if)\b|full report|costed plan", re.I)


def words(text):
    return len(text.split())


def default_section(skill_text):
    start = skill_text.index("## Default run")
    end = re.search(r"\n## (?!Decision:)", skill_text[start + 1:])  # the card template's heading is not a section
    return skill_text[start:start + 1 + end.start() if end else len(skill_text)]


def must_read_references(skill_text):
    """Reference files the default-run section names in a sentence that sets no condition on reading them."""
    found = set()
    for sentence in re.split(r"(?<=[.;:])\s+|\n", default_section(skill_text)):
        if CONDITIONAL.search(sentence):
            continue
        found |= {name for name in re.findall(r"\b([\w-]+\.md)\b", sentence) if name != "SKILL.md"}
    return sorted(name for name in found if (SKILL / "references" / name).is_file())


def card_run(skill_text):
    """Run the documented fast path and return the text each command exposes."""
    read = {}
    commands = re.findall(r'scripts/card_run\.py" (\w+) --repo <target> --out <out>', default_section(skill_text))
    assert commands == ["start", "traffic", "draft", "finish"], commands
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "repo"
        shutil.copytree(support.FIXTURES / "docker_postgres" / "repo", repo)
        out = repo / ".scale-plan" / "20261120T090000Z"

        def run(command):
            code, stdout, stderr = support.run_main(workflow.main, [command, "--repo", str(repo), "--out", str(out)])
            assert code == 0, stdout + stderr
            read[f"card_run.py {command}"] = stdout + stderr

        run("start")
        run("traffic")
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        (out / "model.json").write_text(json.dumps(model))
        run("draft")
        (out / "next.json").write_text(json.dumps({"steps": [{"title": "raise the pool",
                                                              "changes": {"app DB connection pool": {"limit": 100}},
                                                              "monthly_cost_delta": None, "cost_status": "unknown"}]}))
        document = json.loads((out / "decision.draft.json").read_text())
        card = document["cards"][0]
        card["change"] = {"path": "app/db.py:6", "setting": "pool_size", "old": 10, "new": 25}
        card["check_first"].update(what="connections in use", source="pg_stat_activity", window="the daily peak",
                                   threshold={"operator": "above", "value": 35, "unit": "connections"})
        path = out / "decision.json"
        path.write_text(json.dumps(document))
        coverage = json.loads((out / "infra-coverage.json").read_text())
        for entry in coverage["files"]:  # the agent read the files its model cites
            entry["read_status"] = "complete"
        (out / "infra-coverage.json").write_text(json.dumps(coverage))
        run("finish")
        following = json.loads(path.read_text())["cards"][0]["next_limit"]
        assert (following["component"], following["break_point"], following["shortfall"]) == (
            "Postgres max_connections", "1250 rps", True), following
        stages = json.loads((out / "run.json").read_text())["stages"]
        assert [row["stage"] for row in stages if row.get("end")] == ["1 read", "2 traffic", "3 calculate"], stages
    return read


def read_words(skill_dir=SKILL):
    """(total, {source: words}) for a default card run."""
    skill_text = (skill_dir / "SKILL.md").read_text()
    parts = {"SKILL.md": words(skill_text)}
    for name in must_read_references(skill_text):
        parts[f"references/{name}"] = words((skill_dir / "references" / name).read_text())
    parts.update({name: words(text) for name, text in card_run(skill_text).items()})
    return sum(parts.values()), parts


class ReadBudgetTests(unittest.TestCase):
    def test_a_default_card_run_reads_at_most_half_the_words_it_did(self):
        total, parts = read_words()
        self.assertLessEqual(total, WORDS_BEFORE / 2, parts)


if __name__ == "__main__":
    total, parts = read_words()
    print(total, json.dumps(parts, indent=1))
