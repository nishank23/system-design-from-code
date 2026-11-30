# Reproduce the whoami calibration

Run from this repository's root. Requires Python 3.9+, Git, curl and a local Unix-socket Docker context with Compose v2. The recorded images are linux/arm64. Use native arm64 to compare numbers. The stacks use project name `calibration-whoami`, with readiness on 127.0.0.1:18183. The load generator uses the service's network namespace. Each command creates a fresh output directory and removes the local stack at the end.

## Verify or replay without load

```sh
C=calibration/whoami
for lock in retry.freeze scoring.freeze second evidence; do
  shasum -a 256 -c "$C/$lock.sha256" || exit 1
done
python3 "$C/score.py"
python3 -B "$C/observed_card.py"
PYTHONPATH="$C" python3 -B - "$C/evidence" <<'PY'
from pathlib import Path
import sys
from score import arm
for name in ("fine-baseline", "fine-doubled"):
    data = arm(Path(sys.argv[1]) / name)
    print(name, "first failures", data["breaks"], "last passes", data["last_ok"],
          "median", data["median"], "reliable", data["reliable"],
          "CPU corroborated", [w["corroborated_cpu"] for w in data["cpu_windows"]])
PY
```

The historical `source.freeze.sha256` also pins the skill implementation at forecast time. On a newer skill revision verify its archived inputs with `grep -v "  system-design-from-code/" "$C/source.freeze.sha256" | shasum -a 256 -c -`.

To reproduce both checked decisions from the pinned source and the recorded CPU counters:

```sh
W=$(mktemp -d)
git clone --quiet --depth 1 --branch v1.10.3 https://github.com/traefik/whoami.git "$W/git"
test "$(git -C "$W/git" rev-parse HEAD)" = dec1ed84e37648285d4ddfae911344483c77906b || exit 1
mkdir "$W/service"
git -C "$W/git" archive HEAD | tar -xf - -C "$W/service"
cp "$C/compose.yaml" "$W/service/"
python3 "$C/card.py" "$W/service" "$W/stage1/card"
python3 "$C/card.py" "$W/service" "$W/stage2/card" --sample "$C/evidence/low-load-10/low-load.json"
diff "$C/source-only/decision.md" "$W/stage1/card/decision.md"
diff "$C/low-load-forecast/decision.json" "$W/stage2/card/decision.json"
```

## Repeat the experiment locally

```sh
docker pull --platform linux/arm64 traefik/whoami@sha256:43a68d10b9dfcfc3ffbfe4dd42100dc9aeaf29b3a5636c856337a5940f1b4f1c
docker pull --platform linux/arm64 grafana/k6@sha256:3d8e5c7f1d53ec59408c2ffbd9943602a0985ffcbd4a2430ec00f3ffca89796e
docker image inspect --format '{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}}' traefik/whoami@sha256:43a68d10b9dfcfc3ffbfe4dd42100dc9aeaf29b3a5636c856337a5940f1b4f1c
python3 "$C/experiment.py" low-load "$W/40rps"
```

If the 40-rps run passes all three validity checks, set `sample="$W/40rps/low-load.json"`. In the recorded run the first window failed the utilization ceiling. For that outcome, run the approved retry and select its sample.

```sh
python3 "$C/low_load_retry.py" low-load "$W/10rps" || exit 1
sample="$W/10rps/low-load.json"
```

Freeze the resulting local card and interval before running either arm.

```sh
python3 "$C/card.py" "$W/service" "$W/local/card" --sample "$sample" || exit 1
shasum -a 256 "$W/local/card/decision.md" "$W/local/card/forecast.json" > "$W/local/second.sha256"
```

Run the two original arms sequentially. The wrapper invokes `calibration/run.py`, pins its k6 image digest, and samples Docker's CPU, throttling and memory counters. The native runner returns 1 for a completed factor-of-two miss or inconclusive score. Check for the output JSON before starting the next arm. A setup failure is not a scored run.

```sh
python3 "$C/experiment.py" baseline "$W/ramps/baseline"
test -s "$W/ramps/baseline/whoami.json" || exit 1
python3 "$C/experiment.py" doubled "$W/ramps/doubled"
test -s "$W/ramps/doubled/whoami.json" || exit 1
python3 "$C/score.py" "$W/ramps"
```

If both original medians are 400, run the registered finer grid sequentially. Use the offline command above with `$W/ramps` in place of `$C/evidence` to print the replicate results. A fine-grid action hit requires reliable medians at least 40 requests/s apart in the predicted direction.

```sh
python3 "$C/fine_ramp.py" baseline "$W/ramps/fine-baseline"
test -s "$W/ramps/fine-baseline/whoami.json" || exit 1
python3 "$C/fine_ramp.py" doubled "$W/ramps/fine-doubled"
test -s "$W/ramps/fine-doubled/whoami.json" || exit 1
```

The runner records the archived **baseline** point prediction in both arms. Its doubled-arm `verdict` compares against that same point. Score the intervention by comparing paired-arm medians as specified in the protocol. For a fresh local forecast, compare your baseline median with the interval in `$W/local/card/forecast.json`.

Wall times, counters and breakpoints vary by machine. The forecast manifests bind the inputs to hashes recorded in the experiment chat before saturation testing. The evidence manifest covers the completed runs. Independent timestamping was outside this experiment.
