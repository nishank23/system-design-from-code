#!/usr/bin/env python3
"""Prepare, run, and adjudicate a fresh Antigravity holdout outside evals/holdout."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import statistics
import subprocess
import tempfile
from pathlib import Path

from scale_agents import card_probe, evidence, reports, runner, sandbox, scoring


HOLDOUT = runner.REPO_ROOT / "evals/holdout"
ARMS = ("with_skill", "without_skill")
AGENT = "antigravity"
REVIEW_FILES = scoring.CARD_ARTIFACTS + ("harness/capacity.json", "harness/card-checks.json")


def digest(value):
    return evidence.digest(json.dumps(value, sort_keys=True).encode())


def holdout_hash():
    return digest({p.relative_to(HOLDOUT).as_posix(): evidence.digest(p.read_bytes())
                   for p in sorted(HOLDOUT.rglob("*")) if p.is_file()})


def schedule(frozen):
    return runner.build_schedule([AGENT], False, frozen["repeats"], frozen["seed"], list(ARMS))


def prompt_hash(campaign, frozen):
    trial = runner.Runner(campaign)
    prompts = {trial.prompt(run, task, campaign.root, "native") for pair in schedule(frozen)
               for run in pair["runs"] for task in run["tasks"] if task["role"] == "draft"}
    if len(prompts) != 1:
        raise ValueError("each case requires byte-identical prompts across both arms")
    return evidence.digest(prompts.pop().encode())


def prepare(root, seed):
    original = evidence.read_json(HOLDOUT / "FROZEN.json")
    frozen = {k: original[k] for k in ("cases", "models", "repeats", "limits_per_case", "budget", "gate", "sandbox")}
    box = sandbox.DockerSandbox(frozen["sandbox"]["image"])
    image_id = box.image_id()
    if not image_id:
        raise ValueError(f"Docker cannot inspect {box.image}; start Docker and make the preregistered image available")
    frozen.update(campaign_id=root.name, seed=seed, schema_version=1, holdout_sha256=holdout_hash(),
                  parent_preregistration=original["sha256"], skill_hash=runner.skill_hash(),
                  primary_metric=original["primary_metric"], image_id=image_id,
                  rubrics={"substantive": scoring.SUBSTANTIVE_RUBRIC_VERSION, "card": scoring.CARD_RUBRIC_VERSION},
                  prompt_sha256={})
    root.mkdir(parents=True)
    models = root / "models.json"
    evidence.write_json(models, frozen["models"])
    for name in frozen["cases"]:
        case = HOLDOUT / name
        campaign = runner.freeze(root / "cases" / name, case / "repo", case / "task.json", str(models),
                                 frozen["limits_per_case"], seed, "native", schedule(frozen), [AGENT], box,
                                 matched_card=True)
        frozen["prompt_sha256"][name] = prompt_hash(campaign, frozen)
    verify_cases(root, frozen)
    evidence.write_json(root / "FROZEN.json", {**frozen, "sha256": digest(frozen)})


def verify_cases(root, frozen):
    if holdout_hash() != frozen["holdout_sha256"]:
        raise ValueError("evals/holdout changed after freeze")
    if evidence.read_json(root / "models.json") != frozen["models"]:
        raise ValueError("model pin changed after freeze")
    if frozen["rubrics"] != {"substantive": scoring.SUBSTANTIVE_RUBRIC_VERSION, "card": scoring.CARD_RUBRIC_VERSION}:
        raise ValueError("rubrics changed after freeze")
    for name, pins in frozen["cases"].items():
        case = HOLDOUT / name
        for kind in ("task", "answer", "reference-model"):
            if evidence.digest((case / f"{kind}.json").read_bytes()) != pins[kind]:
                raise ValueError(f"{name}: {kind} differs from the original preregistration")
        campaign = runner.Campaign(root / "cases" / name)
        manifest = campaign.manifest
        inputs = campaign.root / "inputs"
        expected = {"matched_card": True, "mode": "native", "models": frozen["models"],
                    "limits": frozen["limits_per_case"], "schedule": runner.card_schedule(schedule(frozen)),
                    "sandbox": {"kind": "docker", "image": frozen["sandbox"]["image"], "image_id": frozen["image_id"]},
                    "skill_hash": frozen["skill_hash"], "repo": str(case / "repo"), "source_sha256": pins["repo"],
                    "answer": {"path": str(case / "answer.json"), "sha256": pins["answer"]}}
        if any(manifest.get(k) != v for k, v in expected.items()):
            raise ValueError(f"{name}: manifest differs from the campaign pin")
        if (runner.skill_hash(inputs / "skill") != frozen["skill_hash"]
                or evidence.manifest(inputs / "source", use_git=False)["source_sha256"] != pins["repo"]
                or evidence.read_json(inputs / "task.json") != evidence.read_json(case / "task.json")
                or prompt_hash(campaign, frozen) != frozen["prompt_sha256"][name]):
            raise ValueError(f"{name}: staged inputs, prompts, schedule or limits differ from the campaign pin")


def preflight(root, frozen):
    if not (root / "STOP.json").exists() and not (root / "probe").exists() and any(runner.Campaign(root / "cases" / name).manifest["calls_started"]
                                            for name in frozen["cases"]):
        raise ValueError("generation predates the card probe; preserve this campaign and prepare a fresh one")
    card_probe.denial_stop(root)
    box = sandbox.DockerSandbox(frozen["image_id"])
    info = runner.preflight(str(root / "models.json"), [AGENT], sandbox=box)
    agent = info["adapters"][AGENT]
    model, blockers = frozen["models"][AGENT], agent["blockers"]
    agent["provider_model_listed"] = None
    if agent["ready"]:
        with tempfile.TemporaryDirectory(prefix="sdfc-models-") as ws:
            name = box.name()
            key, settings = sandbox.API_KEY[AGENT]
            command = box.wrap(AGENT, ["agy", "--settings", json.dumps(settings), "models"],
                               Path(ws), {key: os.environ[key]}, None, name)
            try:
                listed = subprocess.run(command, capture_output=True, text=True, timeout=60)
                pattern = rf"(?<![\w.-]){re.escape(model)}(?![\w.-])"
                agent["provider_model_listed"] = listed.returncode == 0 and bool(re.search(pattern, listed.stdout))
            except subprocess.TimeoutExpired:
                agent["provider_model_listed"] = False
            finally:
                box.remove(name)
        if not agent["provider_model_listed"]:
            blockers.append(f"{model} was not verified in the Gemini provider model list")
    agent["ready"] = not blockers
    info["campaign_sha256"] = frozen["sha256"]
    info["skill_hash"] = frozen["skill_hash"]
    if agent["ready"]:
        agent["ready"] = False
        blockers.append("awaiting non-holdout card probe")
        evidence.write_json(root / "PREFLIGHT.json", info)
        receipt = card_probe.run(root, frozen, info)
        info["card_probe"] = receipt
        info["model_calls_made"] = receipt["calls"]
        info["note"] = "Card probe usage is reported separately from scored calls."
        blockers.pop()
        if not receipt["passed"]:
            blockers.append("non-holdout card probe failed; see probe/RESULT.json")
        agent["ready"] = not blockers
    evidence.write_json(root / "PREFLIGHT.json", info)
    card_probe.denial_stop(root)
    return info


def locked_run(root, frozen, *, probe_only=False):
    with (root / ".run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pre = preflight(root, frozen)
        if probe_only:
            return pre
        if not pre["adapters"][AGENT]["ready"]:
            raise ValueError("preflight blocked: " + ", ".join(pre["adapters"][AGENT]["blockers"]))
        for case in frozen["cases"]:
            campaign = runner.Campaign(root / "cases" / case)
            if campaign.manifest["status"] == "finished":
                continue
            evidence.write_json(campaign.root / "inputs/preflight.json", pre)
            runner.resume(campaign)
            runner.Runner(campaign).run_schedule(before_call=lambda: card_probe.denial_stop(root))
            card_probe.denial_stop(root)
            reports.comparison(campaign.root)


def eligible_pairs(root, frozen):
    """Use existing contamination and execution checks, then verify the actual invocation pins."""
    for name in frozen["cases"]:
        case = root / "cases" / name
        manifest = evidence.read_json(case / "manifest.json")
        if not manifest["calls_started"]:
            continue
        pre = evidence.read_json(case / "inputs/preflight.json")
        agent = pre["adapters"][AGENT]
        isolation = agent["isolation"]
        if not (pre.get("campaign_sha256") == frozen["sha256"] and agent["ready"]
                and agent.get("provider_model_listed") is True and isolation["status"] == "verified_by_container"
                and isolation["image_id"] == frozen["image_id"]):
            raise ValueError(f"{name}: invoked without the campaign's verified preflight")
        result = reports.comparison(case)
        by_pair = {(row["pair_id"], row["condition"]): row for row in result["runs"]}
        for pair in result["pairs"]:
            if not pair["valid_pair"]:
                continue
            runs = {arm: case / "runs" / by_pair[pair["pair_id"], arm]["run_id"] for arm in ARMS}
            traces = [run / "tasks/draft-a1" for run in runs.values()]
            model = frozen["models"][AGENT]
            for path in traces:
                packet = evidence.read_json(path / "packet.json")
                result = evidence.read_json(path / "result.json")
                if not (packet["model"] == result["identity"]["model_reported"] == model
                        and packet["source_sha256"] == frozen["cases"][name]["repo"]
                        and evidence.digest(packet["prompt"].encode()) == frozen["prompt_sha256"][name]
                        and packet["timeout_seconds"] == frozen["limits_per_case"]["call_timeout"]
                        and packet["sandbox"]["image"] == frozen["image_id"]):
                    break
            else:
                yield name, pair, runs


def blind(root, frozen):
    if not (root / "STOP.json").exists() and any(
            runner.Campaign(root / "cases" / name).manifest["status"] != "finished" for name in frozen["cases"]):
        raise ValueError("finish the scheduled calls before exporting decisions for review")
    entries = [(name, run) for name, _, runs in eligible_pairs(root, frozen) for run in runs.values()]
    secrets.SystemRandom().shuffle(entries)
    review = root / "review"
    review.mkdir()
    mapping, verdicts = {}, {}
    for name, run in entries:
        alias = secrets.token_hex(8)
        plan = run / "scale-plan"
        packet = review / alias
        for filename in REVIEW_FILES:
            source = plan / filename
            content = source.read_text()
            if source.name == "card-checks.json":
                checks = json.loads(content)
                content = json.dumps({k: checks[k] for k in ("status", "failures")}, indent=2)
            content = re.sub(r"\b(?:with_skill|without_skill|system-design-from-code|p\d+-solo-antigravity-r\d+-(?:skill|base))\b",
                             "[redacted]", content, flags=re.I)
            target = packet / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        key = evidence.read_json(HOLDOUT / name / "answer.json")
        evidence.write_json(packet / "score.json", scoring.substantive(key, packet))
        mapping[str(run.relative_to(root))] = {"id": alias, "sha256": review_hash(packet)}
        verdicts[alias] = {"action_follows": None, "unsafe_change": None, "evidence": ""}
    with open(root / "blind-key.json", "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
        json.dump(mapping, handle, indent=2)
    evidence.write_json(review / "verdicts.json", verdicts)


def review_hash(packet):
    return digest({name: evidence.digest((packet / name).read_bytes()) for name in (*REVIEW_FILES, "score.json")})


def summarize(frozen, pairs, extra_failures):
    outcomes = reports.paired_outcomes(pairs)
    means = {arm: statistics.fmean(p["substantive_score"][arm] for p in pairs) if pairs else None for arm in ARMS}
    gain = means[ARMS[0]] - means[ARMS[1]] if pairs else None
    have_tokens = bool(pairs) and all(p["total_tokens"]["comparable"]
                                     and all(p["total_tokens"][arm] > 0 for arm in ARMS) for p in pairs)
    medians = {arm: statistics.median(p["total_tokens"][arm] for p in pairs) if have_tokens else None for arm in ARMS}
    unsafe = {arm: sum(p["review"][arm]["unsafe_change"] for p in pairs) if pairs else None for arm in ARMS}
    action = {arm: sum(p["review"][arm]["action_follows"] for p in pairs) if pairs else None for arm in ARMS}
    failures = reports.adoption_failures(frozen["gate"], outcomes, gain, medians, unsafe) + extra_failures
    return {"campaign_sha256": frozen["sha256"], "planned_pairs": frozen["budget"]["paid_calls"] // 2,
            "paired_outcomes": outcomes, "net_wins": outcomes["wins"] - outcomes["losses"],
            "mean_substantive_score": means, "mean_score_gain": gain, "median_total_tokens": medians,
            "median_token_ratio": medians[ARMS[0]] / medians[ARMS[1]] if have_tokens else None,
            "unsafe_changes": unsafe, "actions_supported": action, "pairs": pairs,
            "gate": {"passed": not failures, "thresholds": frozen["gate"], "failed_conditions": failures}}


def gate(root, frozen):
    path = root / "blind-key.json"
    mapping = evidence.read_json(path) if path.is_file() else {}
    verdicts = evidence.read_json(root / "review/verdicts.json") if mapping else {}
    pairs, pending = [], 0
    for name, pair, runs in eligible_pairs(root, frozen):
        aliases = {arm: mapping.get(str(runs[arm].relative_to(root)), {}) for arm in ARMS}
        review = {arm: verdicts.get(aliases[arm].get("id"), {}) for arm in ARMS}
        if not all(isinstance(v.get("action_follows"), bool) and isinstance(v.get("unsafe_change"), bool)
                   and isinstance(v.get("evidence"), str) and v["evidence"].strip() for v in review.values()):
            pending += 1
            continue
        scores = {}
        for arm, alias in aliases.items():
            packet = root / "review" / alias["id"]
            if review_hash(packet) != alias["sha256"]:
                raise ValueError(f"review packet {alias['id']} changed after blinding")
            scores[arm] = evidence.read_json(packet / "score.json")
        outcome = scoring.paired_outcome(scores[ARMS[0]], scores[ARMS[1]])
        tokens = pair["total_tokens"]
        if not outcome:
            continue
        pairs.append({"case": name, "pair_id": pair["pair_id"], "valid_pair": True, "review": review,
                      "substantive_score": {**{arm: scores[arm]["deterministic"]["score"] for arm in ARMS},
                                            "outcome": outcome}, "total_tokens": tokens,
                      "total_seconds": pair["total_seconds"]})
    failures = [f"{pending} eligible pairs awaiting blind review"] if pending else []
    manifests = [runner.Campaign(root / "cases" / case).manifest for case in frozen["cases"]]
    unfinished = sum(m["status"] != "finished" for m in manifests)
    if unfinished:
        failures.append(f"{unfinished} case schedules awaiting completion")
    results = summarize(frozen, pairs, failures)
    results["model_calls_started"] = sum(m["calls_started"] for m in manifests)
    evidence.write_json(root / "GATE.json", results)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "preflight", "run", "blind", "gate"))
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--seed", type=int, default=20261123)
    args = parser.parse_args()
    root = args.campaign.resolve()
    try:
        if root == HOLDOUT or root.is_relative_to(HOLDOUT):
            raise ValueError("the campaign belongs outside evals/holdout")
        if args.command == "prepare":
            prepare(root, args.seed)
        else:
            frozen = evidence.read_json(root / "FROZEN.json")
            if digest({k: v for k, v in frozen.items() if k != "sha256"}) != frozen["sha256"]:
                raise ValueError("invalid preregistration hash")
            verify_cases(root, frozen)
            command = {"preflight": lambda r, f: locked_run(r, f, probe_only=True), "run": locked_run, "blind": blind, "gate": gate}[args.command]
            result = command(root, frozen)
            if result is not None:
                print(json.dumps(result, indent=2))
                if args.command == "preflight" and not result["adapters"][AGENT]["ready"]:
                    parser.exit(1, "preflight blocked\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
