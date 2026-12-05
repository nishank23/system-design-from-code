# Station forecasts · prospective protocol

This case contributed no defaults. One GET /stations/{id} fetches a stored 48-hour weather forecast from one of 2,000 seeded rows. The endpoint decodes JSONB and serializes the hourly series. Compare the existing single-key calibration with a low-load observation. Run only in a new local Docker Compose project. The host publishes 127.0.0.1:18271 for readiness. k6 uses loopback inside the app network namespace.

## Reproduce

From the checkout root, build the local image and use a new evidence directory.

```sh
docker compose -p calibration-stations-setup -f calibration/stations/service/compose.yaml build stations
python3 -B calibration/stations/experiment.py calibration/stations/evidence
```

The service runs three sync workers at 0.25 vCPU and 384 MiB. Postgres 16 has 1 vCPU and 512 MiB. The Docker host and image identities, working-tree source hashes, CLI inputs, scripts and predictions go into the first freeze before startup. The user-supplied scenario of 40 requests/s sets a 400 requests/s target. It represents experimental demand only.

## Order and stop conditions

1. Run the normal CLI on the source alone. Freeze all source settings, model, point, range, decision and protocol. Use one local Docker context and the existing pinned k6 image. Abort on missing images, wrong limits, failed readiness, changed inputs or failed artifact checks.
2. Warm up for 10 seconds at 20 requests/s. Take exactly three 15-second windows at 20 requests/s, reading app CPU counters around each. Stop on any errors, drops, missing samples, counter reset or more than 50% of the quota. Freeze the second checked CLI run before the ramps. A separate transfer interval scales the quota by the reciprocal of the largest and smallest observed CPU costs. It describes low-load variation only.
3. Perform three ramps on the baseline, then three on a single reversible quota change only if the second card proposes CPU capacity. Use the exact per-replica quota proposed by that card. Recreate both containers and the seeded data between arms. The original Compose file always holds the baseline. A keep card gets target scoring only. For measure first, retain the requested measurement and mark any unsupported action inconclusive.
4. Each ramp uses the existing k6 script. Warm up for 10 seconds at 100 requests/s, then increase from 100 to 1,000 requests/s in 100 requests/s increments every 10 seconds. Stop at the first step with p95 over 500 ms, failure fraction above 1%, or any dropped arrival. A failure on step one has no lower passing observation. Preserve early failures. A ramp reaching the ceiling without a failure provides a lower bound. Do not retry noisy ramps or adjust predictions after measurement.

## Scoring

Use the median first failing offered step and the existing symmetric error ratio and inclusive 2× rule. Score range coverage inclusively without a resolution allowance. Report width in requests/s. Any censored ramp makes the median a lower bound. Only a bound beyond the upper forecast or twice the point establishes a miss. Spread greater than 1.5× invalidates an arm for decision scoring. Report all six brackets if there are two arms.

Use the whoami counter scorer on synchronized app and database CPU, throttling and memory. Require at least two concordant failing windows with CPU at least 90% of quota, throttled periods increasing, memory below 80%, and errors or p95 at least 200 ms. Trim two seconds from each step boundary. Attribution is inconclusive when both or neither corroborate, or the arm is unreliable. A different corroborated bottleneck is a miss.

An intervention helps when its reliable median rises at least 100 requests/s and misses if the increase is smaller. An intervention lower bound can prove benefit. Score target passage separately when at least two ramps reach and pass the 400 requests/s step. Keep missing and unreliable outcomes inconclusive.
