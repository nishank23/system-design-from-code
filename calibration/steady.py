#!/usr/bin/env python3
"""Record CPU time per request and logged service times for a fixture at one steady rate, below saturation.

Usage:
  calibration/steady.py NAME --rate N [--seconds 30] [--warmup 10] [--port 18080]

Uses calibration/NAME/calibration.json as run.py does. Brings the stack up, warms it at the rate, then for
--seconds reads each container's cgroup CPU counter (cpu.stat usage_usec) before and after a steady k6 run:
CPU seconds used divided by requests served is the CPU time per request (the utilization law), measured
directly rather than sampled. Optional "timings" in calibration.json name log lines to read per service,
{"service": {"pattern": regex with one number group, "unit": "s" or "ms"}}, for request or job times in the
same window. Writes calibration/results/NAME.steady.json and tears the stack down. Only localhost is targeted.
Exit 0 recorded, 2 setup problem. Standard library only.
"""
import argparse
import json
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

import run as harness

HERE = Path(__file__).resolve().parent
RESULT_LINE = re.compile(r"^STEADY_RESULT (\{.*\})\s*$", re.M)


def cpu_usec(container):
    """Total CPU microseconds the container's cgroup has used (cgroup v2 cpu.stat)."""
    text = harness.run(["docker", "exec", container, "cat", "/sys/fs/cgroup/cpu.stat"]).stdout
    match = re.search(r"^usage_usec (\d+)$", text, re.M)
    if not match:
        raise harness.Setup(f"no usage_usec in cpu.stat of {container}")
    return int(match.group(1))


def timings(stack, config, since):
    """{service: {"n", "median_ms", "p95_ms"}} from the log lines calibration.json names, since an ISO time."""
    found = {}
    for service, spec in (config.get("timings") or {}).items():
        text = stack.compose("logs", "--no-log-prefix", "--since", since, service).stdout
        values = [float(v) * (1000 if spec.get("unit") == "s" else 1) for v in re.findall(spec["pattern"], text)]
        if values:
            values.sort()
            found[service] = {"n": len(values), "median_ms": round(statistics.median(values), 3),
                              "p95_ms": round(values[min(len(values) - 1, int(0.95 * len(values)))], 3),
                              "pattern": spec["pattern"]}
    return found


def steady_command(container, base_url, config, rate, seconds):
    settings = harness.k6_settings(config, {"start": rate, "step": rate, "max": rate, "step_seconds": seconds})
    env = {"RATE": rate, "DURATION_SECONDS": seconds, **{k: v for k, v in settings.items()
                                                       if k in ("METHOD", "REQUEST_PATH", "ITEM_COUNT", "BODY",
                                                                "CONTENT_TYPE")}}
    cmd = harness.k6_command(container, base_url, env)
    return [part.replace("/ramp.js", "/steady.js").replace("ramp.js:/", "steady.js:/") for part in cmd]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("name")
    ap.add_argument("--rate", type=int, required=True)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--port", type=int, default=18080)
    args = ap.parse_args(argv)
    try:
        config = harness.load_config(args.name)
        stack = harness.Stack(args.name, config, args.port)
        try:
            stack.up()
            harness.wait_ready(f"http://127.0.0.1:{args.port}{config['ready_path']}")
            containers = {s: stack.container(s) for s in stack.services()}
            base = f"http://127.0.0.1:{config['port']}"
            app = containers[config["service"]]
            harness.run(steady_command(app, base, config, args.rate, args.warmup), check=False)
            since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            before = {s: cpu_usec(c) for s, c in containers.items()}
            output = harness.run(steady_command(app, base, config, args.rate, args.seconds), check=False).stdout
            after = {s: cpu_usec(c) for s, c in containers.items()}
            found = RESULT_LINE.findall(output)
            if not found:
                raise harness.Setup("k6 printed no STEADY_RESULT line:\n" + output[-2000:])
            load = json.loads(found[-1])
            logged = timings(stack, config, since)
            limits = stack.limits()
        finally:
            stack.down()
    except harness.Setup as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    served = load["requests"] or 0
    cpu = {s: {"cpu_seconds": round((after[s] - before[s]) / 1e6, 4),
               "utilization_of_quota": round((after[s] - before[s]) / 1e6 / args.seconds / limits[s]["vcpu"], 4),
               "cpu_ms_per_request": round((after[s] - before[s]) / 1e3 / served, 4) if served else None}
           for s in containers}
    result = {"fixture": args.name, "taken_at": since, "rate_rps": args.rate, "seconds": args.seconds,
              "load": load, "cpu": cpu, "logged_times": logged, "hardware": limits,
              "method": "cgroup cpu.stat usage_usec before and after the steady window, over requests served "
                        "(utilization law); logged times parsed from the services' own log lines in the window"}
    out = HERE / "results" / f"{args.name}.steady.json"
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({"served": served, "cpu_ms_per_request": {s: v["cpu_ms_per_request"] for s, v in cpu.items()},
                      "logged": {s: v["median_ms"] for s, v in logged.items()}}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
