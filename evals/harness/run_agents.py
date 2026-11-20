#!/usr/bin/env python3
"""Evaluation harness for the system-design-from-code skill across Codex, OpenCode and Antigravity.

Lives in evals/harness/, outside the skill package; only the skill package
(<repo>/system-design-from-code/) is copied into with-skill trials or installed.

Commands:
  inventory  Freeze a source manifest and infrastructure inventory (no model call).
  read       Print a file range with a verifiable read receipt (for agents' tool use).
  check-prices  Verify prices.json entries against fetched pricing pages.
  preflight  Probe CLIs, pinned models and skill isolation (no model call).
  run        One pipeline: --agent X or --topology team, one --condition.
  benchmark  Matched with/without pairs under call, time and token limits.
  report     Rebuild USAGE and COMPARISON reports from a campaign directory.
  holdout-report  Per-case held-out results and the pre-registered gate decision.
  import     Attach a manually captured raw stream as a labeled import.
  install    Stage the skill into a workspace's agent discovery folders.

Standard library only. Campaigns default to system-design-from-code-workspace/.
"""
from __future__ import annotations

import argparse
import difflib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scale_agents import adapters, evidence, reports, runner, sandbox  # noqa: E402

INSTALL_DIRS = {"codex": ".agents/skills", "antigravity": ".agents/skills", "opencode": ".opencode/skills"}


def _campaign_dir(output: str | None, prefix: str) -> Path:
    if output:
        return Path(output)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path.cwd() / "system-design-from-code-workspace" / f"{prefix}-{stamp}"


def _limits(args) -> dict:
    return {"max_calls": args.max_calls, "max_seconds": args.max_seconds, "max_tokens": args.max_tokens,
            "call_timeout": args.call_timeout, "concurrency": args.concurrency}


def _common(parser, campaign=True):
    parser.add_argument("--repo", required=True, help="target repository (never modified)")
    parser.add_argument("--output", help="new campaign directory (default: ./system-design-from-code-workspace/<id>)")
    parser.add_argument("--models", help="JSON file pinning a model per adapter, e.g. {\"antigravity\": \"...\"}")
    parser.add_argument("--task", required=True, help="task JSON: prompt, prices, optional expected")
    if campaign:
        parser.add_argument("--mode", choices=("native", "packet"), default="native",
                            help="packet = labeled instruction-ablation with prompt-delivered source")
        parser.add_argument("--max-calls", type=int, default=runner.DEFAULT_LIMITS["max_calls"])
        parser.add_argument("--max-seconds", type=int, default=runner.DEFAULT_LIMITS["max_seconds"])
        parser.add_argument("--max-tokens", type=int, default=runner.DEFAULT_LIMITS["max_tokens"],
                            help="soft scheduling threshold on observed reported tokens")
        parser.add_argument("--call-timeout", type=int, default=runner.DEFAULT_LIMITS["call_timeout"])
        parser.add_argument("--concurrency", type=int, default=runner.DEFAULT_LIMITS["concurrency"])
        parser.add_argument("--seed", type=int, default=20261112)


def cmd_inventory(args):
    source = evidence.manifest(args.repo)
    inventory = evidence.infrastructure_inventory(args.repo, source)
    out = Path(args.output)
    evidence.write_json(out / "source-manifest.json", source)
    evidence.write_json(out / "infra-inventory.json", inventory)
    print(json.dumps({"files": len(source["files"]), "infra_files": len(inventory["files"]),
                      "unresolved_references": sum(r["status"] == "unresolved" for r in inventory["references"]),
                      "status": inventory["status"], "output": str(out)}, indent=2))


def cmd_read(args):
    print(json.dumps(evidence.read_source(args.repo, args.path, args.start, args.end)))


def cmd_check_prices(args):
    prices = runner.normalise_prices(json.loads(Path(args.prices).read_text()))
    result = evidence.price_coverage(prices, args.since, args.captures)
    for entry in result["entries"]:
        print(f"{entry.get('id')}: {entry['status']} {'; '.join(entry['evidence_errors'])}".rstrip())
    print(f"overall: {result['status']}")
    return 0 if result["status"] == "complete" else 1


def _sandbox(args):
    """The trial sandbox the flags ask for, or None to run agents on the host."""
    return sandbox.DockerSandbox(args.sandbox_image) if getattr(args, "sandbox", "none") == "docker" else None


def _sandbox_flags(parser):
    parser.add_argument("--sandbox", choices=("none", "docker"), default="none",
                        help="docker: run each trial in a container that mounts only its workspace")
    parser.add_argument("--sandbox-image", default=sandbox.IMAGE,
                        help=f"image with python3 and a Linux agent CLI (default {sandbox.IMAGE})")


def cmd_preflight(args):
    report = runner.preflight(args.models, args.agents.split(","), live=args.live,
                              keep=Path(args.output) / "live-probes", sandbox=_sandbox(args))
    out = Path(args.output)
    evidence.write_json(out / "preflight.json", report)
    for adapter, info in report["adapters"].items():
        status = "ready" if info["ready"] else "blocked: " + "; ".join(info["blockers"])
        print(f"{adapter}: {info['model']} ({info['version']}) isolation={info['isolation']['status']} -> {status}")
    print(report["note"])


def _execute(args, schedule, agents):
    out = _campaign_dir(args.output, "campaign")
    campaign = runner.freeze(out, args.repo, args.task, args.models, _limits(args), args.seed, args.mode,
                             schedule, agents, sandbox=_sandbox(args))
    print(f"campaign: {campaign.root}", file=sys.stderr)
    runner.Runner(campaign).run_schedule(args.mode)
    result = reports.comparison(campaign.root)
    print((campaign.root / "COMPARISON.md").read_text())
    return result


def cmd_run(args):
    if bool(args.agent) == (args.topology == "team"):
        sys.exit("choose exactly one of --agent or --topology team")
    topology = "team" if args.topology == "team" else f"solo:{args.agent}"
    schedule = runner.build_schedule([args.agent] if args.agent else [], topology == "team", 1, args.seed,
                                     [args.condition])
    agents = sorted({t["adapter"] for p in schedule for r in p["runs"] for t in r["tasks"]})
    _execute(args, schedule, agents)


def cmd_benchmark(args):
    if args.resume:
        campaign = runner.Campaign(args.resume)
        runner.resume(campaign)
        for item in args.retry or []:
            run_id, task_id = item.split("/", 1)
            print("retry scheduled:", runner.add_retry(campaign, run_id, task_id), file=sys.stderr)
        for key in ("max_calls", "max_seconds", "max_tokens", "call_timeout", "concurrency"):
            if getattr(args, key) != runner.DEFAULT_LIMITS[key]:
                campaign.manifest["limits"][key] = getattr(args, key)
        campaign.manifest["stop_reason"] = None
        campaign.save_manifest()
        runner.Runner(campaign).run_schedule(campaign.manifest["mode"])
        reports.comparison(campaign.root)
        print((campaign.root / "COMPARISON.md").read_text())
        return
    if not (args.repo and args.task):
        sys.exit("--repo and --task are required unless --resume is given")
    agents = [a for a in args.agents.split(",") if a]
    schedule = runner.build_schedule(agents, not args.no_team, args.repeats, args.seed, ["with_skill", "without_skill"])
    needed = sorted({t["adapter"] for p in schedule for r in p["runs"] for t in r["tasks"]})
    _execute(args, schedule, needed)


def cmd_report(args):
    reports.comparison(args.campaign)
    print((Path(args.campaign) / "COMPARISON.md").read_text())


def cmd_holdout_report(args):
    campaigns = {}
    for item in args.campaign:
        case, sep, path = item.partition("=")
        if not sep or not case or not path:
            raise ValueError(f"--campaign {item!r} is not CASE=DIR")
        campaigns[case] = Path(path)
    frozen = json.loads(Path(args.frozen).read_text())
    result = reports.holdout(campaigns, frozen)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    evidence.write_json(out / "HOLDOUT.json", result)
    (out / "HOLDOUT.md").write_text(reports.render_holdout(result))
    print((out / "HOLDOUT.md").read_text())


def cmd_import(args):
    campaign = runner.Campaign(args.campaign)
    run_dir = campaign.root / "runs" / "imported"
    task_dir = run_dir / "tasks" / args.task_id
    if task_dir.exists():
        sys.exit(f"task already imported: {args.task_id}")
    raw = Path(args.raw).read_text(errors="replace")
    stderr = Path(args.stderr).read_text(errors="replace") if args.stderr else ""
    parsed = adapters.parse_output(args.adapter, raw, stderr, args.exit_code)
    task_dir.mkdir(parents=True)
    shutil.copy2(args.raw, task_dir / "stdout.jsonl")
    run_file = run_dir / "run.json"
    run = evidence.read_json(run_file) if run_file.exists() else {
        "run_id": "imported", "pair_id": "imported", "topology": "manual_import", "condition": "manual_import",
        "repeat": 0, "tasks": []}
    run["tasks"].append({"task_id": args.task_id, "role": "import", "adapter": args.adapter, "deps": []})
    evidence.write_json(run_file, run)
    evidence.write_json(task_dir / "result.json", {
        "identity": {"task_id": args.task_id, "adapter": args.adapter, "model_reported": parsed["model"],
                     "source": "manual_import"},
        "time": {"started_at": None, "ended_at": None, "wall_seconds": None, "time_to_first_output_seconds": None},
        "outcome": {"state": parsed["status"], "terminal_status": parsed["terminal_status"],
                    "failure_category": parsed["failure_category"], "errors": parsed["errors"][:20]},
        "usage": parsed["usage"], "note": "Imported stream: not proof of CLI execution or enforced isolation."})
    campaign.set_state("imported", args.task_id, parsed["status"], source="manual_import")
    print(json.dumps({"task_id": args.task_id, "status": parsed["status"],
                      "total_tokens": parsed["usage"]["total_tokens"]}, indent=2))


def cmd_install(args):
    workspace = Path(args.workspace).resolve()
    for agent in args.agents.split(","):
        target = workspace / INSTALL_DIRS[adapters._adapter(agent)] / runner.SKILL_NAME
        if target.exists():
            old = {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts}
            new = {p.relative_to(runner.SKILL_ROOT).as_posix(): p.read_bytes() for p in runner.skill_files()}
            if old == new:
                print(f"{agent}: {target} already current")
                continue
            for name in sorted(set(old) | set(new)):
                if old.get(name) != new.get(name):
                    a = old.get(name, b"").decode(errors="replace").splitlines()
                    b = new.get(name, b"").decode(errors="replace").splitlines()
                    sys.stdout.writelines(line + "\n" for line in difflib.unified_diff(
                        a, b, f"installed/{name}", f"package/{name}", lineterm="", n=1))
            if not args.replace:
                print(f"{agent}: {target} differs; rerun with --replace to update it")
                continue
            shutil.rmtree(target)
        runner.copy_skill(target)
        print(f"{agent}: installed {target}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("inventory", help="source manifest and infrastructure inventory")
    p.add_argument("--repo", required=True)
    p.add_argument("--output", required=True)
    p.set_defaults(func=cmd_inventory)

    p = sub.add_parser("read", help="file range plus read receipt as JSON")
    p.add_argument("--repo", required=True)
    p.add_argument("--path", required=True)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--end", type=int)
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("check-prices", help="verify prices.json against captured pages")
    p.add_argument("--prices", required=True)
    p.add_argument("--captures", required=True, help="directory holding the fetched pricing page files")
    p.add_argument("--since", required=True, help="ISO time the pages must postdate (campaign/run start)")
    p.set_defaults(func=cmd_check_prices)

    p = sub.add_parser("preflight", help="CLI, model and isolation checks without model calls")
    p.add_argument("--output", required=True)
    p.add_argument("--models")
    p.add_argument("--agents", default=",".join(adapters.ADAPTERS))
    p.add_argument("--repo")
    p.add_argument("--task")
    p.add_argument("--live", action="store_true", help="one tiny real call per adapter to verify event/usage shape")
    _sandbox_flags(p)
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("run", help="one pipeline in a new campaign")
    _common(p)
    p.add_argument("--agent", choices=adapters.ADAPTERS)
    p.add_argument("--topology", choices=("solo", "team"), default="solo")
    p.add_argument("--condition", choices=("with_skill", "without_skill"), required=True)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("benchmark", help="matched with/without pairs")
    p.add_argument("--repo")
    p.add_argument("--output")
    p.add_argument("--models")
    p.add_argument("--task")
    p.add_argument("--resume", help="existing campaign directory; completed tasks are never rerun")
    p.add_argument("--retry", action="append", help="with --resume: RUN_ID/TASK_ID of a failed task to run as a new attempt")
    p.add_argument("--agents", default=",".join(adapters.ADAPTERS), help="solo adapters to pair")
    p.add_argument("--no-team", action="store_true", help="skip the mixed-team pair")
    p.add_argument("--repeats", type=int, default=1)
    for flag, key in (("--max-calls", "max_calls"), ("--max-seconds", "max_seconds"), ("--max-tokens", "max_tokens"),
                      ("--call-timeout", "call_timeout"), ("--concurrency", "concurrency")):
        p.add_argument(flag, type=int, default=runner.DEFAULT_LIMITS[key])
    p.add_argument("--seed", type=int, default=20261112)
    p.add_argument("--mode", choices=("native", "packet"), default="native")
    _sandbox_flags(p)
    p.set_defaults(func=cmd_benchmark)

    p = sub.add_parser("report", help="rebuild reports")
    p.add_argument("--campaign", required=True)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("holdout-report", help="per-case held-out results and the pre-registered gate decision")
    p.add_argument("--campaign", action="append", required=True, metavar="CASE=DIR", help="one per held-out case")
    p.add_argument("--frozen", required=True, help="evals/holdout/FROZEN.json")
    p.add_argument("--output", required=True)
    p.set_defaults(func=cmd_holdout_report)

    p = sub.add_parser("import", help="attach a manually captured raw stream")
    p.add_argument("--campaign", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--adapter", required=True, choices=adapters.ADAPTERS)
    p.add_argument("--raw", required=True)
    p.add_argument("--stderr")
    p.add_argument("--exit-code", type=int, default=0)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("install", help="stage the skill into a workspace")
    p.add_argument("--workspace", required=True)
    p.add_argument("--agents", default=",".join(adapters.ADAPTERS))
    p.add_argument("--replace", action="store_true")
    p.set_defaults(func=cmd_install)

    args = parser.parse_args(argv)
    try:
        code = args.func(args)
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return code or 0


if __name__ == "__main__":
    sys.exit(main())
