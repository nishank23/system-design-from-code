"""Run one frozen arm through calibration/run.py, or take the requested CPU measurement."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run
import steady

K6 = "grafana/k6@sha256:3d8e5c7f1d53ec59408c2ffbd9943602a0985ffcbd4a2430ec00f3ffca89796e"


def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def engine(socket, endpoint):
    return json.loads(subprocess.check_output([
        "curl", "--silent", "--show-error", "--fail", "--max-time", "5", "--unix-socket", socket,
        "http://localhost" + endpoint], stderr=subprocess.DEVNULL))


def counters(socket, container):
    return engine(socket, f"/containers/{container}/stats?stream=false&one-shot=true")


def low_load(socket, dest, config):
    stack = run.Stack("whoami", config, 18183)
    samples = []
    try:
        stack.up()
        run.wait_ready("http://127.0.0.1:18183/health")
        cid = stack.container("whoami")
        def window(seconds):
            command = steady.steady_command(cid, "http://127.0.0.1:80", config, 40, seconds)
            output = run.run(command).stdout
            return json.loads(steady.RESULT_LINE.findall(output)[-1])
        window(10)
        for _ in range(3):
            before = counters(socket, cid)["cpu_stats"]["cpu_usage"]["total_usage"]
            counts = window(20)
            after = counters(socket, cid)["cpu_stats"]["cpu_usage"]["total_usage"]
            n = counts["requests"]
            sample = dict(before_ns=before, after_ns=after, requests=n, failed_ratio=counts["failed_ratio"],
                          dropped=counts["dropped"], cpu_ms_per_request=(after-before)/1e6/n)
            samples.append(sample)
            save(dest / "low-load.json", samples)
            if counts["failed_ratio"] or counts["dropped"] or after-before > 0.5 * 0.1 * 20e9:
                raise SystemExit("Low-load window failed its prespecified validity check")
    finally:
        stack.down()


def ramp(socket, dest, arm):
    # Add a read-only sampler alongside the runner's own peak sampler. Keep its k6 script and scorer intact.
    original_sampler = run.StatsSampler
    series = []
    class Sampler(original_sampler):
        def run(self):
            rows = []
            trace = {"k6_started": None, "samples": rows, "errors": []}
            series.append(trace)
            cid = self.containers["whoami"]
            def record():
                while not self.stop.is_set():
                    try:
                        if not trace["k6_started"]:
                            for item in engine(socket, "/containers/json"):
                                if item["Image"] == K6 and item["HostConfig"]["NetworkMode"] == f"container:{cid}":
                                    trace["k6_started"] = engine(socket, f"/containers/{item['Id']}/json")["State"]["StartedAt"]
                        stats = counters(socket, cid)
                        cpu = stats["cpu_stats"]
                        rows.append([stats["read"], cpu["cpu_usage"]["total_usage"],
                                     cpu["throttling_data"]["throttled_periods"], stats["memory_stats"]["usage"]])
                    except (subprocess.SubprocessError, KeyError, OSError) as exc:
                        trace["errors"].append(str(exc))
                    self.stop.wait(0.5)
            thread = threading.Thread(target=record)
            thread.start()
            try:
                super().run()
            finally:
                thread.join()
                save(dest / "telemetry.json", series)
    run.StatsSampler = Sampler
    load = run.load_config
    def config(name):
        value = load(name)
        value["prediction"] = HERE / "low-load-forecast" / "capacity.json"
        if arm == "doubled":
            value["compose"].append(HERE / "cpu-doubled.yaml")
        return value
    run.load_config = config
    return run.main(["whoami", "--runs", "3", "--port", "18183", "--out", str(dest)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("low-load", "baseline", "doubled"))
    parser.add_argument("out", type=Path, help="new directory for this arm")
    args = parser.parse_args()
    socket = run.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]).stdout.strip()
    if not socket.startswith("unix://"):
        parser.error("the case requires a local Unix-socket Docker context")
    if run.run(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=calibration-whoami"]).stdout.strip():
        parser.error("calibration-whoami already exists; use an idle local Docker context")
    args.out.mkdir(parents=True, exist_ok=False)
    run.K6_IMAGE = K6
    if args.arm == "low-load":
        return low_load(socket[7:], args.out, run.load_config("whoami"))
    return ramp(socket[7:], args.out, args.arm)


if __name__ == "__main__":
    sys.exit(main())
