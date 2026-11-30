# What can 10× tell us without today's peak?

Both original README prompts ran in fresh Codex sessions against Traefik whoami v1.10.3, revision `dec1ed84e37648285d4ddfae911344483c77906b`. Each had the candidate skill, a clean source checkout, no traffic export, no reported peak and no calibration overlay. Each ran `start`, `traffic`, `draft` and `finish` once. Both first checks passed. These were agent sessions, separate from the five-person usability test. [Verbatim prompts, command counts and hashes](prompt-receipts.json)

| Request | Source cited | Checked result |
|---|---|---|
| “Will this cope with 10x our load? Don't modify the code.” | Default route registration, `app.go:79` | Measure first. [Card](original-card.md) |
| README prompt asking for a checked card under 150 words | Response streaming, `app.go:204` | Measure first. [Card](retest-card.md) |

The source shows which code handles a request. It supplies neither a traffic peak nor a deployed throughput ceiling. Both models recorded `baseline.load: null` and an empty component list. Absolute breakpoint, present-day threshold, absolute target and target readiness remained unknown. Both cards asked for the highest one-minute request count across all ingress replicas over seven days, divided by 60. Supplying a test peak of 0.5 rps on the same source-only checkout establishes a 5 rps target. The card still says **measure first**, and now asks whether sustainable throughput meets 5 rps within the service objectives.

## When an absolute limit can be calculated

A separate deterministic replay kept the two historical pilots' **assumed** response sizes and bandwidth, removed their illustrative 10 and 20 rps baselines, and passed each model through the same commands. Both checked cards gave an egress range and the earliest present-day peak at which 10× could reach its low end. Neither assumption set establishes whoami's deployed capacity.

| Resource assumptions | Absolute egress breakpoint | Present peak threshold at 10× |
|---|---:|---:|
| 125,000,000 bytes/s and 64 KiB–10 MiB per request | 11.92–1,907 rps | 1.192 rps |
| 100 MiB/s and 0.001–10 MiB per request | 10–100,000 rps | 1 rps |

In the second model, 100 MiB/s divided by 10 MiB/request gives 10 rps. Dividing by the growth factor gives **1 rps today**. Target utilization and target readiness were null in both runs.

**Round trip.** A simulated operator then reported 30 requests in the busiest minute, or **0.5 rps**, against the same checkout and second resource model. The checked decision changed from **measure first** to **keep**. At 10×, the target is 5 rps. With the stated 1 MiB response, modeled utilization is 5%. At the upper assumed 10 MiB response it reaches 50%, below the model's 70% warning level. The supplied value is regression data. The deployed bandwidth remains unknown.

## Reproduce

From the skill repository root, use Python 3.9+ and Git. The two saved source-only models reproduce the recorded agent cards byte for byte. The script also prints the two assumption-based cards and the supplied-peak card, runs each checker, and verifies that the upstream checkout stays clean.

```sh
work=$(mktemp -d)
git clone --quiet --depth 1 --branch v1.10.3 https://github.com/traefik/whoami.git "$work/source"
python3 -B calibration/whoami/pilot-replay/replay.py "$work/source" "$work/results"
```

For an offline regression with a **configured** limit, run the following test. Its fixture sets 25 database writes/s with one write per request. The unknown-peak card gives 2.5 rps as today's threshold. Supplying a test peak of 1 rps produces a checked **keep** at 10 rps and 40% utilization.

```sh
PYTHONPATH=tests python3 -B -m unittest test_decision_card.RelativeTargetCommandTests.test_null_peak_round_trip_on_same_source
```

During development the first live prompt replays still needed repairs. Both encountered the absence of a finite resource limit. They also encountered card-edit errors, including changing the generated null change field or exceeding the word limit. The final two fresh sessions above ran after empty resource lists and direct finishing of the generated card were supported.
