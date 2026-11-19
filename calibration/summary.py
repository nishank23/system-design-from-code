#!/usr/bin/env python3
"""Print every calibration result: prediction, measurement, ratio and verdict, then the overall pass rate.

Usage:
  calibration/summary.py [--results DIR]

Reads calibration/results/*.json as calibration/run.py writes them. The pass rate counts PASS among the
reliable results with a verdict of PASS or FAIL. INCONCLUSIVE results, and results run.py marked unreliable
(runs that disagree, or a busy host), are listed but not counted.

Each prediction's capacity.json is checked against calibration/predictions.sha256, written when the
predictions were made: a prediction edited after its measurement is marked CHANGED and makes the exit code 1.
A FAIL prints the "Wrong input:" line of calibration/<fixture>/diagnosis.md, or says none is written.
Standard library only.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOCK = HERE / "predictions.sha256"


def locked_hashes(lock=LOCK):
    """{repository-relative path: sha256} from the lock file; empty when there is none."""
    if not lock.is_file():
        return {}
    pairs = (line.split(None, 1) for line in lock.read_text().splitlines() if line.strip())
    return {path.strip(): digest for digest, path in pairs}


def prediction_state(source, hashes, root=ROOT):
    """"locked" when the file matches its recorded hash, "CHANGED" when it does not, "not locked" otherwise."""
    if source not in hashes:
        return "not locked"
    path = root / source
    if not path.is_file():
        return "CHANGED"
    return "locked" if hashlib.sha256(path.read_bytes()).hexdigest() == hashes[source] else "CHANGED"


def wrong_input(name, here=HERE):
    """The "Wrong input:" line of a fixture's diagnosis.md, or None."""
    path = here / name / "diagnosis.md"
    if not path.is_file():
        return None
    for line in path.read_text().splitlines():
        if line.lower().lstrip("*-_ ").startswith("wrong input"):
            return " ".join(line.replace("**", "").split())
    return None


def measured_text(measured):
    if measured.get("break_rate_rps") is None and measured.get("break_rate_at_least_rps"):
        return ">= " + fmt(measured["break_rate_at_least_rps"])
    return fmt(measured.get("break_rate_rps"))


def ratio_text(result):
    if result.get("ratio") is None and result.get("ratio_at_least"):
        return f">= {result['ratio_at_least']}x"
    return "-" if result.get("ratio") is None else f"{result['ratio']}x"


def fmt(value):
    return "-" if value is None else f"{value:,.0f}"


def summarise(results, hashes, here=HERE, root=ROOT):
    """(text lines, number of changed predictions)."""
    header = ("fixture", "first failure predicted", "predicted rps", "measured rps", "ratio", "verdict")
    rows, notes, changed = [], [], 0
    for result in results:
        predicted, measured = result.get("predicted") or {}, result.get("measured") or {}
        state = prediction_state(predicted.get("source", ""), hashes, root)
        changed += state == "CHANGED"
        verdict = result.get("verdict", "?") + (" (prediction CHANGED)" if state == "CHANGED" else "") \
            + ("" if result.get("reliable", True) else " (unreliable)")
        rows.append((result.get("fixture", "?"), str(predicted.get("component")), fmt(predicted.get("break_load")),
                     measured_text(measured), ratio_text(result),
                     verdict))
        for reason in result.get("unreliable_because") or []:
            notes.append(f"{result.get('fixture')}: unreliable, {reason}")
        if result.get("verdict") == "FAIL" and result.get("reliable", True):
            line = wrong_input(result.get("fixture", ""), here)
            notes.append(f"{result.get('fixture')}: {line or 'no diagnosis.md with a Wrong input line written yet'}")
    widths = [max(len(str(row[i])) for row in (header, *rows)) for i in range(len(header))]
    lines = ["  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in (header, *rows)]
    scored = [r for r in results if r.get("verdict") in ("PASS", "FAIL") and r.get("reliable", True)]
    passed = sum(r["verdict"] == "PASS" for r in scored)
    rate = f"{passed}/{len(scored)} ({passed / len(scored):.0%})" if scored else "no scored results"
    left_out = len(results) - len(scored)
    lines.append("")
    lines.append(f"Pass rate (within 2x): {rate}" + (f"; {left_out} inconclusive or unreliable, not counted"
                                                     if left_out else ""))
    if notes:
        lines.append("")
        lines += [f"Note: {note}" if ": unreliable, " in note else f"Miss: {note}" for note in notes]
    return lines, changed


def result_files(results):
    """The scored results run.py writes; steady.py's *.steady.json measurements are evidence, not results."""
    return sorted(p for p in results.glob("*.json") if not p.name.endswith(".steady.json"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results", default=str(HERE / "results"))
    args = ap.parse_args(argv)
    files = result_files(Path(args.results))
    if not files:
        print(f"no results in {args.results}; run calibration/run.py first", file=sys.stderr)
        return 2
    results = [json.loads(path.read_text()) for path in files]
    lines, changed = summarise(results, locked_hashes())
    print("\n".join(lines))
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
