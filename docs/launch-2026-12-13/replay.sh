#!/bin/sh
# Run the three turns against a fresh copy of the sample service.
set -eu
root=$(CDPATH= cd "$(dirname "$0")/../.." && pwd)
tool="$root/system-design-from-code/scripts/card_run.py"
work=$(mktemp -d)
repo="$work/shop"
cp -R "$root/tests/fixtures/measured_routes/repo" "$repo"
printf 'Local replay in %s\n' "$repo"

turn() {
    out="$repo/.scale-plan/$1"
    shift
    python3 -B "$tool" start --repo "$repo" --out "$out"
    python3 -B "$tool" traffic --repo "$repo" --out "$out" \
        --service catalog --environment example --workload shop-api "$@"
    python3 -B "$tool" draft --repo "$repo" --out "$out" >/dev/null
    python3 -B "$tool" finish --repo "$repo" --out "$out"
    python3 -B "$root/system-design-from-code/scripts/check_artifacts.py" \
        --mode card --repo "$repo" --out "$out"
}
turn unknown --target 10x --handler app/routes.py:15 --proposal "shorten search checkouts"
turn exported --metrics metrics/requests.csv --route-peak metrics/route_peak.json
turn scenario --metrics metrics/requests.csv --route-peak metrics/route_peak.json \
    --previous "$repo/.scale-plan/exported" \
    --mix '{"GET /catalog/search":0.1,"GET /orders/{id}":0.8,"POST /orders":0.1}'
diff -r "$root/tests/fixtures/measured_routes/repo/metrics" "$repo/metrics"
