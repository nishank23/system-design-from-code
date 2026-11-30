#!/usr/bin/env python3
"""Record when a stage of the analysis starts and ends, in UTC, in <out>/run.json.

Usage:
  stage.py start NAME --out OUT
  stage.py end NAME --out OUT

`start` appends {"stage": NAME, "start": "<UTC time>"} to the stages list in OUT/run.json, creating
the file when it is missing. `end` adds "end" to the latest stage called NAME that has none. The
time is the clock when the command runs, so call it as each stage begins and finishes.
check_artifacts.py reports each duration from this file.

Exit 0 recorded, 2 when the stage cannot be started or ended or run.json cannot be read or
written. Standard library only.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def record(action, name, out, at=None):
    """Append or close one stage in out/run.json. Raises ValueError with the reason when it cannot."""
    path = Path(out) / "run.json"
    try:
        run = json.loads(path.read_text()) if path.is_file() else {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    stages = run.get("stages") if isinstance(run, dict) else None
    if not isinstance(run, dict) or not isinstance(stages, (list, type(None))):
        raise ValueError(f"{path} is not an object with a stages list")
    stages = run["stages"] = stages or []
    at = at or now()
    open_rows = [s for s in stages if isinstance(s, dict) and s.get("stage") == name and not s.get("end")]
    if action == "start":
        if open_rows:
            raise ValueError(f"stage '{name}' has started and not ended")
        stages.append({"stage": name, "start": at})
    else:
        if not open_rows:
            raise ValueError(f"stage '{name}' has not started or has already ended")
        open_rows[-1]["end"] = at
    try:
        Path(out).mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(run, indent=1) + "\n")
    except OSError as exc:
        raise ValueError(f"cannot write {path}: {exc}") from exc
    return at


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=("start", "end"))
    ap.add_argument("name", help='the stage, for example "1 read"')
    ap.add_argument("--out", required=True, help="run directory")
    args = ap.parse_args(argv)
    try:
        at = record(args.action, args.name, args.out)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{args.action} {args.name} {at}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
