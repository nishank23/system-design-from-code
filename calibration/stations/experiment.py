"""Freeze two forecasts, then run the predeclared local station experiment."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCRIPTS = ROOT / "system-design-from-code/scripts"
sys.path.insert(0, str(HERE.parent))
import run
import steady
from whoami import experiment as docker
from whoami import score

IMAGE = "calibration-stations-setup-stations:latest"
CONFIG = json.loads((HERE / "calibration.json").read_text())
LOCAL = "http://127.0.0.1:8000"


def save(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze(dest, name, files):
    save(dest / (name + ".sha256.json"), {str(p.relative_to(dest)): digest(p) for p in sorted(files) if p.is_file()})


def verify(dest):
    for manifest in dest.glob("*.sha256.json"):
        for name, expected in score.load(manifest).items():
            if digest(dest / name) != expected:
                raise ValueError(f"Changed frozen file: {name}")


def forecast(dest, source, measured=False):
    name = "calibrated" if measured else "source-only"
    out = dest / name
    command = [sys.executable, "-B", str(SCRIPTS / "card_run.py"), "analyze", "--repo", str(source),
               "--peak-rps", str(CONFIG["peak_rps"]), "--target", "10x", "--out", str(out)]
    if measured:
        command.extend(["--cpu-observation", "metrics/cpu.json"])
    done = run.run(command)
    print(done.stdout, flush=True)
    summary = run.predicted(score.load(out / "capacity.json"))
    card = score.load(out / "decision.json")["cards"][0]
    summary.update(decision=card["decision"], change=card["change"], check_first=card["check_first"])
    if measured:
        low, high = score.load(out / "model.json")["cpu_observation"]["observed_ms_range"]
        summary["transfer_interval_rps"] = [250 / high, 250 / low]
    save(out / "forecast.json", summary)
    return summary


def snapshot(socket, cid):
    stats = docker.counters(socket, cid)
    cpu = stats["cpu_stats"]
    return [stats["read"], cpu["cpu_usage"]["total_usage"],
            cpu["throttling_data"]["throttled_periods"], stats["memory_stats"]["usage"]]


def low_load(socket, cid, source, dest):
    def steady_run(seconds):
        raw = run.run(steady.steady_command(cid, LOCAL, CONFIG, 20, seconds)).stdout
        return json.loads(steady.RESULT_LINE.findall(raw)[-1])

    steady_run(10)
    windows = []
    raw = []
    for _ in range(3):
        before = snapshot(socket, cid)
        load = steady_run(15)
        after = snapshot(socket, cid)
        raw.append(dict(before=before, after=after, load=load))
        save(dest / "low-load.json", raw)
        seconds = (after[1] - before[1]) / 1e9
        if (load["failed_ratio"] != 0 or load["dropped"] or not load["requests"]
                or not 0 < seconds <= .5 * .25 * 15):
            raise ValueError("Low-load window failed the prespecified validity check")
        times = [datetime.fromtimestamp(score.epoch(row[0]), timezone.utc).isoformat() for row in (before, after)]
        windows.append(dict(window="/".join(times), cpu_seconds=seconds,
                            successful_requests=load["requests"], errors=0, dropped=0))
    obs = dict(service="stations", scope="service", replicas=1, vcpu_per_replica=.25,
               workload=score.load(dest / "source-only/model.json")["name"], windows=windows)
    (source / "metrics").mkdir()
    save(source / "metrics/cpu.json", obs)
    save(dest / "cpu.json", obs)


def ramp(socket, containers, limits):
    settings = run.k6_settings(CONFIG, CONFIG["ramp"])
    cmd = run.k6_command(containers["stations"], LOCAL, settings)
    name = "stations-k6-" + uuid.uuid4().hex[:12]
    cmd[2:2] = ["--name", name]
    stop = threading.Event()
    trace = {s: dict(samples=[], k6_started=None, errors=[]) for s in containers}

    def collect():
        while not stop.wait(.4):
            try:
                if not trace["stations"]["k6_started"]:
                    stamp = docker.engine(socket, f"/containers/{name}/json")["State"]["StartedAt"]
                    if stamp.startswith("0001"):
                        continue
                    for series in trace.values():
                        series["k6_started"] = stamp
                for service, cid in containers.items():
                    trace[service]["samples"].append(snapshot(socket, cid))
            except (OSError, KeyError, subprocess.SubprocessError) as error:
                trace["stations"]["errors"].append(str(error))

    sampler = threading.Thread(target=collect)
    sampler.start()
    try:
        detail = run.parse_k6(run.run(cmd, check=False).stdout)
    finally:
        stop.set()
        sampler.join()
    windows = {s: score.resource_window(detail, series, CONFIG["ramp"], limits[s]["vcpu"], limits[s]["memory_mb"])
               for s, series in trace.items()}
    return dict(detail=detail, telemetry=trace, windows=windows)


def arm(dest, socket, project, source, quota, baseline):
    label = "baseline" if baseline else "intervention"
    folder = dest / label
    folder.mkdir()
    overlay = folder / "quota.json"
    save(overlay, {"services": {"stations": {"image": IMAGE, "cpus": str(quota)}}})
    config = dict(CONFIG, project_dir=source, compose=[source / "compose.yaml", overlay])
    stack = run.Stack(project, config, 18271)
    try:
        stack.compose("up", "--no-build", "--pull", "never", "-d")
        run.wait_ready("http://127.0.0.1:18271/stations/1", seconds=60)
        containers = {name: stack.container(name) for name in stack.services()}
        limits = stack.limits()
        if limits != {"stations": {"vcpu": quota, "memory_mb": 384}, "weather": {"vcpu": 1, "memory_mb": 512}}:
            raise ValueError(f"Unexpected limits {limits}")
        save(folder / "limits.json", limits)
        if baseline:
            low_load(socket, containers["stations"], source, dest)
            forecast(dest, source, measured=True)
            freeze(dest, "second", [dest / "cpu.json", dest / "low-load.json", *(dest / "calibrated").iterdir()])
        for i in range(CONFIG["runs"]):
            verify(dest)
            result = ramp(socket, containers, limits)
            save(folder / f"ramp-{i+1}.json", result)
            print(label, i+1, result["detail"]["last_ok_rate"], result["detail"]["break_rate"], flush=True)
    finally:
        stack.down()


def summarize(folder):
    rows = [score.load(folder / f"ramp-{i}.json") for i in (1, 2, 3)]
    rates = [r["detail"]["break_rate"] for r in rows]
    reliable = not run.reliability(rates)
    votes = {s: sum(r["windows"][s]["corroborated_cpu"] for r in rows) for s in ("stations", "weather")}
    hits = [s for s, count in votes.items() if count >= 2]
    passed = sum(any(step["rate"] == CONFIG["target_rps"] and not step["broke"] for step in r["detail"]["steps"])
                 for r in rows)
    return dict(breaks=rates, last_ok=[r["detail"]["last_ok_rate"] for r in rows], reliable=reliable,
                median=run.median_break(rates), lower_bound=run.break_at_least(rates, CONFIG["ramp"]["max"]),
                cpu_votes=votes, resource=hits[0]+" CPU" if len(hits) == 1 and reliable else None,
                target_passes=passed, target_met=passed >= 2 if reliable else None)


def report(dest):
    verify(dest)
    base = summarize(dest / "baseline")
    result = dict(baseline=base, benefit="inconclusive")
    for name in ("source-only", "calibrated"):
        pred = score.load(dest / name / "forecast.json")
        span = pred["range"]
        low, high = (span["low"], span["high"]) if span else pred["transfer_interval_rps"]
        middle = base["median"] if base["reliable"] else None
        bound = base["lower_bound"] if base["reliable"] else None
        result[name] = dict(point=pred["break_load"], interval=[low, high], width=high-low,
                            coverage=score.within(base, low, high), resource="inconclusive" if not base["resource"]
                            else "hit" if base["resource"] == pred["component"] else "miss",
                            **run.score(pred["break_load"], middle, at_least=bound))
    if (dest / "intervention").exists():
        other = result["intervention"] = summarize(dest / "intervention")
        if base["reliable"] and other["reliable"] and base["median"]:
            threshold = base["median"] + CONFIG["ramp"]["step"]
            if (other["median"] or other["lower_bound"]) >= threshold:
                result["benefit"] = "hit"
            elif other["median"]:
                result["benefit"] = "miss"
    return result


def main(dest):
    dest.mkdir(parents=True, exist_ok=False)
    dest = dest.resolve()
    socket = run.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]).stdout.strip()
    if not socket.startswith("unix://"):
        raise ValueError("Use a local Unix socket Docker context")
    run.K6_IMAGE = docker.K6
    images = {image: run.run(["docker", "image", "inspect", "-f", "{{.Id}}", image]).stdout.strip()
              for image in (IMAGE, "postgres:16", "python:3.12-slim", docker.K6)}
    project = "stations-" + uuid.uuid4().hex[:10]
    save(dest / "environment.json", dict(machine=platform.platform(), architecture=platform.machine(),
         docker=run.docker_host(), project=project, images=images, recorded=datetime.now(timezone.utc).isoformat(),
         revision=run.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip()))
    scripts = [*SCRIPTS.glob("*.py"), HERE / "experiment.py", HERE.parent / "run.py", HERE.parent / "steady.py",
               HERE.parent / "whoami/score.py", HERE.parent / "whoami/experiment.py", *HERE.parent.glob("k6/*.js")]
    save(dest / "implementation.json", {str(p.relative_to(ROOT)): digest(p) for p in scripts})
    for name in ("protocol.md", "calibration.json"):
        shutil.copy2(HERE / name, dest / name)
    shutil.copytree(HERE / "service", dest / "input")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "service"
        shutil.copytree(dest / "input", source)
        forecast(dest, source)
        freeze(dest, "first", list(dest.rglob("*")))
        arm(dest, socket[7:], project, source, .25, True)
        card = score.load(dest / "calibrated/decision.json")["cards"][0]
        if card["decision"] == "add capacity" and card["component"] == "stations CPU":
            arm(dest, socket[7:], project, source, card["change"]["limit"], False)
    result = report(dest)
    save(dest / "results.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--score", action="store_true")
    args = parser.parse_args()
    if args.score:
        print(json.dumps(report(args.directory), indent=2))
    else:
        main(args.directory)
