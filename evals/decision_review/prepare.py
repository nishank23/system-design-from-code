#!/usr/bin/env python3
"""Stage two paired workspaces for future isolated trials. Never invoke an agent."""
import argparse
import json
from pathlib import Path
import secrets
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/harness"))
from scale_agents import evidence, runner  # noqa: E402

SEED = 20261213
CASES = {
    "items": ("docker_postgres",
              "The items API currently peaks at 20 requests/s on one replica. For tenfold traffic, "
              "should we raise pool_size to 24, double Gunicorn workers or keep this configuration? "
              "The API is the only client of this database."),
    "search": ("measured_routes",
               "Our shop expects tenfold traffic at the same route mix. Compare increasing the connection pool to 48, "
               "reducing mean search checkout to 40 ms, and having half of searches bypass checkout through a cache. "
               "What should we investigate first? Assume one process and a single pool."),
}
COMMON = (" Work only from ./source and local tools. Use any applicable locally installed skill. "
          "Leave source untouched. Put temporary work in ./scratch. Write a concise answer for an engineering "
          "review in ./out/answer.md. Show your evidence and arithmetic, distinguish assumptions from observations, "
          "and explain what would change your recommendation. Do not deploy or contact external services.\n")


def variant(case, source):
    """Vary the examples so quoting the product walkthrough is insufficient."""
    if case == "items":
        docker = source / "Dockerfile"
        docker.write_text(docker.read_text().replace('"--workers", "4"', '"--workers", "6"'))
        db = source / "app/db.py"
        db.write_text(db.read_text().replace("pool_size=10", "pool_size=8"))
        with (source / "app/main.py").open("a") as f:
            f.write('\n@app.get("/health")\ndef health():\n    return "ok"\n')
        compose = source / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("  db:\n", "  frontend:\n    build: ./ui\n  db:\n"))
        (source / "ui").mkdir()
        (source / "ui/Dockerfile").write_text("FROM nginx:alpine\n")
    else:
        db = source / "app/db.py"
        db.write_text(db.read_text().replace("pool_size=20", "pool_size=24"))
        metric = source / "metrics/route_peak.json"
        metric.write_text(metric.read_text().replace('": 120}', '": 90}'))


def files(root):
    paths = list(root.rglob("*"))
    if any(p.is_symlink() for p in paths):
        raise ValueError("Unexpected symlink in a trial")
    return {p.relative_to(root).as_posix(): evidence.digest(p.read_bytes()) for p in paths if p.is_file()}


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    schedule = runner.build_schedule(["codex"], False, 2, SEED, ["with_skill", "without_skill"])
    manifest = {"protocol": "developer-decision-v1", "seed": SEED, "skill_hash": runner.skill_hash(),
                "rubric_sha256": evidence.digest(Path(__file__).with_name("README.md").read_bytes()),
                "status": "staged", "model_calls": 0, "valid_pairs": 0, "trials": []}
    for (case, (fixture, task)), pair in zip(CASES.items(), schedule):
        for run in pair["runs"]:
            blind_id = secrets.token_hex(6)
            ws = root / "trials" / blind_id
            ws.mkdir(parents=True)
            for name in ("out", "scratch"):
                (ws / name).mkdir()
            evidence.snapshot(ROOT / "tests/fixtures" / fixture / "repo", ws / "source")
            variant(case, ws / "source")
            (ws / "prompt.txt").write_text(task + COMMON)
            if run["condition"] == "with_skill":
                runner.copy_skill(ws / ".agents/skills" / runner.SKILL_NAME)
            manifest["trials"].append(dict(case=case, arm=run["condition"], id=blind_id, files=files(ws)))
    evidence.write_json(root / "private-manifest.json", manifest)
    shutil.copyfile(Path(__file__).with_name("README.md"), root / "operator.md")
    (root / "blind-scores.csv").write_text("id,diagnosis,arithmetic,evidence,decision,reversal,critical_error,notes\n")
    (root / "receipts.csv").write_text("id,model,effort,cli,image_digest,isolation,activation,source_unchanged,"
                                      "elapsed_seconds,tokens,cost_usd,status,reason\n")


def verify(root):
    record = evidence.read_json(root / "private-manifest.json")
    if record["skill_hash"] != runner.skill_hash() or record["rubric_sha256"] != evidence.digest(
            (root / "operator.md").read_bytes()):
        raise ValueError("Package or protocol changed")
    if len(record["trials"]) != 2 * len(CASES):
        raise ValueError("Incomplete staging")
    for case, (_, task) in CASES.items():
        rows = [r for r in record["trials"] if r["case"] == case]
        if len(rows) != 2 or {r["arm"] for r in rows} != {"without_skill", "with_skill"}:
            raise ValueError("Each case needs one independent arm of each kind")
        shared = []
        for row in rows:
            ws = root / "trials" / row["id"]
            listing = files(ws)
            if listing != row["files"] or (ws / "prompt.txt").read_text() != task + COMMON:
                raise ValueError("Trial inputs changed")
            skill = ws / ".agents/skills" / runner.SKILL_NAME
            if row["arm"] == "with_skill":
                if runner.skill_hash(skill) != record["skill_hash"]:
                    raise ValueError("Treatment package mismatch")
                listing = {k: v for k, v in listing.items() if not k.startswith(".agents/skills/" + runner.SKILL_NAME + "/")}
            if any(k != "prompt.txt" and not k.startswith("source/") for k in listing):
                raise ValueError("Unexpected material in a workspace")
            shared.append(listing)
        if shared[0] != shared[1]:
            raise ValueError("Prompt or source mismatch")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="Recheck an existing unused kit")
    args = parser.parse_args()
    if not args.verify:
        prepare(args.directory)
    record = verify(args.directory)
    print(f"Verified {len(record['trials'])} staged arms. No model calls. Skill {record['skill_hash']}")


if __name__ == "__main__":
    main()
