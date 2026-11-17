#!/usr/bin/env python3
"""Measure a fixture's real break point under docker compose and score the skill's prediction against it.

Usage:
  calibration/run.py NAME [--runs 3] [--port 18080] [--start-rate N] [--step-rate N] [--max-rate N]
                          [--step-seconds N] [--out DIR]

calibration/NAME/calibration.json says what to start and what to send:
  compose       compose files, relative to the repository root, applied in order; together they must pin CPU
                and memory on every service and publish the app only on 127.0.0.1:${CAL_PORT}
  project_dir   the compose project directory
  prediction    the capacity.json holding the skill's prediction (first_failure)
  service, port the service k6 sends to, and its port inside the container
  request       {"method", "path", "ids", "body", "content_type"}; "{id}" in path and body becomes a random
                integer from 1 to ids
  ready_path    a path that answers 2xx once the app is ready
  probe         optional {"path", "field", "limit"}: read once at the end of every step; the step breaks when
                the JSON field passes limit (for example a job queue's latency in seconds)
  ramp          {"start", "step", "max", "step_seconds"} in requests per second; options override it

Brings the stack up, reads the CPU and memory limits back from the running containers, runs
calibration/k6/ramp.js --runs times while sampling `docker stats`, takes the median break rate, tears the
stack down (with its volumes) and writes calibration/results/NAME.json. PASS when prediction and measurement
are within 2x of each other; INCONCLUSIVE when a run did not break by the top of the ramp or there is no
prediction in requests per second; otherwise FAIL.

Only localhost is ever the target. k6 runs from the grafana/k6 image inside the app container's network
namespace and sends to 127.0.0.1 there: Docker Desktop's port forwarding from the host drops connections at a
few hundred requests per second, which would be measured as the app failing. The port bound to 127.0.0.1 on
the host is for the readiness check and for looking at the app by hand. Needs docker with compose v2.
Standard library only. Exit 0 PASS, 1 FAIL or INCONCLUSIVE, 2 setup problem.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
WITHIN = 2.0  # prediction and measurement agree when each is within this factor of the other
K6_IMAGE = "grafana/k6:latest"
RESULT_LINE = re.compile(r"^CALIBRATION_RESULT (\{.*\})\s*$", re.M)
STATS_SECONDS = 2
MAX_SPREAD = 1.5  # runs whose highest break rate is more than this times the lowest disagree: the median is noise


class Setup(Exception):
    """The measurement cannot be made; the message says why."""


def require_localhost(url):
    """The URL's host, if it is this machine. Raises Setup for anything else."""
    host = urlparse(url).hostname
    if host not in LOCAL_HOSTS and f"[{host}]" not in LOCAL_HOSTS:
        raise Setup(f"refusing to load-test {url}: calibration only targets localhost")
    return host


def predicted(capacity):
    """The skill's first failure from a capacity.json: component, break point and unit, range when it has one."""
    failure = capacity.get("first_failure") or {}
    if not failure.get("component") or failure.get("break_load") is None:
        return {"component": None, "break_load": None, "unit": None, "range": None}
    span = failure.get("break_load_range")
    return {"component": failure["component"], "break_load": failure["break_load"],
            "unit": failure.get("break_load_unit"), "range": span if isinstance(span, dict) else None}


def score(prediction, measured, within=WITHIN, at_least=None):
    """{"ratio", "verdict"}: ratio is the larger of prediction/measurement and measurement/prediction.
    Without a measurement, `at_least` (the break point is at least this) still decides a FAIL when even it is
    more than `within` times the prediction; the result then has "ratio_at_least" instead."""
    if prediction and prediction > 0 and not measured and at_least and at_least / prediction > within:
        return {"ratio": None, "ratio_at_least": round(at_least / prediction, 2), "verdict": "FAIL"}
    if not measured or not prediction or prediction <= 0 or measured <= 0:
        return {"ratio": None, "verdict": "INCONCLUSIVE"}
    ratio = max(prediction / measured, measured / prediction)
    return {"ratio": round(ratio, 2), "verdict": "PASS" if ratio <= within else "FAIL"}


def median_break(rates):
    """Median of the runs' break rates, or None when any run did not break (the true break is above the ramp)."""
    return None if not rates or any(r is None for r in rates) else statistics.median(rates)


def break_at_least(rates, max_rate):
    """When some run did not break: the median with each unbroken run counted at the top of the ramp, a lower
    bound on the break point. None when every run broke (use median_break) or there are no runs."""
    if not rates or all(r is not None for r in rates):
        return None
    return statistics.median(max_rate if r is None else r for r in rates)


def reliability(rates):
    """Why a set of runs cannot be trusted, as a list of reasons; empty when nothing stood out. Runs that
    disagree are the evidence: host load at a run's start is recorded but not judged, because the load average
    still holds the previous run's own k6 for minutes after it ends."""
    reasons = []
    broke = [r for r in rates if r]
    if len(broke) > 1 and max(broke) > MAX_SPREAD * min(broke):
        reasons.append(f"runs disagree: {min(broke)} to {max(broke)} rps (more than {MAX_SPREAD}x apart)")
    return reasons


def parse_k6(output):
    """The result object a ramp.js run printed. Raises Setup when there is none."""
    found = RESULT_LINE.findall(output)
    if not found:
        raise Setup("k6 printed no CALIBRATION_RESULT line:\n" + output[-2000:])
    return json.loads(found[-1])


def load_config(name):
    """calibration/NAME/calibration.json with paths resolved. Raises Setup when it is missing or incomplete."""
    path = HERE / name / "calibration.json"
    try:
        config = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Setup(f"cannot read {path}: {exc}") from exc
    missing = [key for key in ("compose", "project_dir", "prediction", "service", "port", "request", "ready_path",
                               "ramp") if key not in config]
    if missing:
        raise Setup(f"{path} lacks {', '.join(missing)}")
    config["compose"] = [ROOT / p for p in config["compose"]]
    config["project_dir"], config["prediction"] = ROOT / config["project_dir"], ROOT / config["prediction"]
    for file in (*config["compose"], config["prediction"]):
        if not file.is_file():
            raise Setup(f"missing {file}")
    return config


def k6_settings(config, ramp):
    """The environment ramp.js reads, from the fixture's request and probe and the ramp."""
    request, probe = config["request"], config.get("probe") or {}
    env = {"START_RATE": ramp["start"], "STEP_RATE": ramp["step"], "MAX_RATE": ramp["max"],
           "STEP_SECONDS": ramp["step_seconds"], "METHOD": request.get("method", "GET"),
           "REQUEST_PATH": request["path"], "ITEM_COUNT": request.get("ids", 1)}
    if request.get("body") is not None:
        env.update(BODY=request["body"], CONTENT_TYPE=request.get("content_type", "application/x-www-form-urlencoded"))
    if probe:
        env.update(PROBE_PATH=probe["path"], PROBE_FIELD=probe["field"], PROBE_LIMIT=probe["limit"])
    return env


def run(cmd, check=True, **kwargs):
    done = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if check and done.returncode:
        raise Setup(f"{' '.join(map(str, cmd[:4]))} failed ({done.returncode}):\n{(done.stderr or done.stdout)[-2000:]}")
    return done


class Stack:
    def __init__(self, name, config, port):
        self.project = f"calibration-{name.replace('_', '-')}"
        self.env = {**os.environ, "CAL_PORT": str(port), "CAL_DIR": str(HERE / name), "CAL_ROOT": str(ROOT)}
        files = [arg for file in config["compose"] for arg in ("-f", str(file))]
        self.base = ["docker", "compose", "-p", self.project, "--project-directory", str(config["project_dir"]), *files]

    def compose(self, *args, check=True):
        return run([*self.base, *args], check=check, env=self.env)

    def up(self):
        self.compose("up", "-d", "--build", "--wait", "--wait-timeout", "300")

    def down(self):
        self.compose("down", "-v", "--remove-orphans", check=False)

    def services(self):
        return self.compose("config", "--services").stdout.split()

    def container(self, service):
        ids = self.compose("ps", "-q", service).stdout.split()
        if not ids:
            raise Setup(f"service {service} is not running")
        return ids[0]

    def limits(self):
        """CPU and memory limits as the running containers hold them, by service."""
        found = {}
        for service in self.services():
            host = json.loads(run(["docker", "inspect", self.container(service)]).stdout)[0]["HostConfig"]
            cpus, memory = host.get("NanoCpus", 0) / 1e9, host.get("Memory", 0)
            if not cpus or not memory:
                raise Setup(f"service {service} has no CPU or memory limit")
            found[service] = {"vcpu": cpus, "memory_mb": round(memory / 2**20)}
        return found


def parse_stats(text, names):
    """{service: (cpu %, memory MB)} from `docker stats --no-stream` lines "NAME CPU% USED / LIMIT"."""
    units = {"B": 1 / 2**20, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "kB": 1 / 1024, "MB": 1, "GB": 1024}
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] not in names:
            continue
        match = re.match(r"([\d.]+)([A-Za-z]+)", parts[2])
        memory = float(match.group(1)) * units.get(match.group(2), 0) if match else 0.0
        found[names[parts[0]]] = (float(parts[1].rstrip("%")), round(memory))
    return found


class StatsSampler(threading.Thread):
    """Samples CPU and memory per service while k6 runs; keeps each service's peak."""

    def __init__(self, containers):
        super().__init__(daemon=True)
        self.containers, self.peaks, self.stop = containers, {}, threading.Event()

    def run(self):
        names = {}
        for service, cid in self.containers.items():
            names[run(["docker", "inspect", "-f", "{{.Name}}", cid]).stdout.strip().lstrip("/")] = service
        while not self.stop.is_set():
            done = run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}} {{.MemUsage}}",
                        *self.containers.values()], check=False)
            for service, (cpu, memory) in parse_stats(done.stdout, names).items():
                old = self.peaks.get(service, {"cpu_percent": 0, "memory_mb": 0})
                self.peaks[service] = {"cpu_percent": max(old["cpu_percent"], cpu),
                                       "memory_mb": max(old["memory_mb"], memory)}
            self.stop.wait(STATS_SECONDS)


def docker_host():
    info = json.loads(run(["docker", "info", "--format", "{{json .}}"]).stdout)
    return {"vcpu": info.get("NCPU"), "memory_mb": round(info.get("MemTotal", 0) / 2**20)}


def wait_ready(url, seconds=120):
    require_localhost(url)
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=3):
                return
        except OSError:
            time.sleep(1)
    raise Setup(f"{url} did not answer within {seconds}s")


def k6_command(container, base_url, settings):
    """The docker command that runs ramp.js in `container`'s network namespace against base_url, which must be
    localhost: inside that namespace 127.0.0.1 is the app itself."""
    require_localhost(base_url)
    env = {**{k: str(v) for k, v in settings.items()}, "BASE_URL": base_url}
    flags = [arg for k, v in env.items() for arg in ("-e", f"{k}={v}")]
    return ["docker", "run", "--rm", "--network", f"container:{container}", *flags,
            "-v", f"{HERE / 'k6' / 'ramp.js'}:/ramp.js:ro", K6_IMAGE, "run", "--quiet", "/ramp.js"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("name", help="a folder under calibration/ holding calibration.json")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--port", type=int, default=18080)
    for flag in ("start", "step", "max"):
        ap.add_argument(f"--{flag}-rate", type=int)
    ap.add_argument("--step-seconds", type=int)
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args(argv)
    try:
        config = load_config(args.name)
        ramp = dict(config["ramp"])
        for key, value in (("start", args.start_rate), ("step", args.step_rate), ("max", args.max_rate),
                           ("step_seconds", args.step_seconds)):
            if value is not None:
                ramp[key] = value
        if args.runs < 1:
            raise Setup("--runs must be at least 1")
        stack = Stack(args.name, config, args.port)
        prediction = predicted(json.loads(config["prediction"].read_text()))
        settings = k6_settings(config, ramp)
        started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        runs, peaks, loads = [], [], []
        try:
            stack.up()
            wait_ready(f"http://127.0.0.1:{args.port}{config['ready_path']}")
            limits = stack.limits()
            containers = {service: stack.container(service) for service in stack.services()}
            cmd = k6_command(containers[config["service"]], f"http://127.0.0.1:{config['port']}", settings)
            for number in range(1, args.runs + 1):
                print(f"run {number}/{args.runs} ...", file=sys.stderr, flush=True)
                loads.append(os.getloadavg()[0])
                sampler = StatsSampler(containers)
                sampler.start()
                try:
                    runs.append(parse_k6(run(cmd, check=False).stdout))
                finally:
                    sampler.stop.set()
                    sampler.join()
                peaks.append(sampler.peaks)
                print(f"  break rate {runs[-1]['break_rate']} rps (last ok {runs[-1]['last_ok_rate']})",
                      file=sys.stderr, flush=True)
        finally:
            stack.down()
    except Setup as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    measured = median_break([r["break_rate"] for r in runs])
    for result_run, peak in zip(runs, peaks):
        result_run["peak_usage"] = peak
    request = config["request"]
    criteria = f"p95 latency above {runs[0]['p95_limit_ms']} ms or more than {runs[0]['error_limit']:.0%} errors " \
               "or dropped arrivals"
    if config.get("probe"):
        criteria += f", or {config['probe']['field']} from {config['probe']['path']} above {config['probe']['limit']}"
    rates = [r["break_rate"] for r in runs]
    noise = reliability(rates)
    at_least = break_at_least(rates, ramp["max"])
    result = {"fixture": args.name, "started_at": started,
              "reliable": not noise, "unreliable_because": noise,
              "host": {"cpus": os.cpu_count(), "load_average_at_run_start": [round(x, 2) for x in loads]},
              "measured": {"break_rate_rps": measured, "break_rate_at_least_rps": at_least,
                           "runs_rps": [r["break_rate"] for r in runs],
                           "last_ok_rps": [r["last_ok_rate"] for r in runs], "criteria": criteria,
                           "ramp": {"start_rps": ramp["start"], "step_rps": ramp["step"], "max_rps": ramp["max"],
                                    "step_seconds": ramp["step_seconds"]},
                           "endpoint": f"{request.get('method', 'GET')} {request['path']}",
                           "load_generator": f"{K6_IMAGE} in the {config['service']} container's network namespace, "
                                             f"sending to 127.0.0.1:{config['port']}"},
              "hardware": {"services": limits, "docker_host": docker_host()},
              "predicted": {**prediction, "source": str(config["prediction"].relative_to(ROOT))},
              **score(prediction["break_load"] if prediction["unit"] == "rps" else None, measured, at_least=at_least),
              "run_details": runs}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.name}.json").write_text(json.dumps(result, indent=1) + "\n")
    if noise:
        print("UNRELIABLE: " + "; ".join(noise), file=sys.stderr)
    print(f"{result['verdict']}: predicted {prediction['break_load']} {prediction['unit']} "
          f"({prediction['component']}), measured {measured if measured else f'at least {at_least}'} rps, "
          f"ratio {result['ratio'] or ('at least ' + str(result.get('ratio_at_least')))}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
