#!/usr/bin/env python3
"""Turn a metrics export into a measured model.json baseline.

Usage:
  ingest_metrics.py ops/requests.csv --timestamp ts --count requests --bucket-seconds 60
  ingest_metrics.py ops/rate.json --timestamp time --rate rps --bucket-seconds 300 [--users dau]

The export is a CSV file with a header row, or a JSON file (``.json``) holding
a list of objects. ``--timestamp`` names the column with each bucket's start
(ISO 8601, or Unix seconds; a time without an offset is read as UTC). Name
the traffic column with exactly one of ``--count`` (requests in the bucket) or
``--rate`` (requests per second over the bucket). ``--bucket-seconds`` is the
bucket size. ``--users`` names a column of daily active users and adds
``baseline.users``. For a checked baseline the export must identify the workload
in a ``workload`` column or through ``--workload`` naming the scoped file,
directory or traffic column.

Prints JSON: ``peak_rps``, ``p95_rps``, ``p99_rps``, ``average_rps``,
``peak_to_average``, ``window_start``, ``window_end``, ``sample_count``, the ``gaps`` and
``rejected_rows`` it found, and a ``baseline`` block to paste into model.json
with status ``measured``, source ``<file>:<row range>``, and the observed series,
column mapping and window needed to replay the measurement. Rows are CSV line
numbers (the header is line 1) or 1-based JSON list positions. Run it from the
analysed repository with a repository-relative path so the source resolves.

Gaps and non-numeric rows are reported and left out; nothing is filled in or
interpolated. The peak is the busiest bucket's average rate, so a bucket longer
than one second understates the true per-second peak. Fewer than 24 hours of
observed buckets do not cover one daily cycle, so their maximum is not a peak:
``baseline`` is then null and ``peak_source.reason`` says why.
``p95_rps`` and ``p99_rps`` are nearest-rank percentiles of the observed bucket
rates (an observed value, never interpolated). A peak above 3x ``p99_rps`` gets
a warning naming its row as a possible one-off; ``baseline.load`` stays the peak.
With 100 or fewer buckets ``p99_rps`` is the peak, so that check cannot run and
a warning says so.
Exit 0 with a baseline, 1 when the export is refused as a peak source, 2 on
unusable input. Standard library only.
"""
import argparse
import csv
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DAY = 86400
SPACING_TOLERANCE = 0.1  # share of a bucket two neighbouring timestamps may drift before it is a gap or an error
ONE_OFF_RATIO = 3  # a peak above this many times p99_rps is flagged as a possible one-off


def fail(msg):
    raise ValueError(msg)


def _rows(path):
    """(row number, row dict) pairs. CSV: file line numbers; JSON: 1-based list positions."""
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
                fail(f"{path}: JSON export must be a list of objects")
            return list(enumerate(data, 1))
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            return [(reader.line_num, row) for row in reader]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, csv.Error) as e:
        fail(f"cannot read {path}: {e}")


def _number(value):
    """A finite, nonnegative number, or None. Booleans, blanks and text are not numbers."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value.strip() if isinstance(value, str) else value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _time(value):
    """An aware UTC datetime from ISO 8601 text or Unix seconds, or None."""
    seconds = _number(value)
    try:
        if seconds is not None:
            return datetime.fromtimestamp(seconds, timezone.utc)
        if not isinstance(value, str):
            return None
        text = value.strip()
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text)
    except (ValueError, OverflowError, OSError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _percentile(ordered, share):
    """Nearest-rank percentile of an ascending list: the smallest value with at least `share` of values at or below it."""
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1]


def ingest(path, timestamp, bucket_seconds, count=None, rate=None, users=None, workload=None, *, root=None):
    """Summarise one export. Raises ValueError on input that cannot be summarised."""
    if (count is None) == (rate is None):
        fail("name the traffic column with exactly one of --count or --rate")
    if isinstance(bucket_seconds, bool) or not isinstance(bucket_seconds, (int, float)) \
            or not math.isfinite(bucket_seconds) or bucket_seconds <= 0:
        fail("--bucket-seconds must be a positive number")
    path = Path(path)
    rows = _rows(root / path if root is not None else path)
    value_column = count if count is not None else rate
    for column in filter(None, (timestamp, value_column, users)):
        if not any(column in row for _, row in rows):
            fail(f"{path}: no column '{column}'")

    samples, rejected, user_values = [], [], []
    labeled = any("workload" in row for _, row in rows)
    workloads = set()
    for n, row in rows:
        moment, value = _time(row.get(timestamp)), _number(row.get(value_column))
        if moment is None:
            rejected.append({"row": n, "column": timestamp, "value": row.get(timestamp), "reason": "unreadable timestamp"})
        elif value is None:
            rejected.append({"row": n, "column": value_column, "value": row.get(value_column),
                             "reason": "not a nonnegative number"})
        else:
            if labeled:
                label = row.get("workload")
                if not isinstance(label, str) or not label.strip():
                    fail(f"{path}: row {n} has no workload label")
                workloads.add(label.strip())
            samples.append((moment, value / bucket_seconds if count is not None else value, n))
            if users is not None:
                active = _number(row.get(users))
                if active is None:
                    rejected.append({"row": n, "column": users, "value": row.get(users),
                                     "reason": "not a nonnegative number; row kept for traffic, left out of users"})
                else:
                    user_values.append(active)
    if not samples:
        fail(f"{path}: no row has a readable timestamp and a numeric '{value_column}'")
    if len(workloads) > 1:
        fail(f"{path}: export one workload at a time; found {', '.join(sorted(workloads))}")
    if workloads:
        label = workloads.pop()
        if workload is not None and workload != label:
            fail(f"{path}: observed workload is '{label}', not '{workload}'")
        workload = label
    elif workload is not None and workload not in path.parts and workload != path.stem and workload != value_column:
        fail(f"{path}: identify the workload by its export name, directory or traffic column, or export a workload label")

    samples.sort(key=lambda s: s[0])
    gaps = []
    for (before, _, row_before), (after, _, row_after) in zip(samples, samples[1:]):
        step = (after - before).total_seconds()
        if step == 0:
            fail(f"{path}: rows {row_before} and {row_after} share a timestamp; export one series, one row per bucket")
        if step < bucket_seconds * (1 - SPACING_TOLERANCE):
            fail(f"{path}: rows {row_before} and {row_after} are {step:g} s apart, less than --bucket-seconds "
                 f"{bucket_seconds:g}; the bucket size is wrong or series are mixed")
        if step > bucket_seconds * (1 + SPACING_TOLERANCE):
            gaps.append({"after_row": row_before, "before_row": row_after,
                         "start": _iso(before + timedelta(seconds=bucket_seconds)), "end": _iso(after),
                         "missing_seconds": step - bucket_seconds})

    rates = [r for _, r, _ in samples]
    peak_at, peak, peak_row = max(samples, key=lambda s: s[1])
    average = sum(rates) / len(rates)  # over observed buckets only; gaps are not counted as zero traffic
    ordered = sorted(rates)
    p95, p99 = _percentile(ordered, 0.95), _percentile(ordered, 0.99)
    ratio = peak / average if average > 0 else None
    start, end = samples[0][0], samples[-1][0] + timedelta(seconds=bucket_seconds)
    covered = len(samples) * bucket_seconds
    used = [n for _, _, n in samples]
    source = f"{path.as_posix()}:{min(used)}-{max(used)}"

    warnings = []
    if bucket_seconds > 1:
        warnings.append(f"Peak is the busiest {bucket_seconds:g} s bucket's average rate; "
                        "bursts inside a bucket are higher than peak_rps.")
    if gaps:
        warnings.append(f"{len(gaps)} gap(s) left unfilled; the true peak may lie inside one.")
    if rejected:
        warnings.append(f"{len(rejected)} row value(s) rejected and left out, not filled.")
    if len(samples) <= 100:  # nearest rank: the 99th percentile of 100 or fewer values is their maximum
        warnings.append(f"p99_rps equals the peak at {len(samples)} bucket(s), so the one-off check could not run; "
                        "export finer buckets (for example one-minute) for it.")
    if peak > ONE_OFF_RATIO * p99:
        warnings.append(f"peak_rps {peak:g} (row {peak_row}, {_iso(peak_at)}) is more than {ONE_OFF_RATIO}x p99_rps "
                        f"{p99:g}; that row may be a one-off. baseline.load is still the peak.")

    reason = None
    if covered < DAY:
        reason = (f"The export has {covered / 3600:.4g} hours of observed buckets ({_iso(start)} to {_iso(end)}); "
                  "under 24 hours does not cover one daily cycle, so its maximum is not a peak. "
                  "Export at least 24 hours, or model a named scenario with status 'assumed'.")
    elif peak == 0:
        reason = "Every observed bucket is 0, so the export shows no traffic to take a peak from."
    elif not workload:
        reason = "Identify the observed workload with a workload column or --workload naming the scoped export or traffic series."

    baseline = None
    if reason is None:
        observation = {"workload": workload,
                       "window_start": _iso(start), "window_end": _iso(end), "timestamp": timestamp,
                       "bucket_seconds": bucket_seconds, "count" if count is not None else "rate": value_column}
        baseline = {"load": peak, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                    "status": "measured", "source": source, "observation": observation}
        if users is not None:
            if not user_values or sum(user_values) == 0:
                fail(f"{path}: column '{users}' has no positive number to take active users from")
            active = sum(user_values) / len(user_values)
            # active_users * requests_per_user_per_day / 86400 * peak_to_average reproduces peak_rps.
            baseline["users"] = {"active_users": active, "requests_per_user_per_day": average * DAY / active,
                                 "peak_to_average": ratio, "peak_to_average_status": "measured",
                                 "status": "measured", "source": source}
            warnings.append(f"active_users is the mean of '{users}' over {len(user_values)} row(s); "
                            "the column must hold daily active users.")
    return {"file": path.as_posix(), "bucket_seconds": bucket_seconds, "sample_count": len(samples),
            "window_start": _iso(start), "window_end": _iso(end), "window_seconds": (end - start).total_seconds(),
            "covered_seconds": covered, "peak_rps": peak, "peak_at": _iso(peak_at), "peak_row": peak_row,
            "p95_rps": p95, "p99_rps": p99, "average_rps": average, "peak_to_average": ratio, "gaps": gaps, "rejected_rows": rejected,
            "peak_source": {"accepted": reason is None, "reason": reason}, "warnings": warnings,
            "baseline": baseline}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("export", help="CSV with a header row, or a .json list of objects")
    ap.add_argument("--timestamp", required=True, help="column holding each bucket's start time")
    traffic = ap.add_mutually_exclusive_group(required=True)
    traffic.add_argument("--count", help="column holding requests per bucket")
    traffic.add_argument("--rate", help="column holding requests per second")
    ap.add_argument("--bucket-seconds", type=float, required=True, help="bucket size in seconds")
    ap.add_argument("--users", help="column holding daily active users; adds baseline.users")
    ap.add_argument("--workload", help="workload label, or the scoped export name, directory or traffic column")
    args = ap.parse_args(argv)
    try:
        result = ingest(args.export, args.timestamp, args.bucket_seconds, args.count, args.rate, args.users, args.workload)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["baseline"] else 1


if __name__ == "__main__":
    sys.exit(main())
