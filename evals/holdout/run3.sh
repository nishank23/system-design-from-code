#!/usr/bin/env bash
# Held-out run 3 (pre-registration v3): every trial in the docker sandbox, Antigravity signing in with a Gemini API
# key. Asks for the key without echoing it when GEMINI_API_KEY is not set; the key reaches the containers by name
# only. Stops before any paid call unless the model is listed under the key and preflight is ready.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [ -z "${GEMINI_API_KEY:-}" ]; then
  read -r -s -p "Gemini API key (input hidden): " GEMINI_API_KEY
  echo
fi
export GEMINI_API_KEY
IMAGE=sdfc-sandbox-antigravity:1
MODEL=gemini-3.8-flash-low
OUT=system-design-from-code-workspace
CASES="cpu-saturation connection-pool queues workload-mix sparse-telemetry"
mkdir -p "$OUT"

echo "1/4 model listed under the key (a listing, no generation)"
docker run --rm -e GEMINI_API_KEY -e HOME=/home/agent --read-only --tmpfs /home/agent:rw,exec,mode=1777 \
  --tmpfs /tmp:rw,exec,mode=1777 --user "$(id -u):$(id -g)" -w /tmp "$IMAGE" \
  agy --settings '{"modelProvider":"gemini"}' models > "$OUT/holdout-run3-models.txt" 2>&1 || true
if ! grep -q "$MODEL" "$OUT/holdout-run3-models.txt"; then
  echo "stopped: $MODEL is not listed under this key; see $OUT/holdout-run3-models.txt. No paid call was made."
  exit 1
fi

echo "2/4 preflight in the container (no model call)"
python3 evals/harness/run_agents.py preflight --output "$OUT/holdout-run3-preflight" --models evals/holdout/models.json \
  --agents antigravity --sandbox docker --sandbox-image "$IMAGE"
if ! grep -q '"ready": true' "$OUT/holdout-run3-preflight/preflight.json"; then
  echo "stopped: preflight is not ready. No paid call was made."
  exit 1
fi

echo "3/4 campaigns: 5 cases x 2 repeats x 2 arms = 20 paid calls"
for case in $CASES; do
  python3 evals/harness/run_agents.py benchmark --repo "evals/holdout/$case/repo" --task "evals/holdout/$case/task.json" \
    --models evals/holdout/models.json --agents antigravity --no-team --repeats 2 \
    --max-calls 4 --max-tokens 2000000 --max-seconds 7200 --call-timeout 900 --concurrency 1 \
    --sandbox docker --sandbox-image "$IMAGE" --output "$OUT/holdout-run3-$case" > "$OUT/holdout-run3-$case.log" 2>&1 \
    || echo "campaign $case exited with an error; see $OUT/holdout-run3-$case.log"
  echo "  $case done"
done

echo "4/4 held-out report"
args=()
for case in $CASES; do args+=(--campaign "$case=$OUT/holdout-run3-$case"); done
python3 evals/harness/run_agents.py holdout-report --frozen evals/holdout/FROZEN.json --output "$OUT/holdout-run3" "${args[@]}"
echo "report: $OUT/holdout-run3/HOLDOUT.md"
