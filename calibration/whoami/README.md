# How much traffic can a tenth of a CPU serve?

Traefik's **whoami v1.10.3** supplied none of the skill's defaults. Its `GET /api` handler reads the hostname and local interface addresses and encodes the result as JSON. The experiment pinned the source commit and verified the same revision on the arm64 release image. One Go process had 0.10 vCPU and 128 MiB. The design target was 1,600 offered requests/s. [Pinned handler](https://github.com/traefik/whoami/blob/dec1ed84e37648285d4ddfae911344483c77906b/app.go#L245-L275) · [Workload, limits and scoring rules](protocol.md)

## Predictions frozen before saturation

| Evidence available | Decision | Predicted first resource | Baseline breakpoint, requests/s |
|---|---|---|---|
| Upstream source and local limits | Measure service CPU time per completed request | Service CPU quota | 1,250, range 625–2,500 |
| Same inputs plus three low-load CPU samples | Double quota from 0.10 to 0.20 vCPU | Service CPU quota | 59.15, range 44.04–78.06 |

The source review supplied the model inputs. The normal card workflow calculated capacity, drafted the decision and checked the completed card. The model borrowed the skill's Go primary-key lookup estimate of 0.04–0.16 CPU ms/request. No default covered interface enumeration. Dividing 100 CPU ms/s by the assumed 0.08 ms/request gave 1,250 requests/s. At the 1,600 target, 70% utilization allows 0.04375 ms/request. The assumed range crossed that threshold. [Source-only card](source-only/decision.md) · [Assumptions](source-only/forecast.md)

The first 40-requests/s window used 56.63% of the quota, above the registered 50% low-load ceiling. A documented amendment lowered the rate to 10 before any saturation test. Three 20-second windows then completed 603 requests with zero errors or drops. They used 1.281, 2.271 and 1.520 CPU ms/request. The combined estimate gave **100 / 1.69051 = 59.15 requests/s**. The interval uses the largest and smallest observed CPU costs and assumes they transfer to higher load. Doubling the quota predicted 118.3 requests/s. [Rejected sample](evidence/low-load/low-load.json) · [Amendment](low-load-amendment.md) · [Accepted counters](evidence/low-load-10/low-load.json) · [Second card](low-load-forecast/decision.md)

The [operator card after the experiment](observed-card.md) shows the modeled and observed changes separately. Reproduce it offline with `python3 -B calibration/whoami/observed_card.py`.

## Load test

The existing local k6 procedure ran three ramps per CPU setting. Each ramp stopped at the first offered step with p95 above 500 ms, errors above 1%, or a dropped arrival. The primary ramps ran November 28, 2026 on an 8-vCPU, 6,928-MiB Docker VM. All six failed at their first 400-requests/s step. That triggered the finer 40-requests/s grid registered before the first ramp. Both fine arms ran November 29. CPU quota was the sole configuration change within each comparison. [Conditional test rule](floor-resolution.md) · [One-line intervention](cpu-doubled.yaml)

| Scored question | Primary grid, 400 requests/s per step | Conditional grid, 40 requests/s per step |
|---|---|---|
| Did service CPU saturate first on baseline? | **Hit.** All 3 failing windows met the CPU, throttling and memory criteria. | **Hit.** 2 of 3 met all criteria. All 3 broke on latency, with zero errors and drops. |
| Did the median first failing step fall in the source-only range of 625–2,500? | **Miss.** Median 400. | **Miss.** Median 80. |
| Did it fall in the low-load range of 44.04–78.06? | **Miss.** Median 400. | **Miss.** Median 80, just above the upper bound. Whether the exact onset fell inside the range is **inconclusive**. |
| Did doubling CPU raise the median by at least one step? | **Miss.** Both medians were 400. | **Hit.** Median rose from 80 to 200, three full steps. Neither configuration reached 1,600. |

At the primary failure the baseline used 90.7–99.5% of its quota, added 42–44 throttled periods per sampled window and used at most 68.02 MiB of its 128 MiB limit. Baseline p95 exceeded 5 seconds. Doubling CPU reduced p95 to 1.44–3.37 seconds at 400 requests/s, still above the 500 ms limit. [Primary baseline](evidence/baseline/whoami.json) · [Doubled CPU](evidence/doubled/whoami.json) · [Scored windows](evidence/scores.json)

On the finer grid every baseline run passed 40 and failed at 80. With doubled CPU the last passes were **160 / 200 / 160** and the first failures were **200 / 240 / 200**. Both arms met the registered repeatability rule. The runner's separate factor-of-two check on the 59.15 point forecast failed on the primary grid (6.76×) and passed on the fine grid (1.35×). The second card also predicted CPU would remain limiting after the change. Attribution at the fine-grid treatment breakpoint was **inconclusive**: one of three windows corroborated CPU, one fell below threshold and one lacked a complete sample interval. [Fine baseline](evidence/fine-baseline/whoami.json) · [Fine doubled](evidence/fine-doubled/whoami.json) · [Treatment counters](evidence/fine-doubled/telemetry.json)

To audit the primary scores offline, run `python3 calibration/whoami/score.py` from the repository root. The reproduction guide verifies the checksums, recreates both decision cards and reruns both grids with pinned images. [Commands](reproduce.md) · [Raw evidence](evidence/)
