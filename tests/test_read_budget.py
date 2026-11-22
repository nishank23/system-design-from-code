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
import capacity_calc
import check_artifacts
import scan_repo
import decision_card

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


def scan_flags(skill_text):
    """The scan_repo.py flags the fast-path gives, after `<target>`."""
    command = re.search(r'scripts/scan_repo\.py" <target>([^`\n]*)', default_section(skill_text)).group(1)
    return [flag for flag in command.split() if flag != "<out>"]


def card_run(skill_text):
    """Run the fast-path on the docker_postgres fixture at 100x and return {source: text the agent reads}."""
    read = {}
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "repo"
        shutil.copytree(support.FIXTURES / "docker_postgres" / "repo", repo)
        out = repo / ".scale-plan" / "20261120T090000Z"
        out.mkdir(parents=True)
        flags = scan_flags(skill_text)
        argv = [str(repo)] + sum(([flag, str(out)] if flag == "--out" else [flag] for flag in flags), [])
        if "--out" not in flags:
            argv += ["--out", str(out)]
        code, text, err = support.run_main(scan_repo.main, argv)
        assert code == 0, err
        read["scan_repo.py"] = text
        model = support.artifact("docker_postgres", "model.json")
        model["target"] = "100x"
        (out / "model.json").write_text(json.dumps(model))
        code, text, err = support.run_main(capacity_calc.main, [str(out / "model.json"), "--format", "json",
                                                                "--emit-card", str(out / "decision.draft.json")])
        assert code == 0, err
        (out / "capacity.json").write_text(text)  # redirected to the file: not read
        read["capacity_calc.py --emit-card"] = err
        draft = (out / "decision.draft.json").read_text()
        read["decision.draft.json"] = draft
        (out / "next.json").write_text(json.dumps({"steps": [{"step": 1, "title": "raise the pool",
                                                              "changes": {"app DB connection pool": {"limit": 100}},
                                                              "monthly_cost_delta": 0}]}))
        code, text, err = support.run_main(capacity_calc.main, [str(out / "model.json"), "--plan",
                                                                str(out / "next.json")])
        assert code == 0, err
        read["capacity_calc.py --plan"] = text
        document = json.loads(draft)
        card = document["cards"][0]
        card["change"] = {"path": "app/db.py:6", "setting": "pool_size", "old": 10, "new": 25}
        card["check_first"].update(what="connections in use", source="pg_stat_activity", window="the daily peak",
                                   threshold={"operator": "above", "value": 35, "unit": "connections"})
        card["next_limit"] = {"component": "Postgres max_connections", "label": "database connection limit",
                              "status": "known", "break_point": "1250 rps", "shortfall": True}
        path = out / "decision.json"
        path.write_text(json.dumps(document))
        code, text, err = support.run_main(decision_card.main, [str(path)])
        assert code == 0, err
        read["decision_card.py"] = text + err
        code, text, err = support.run_main(check_artifacts.main, ["--repo", str(repo), "--out", str(out),
                                                                  "--mode", "card"])
        assert code == 0, text + err
        read["check_artifacts.py"] = text + err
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
