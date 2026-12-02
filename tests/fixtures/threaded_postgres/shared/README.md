# Shared Postgres control

The Compose overlays extend the existing threaded fixture. The reports service also runs the Flask app, with four replicas, four workers per replica and ten slots per worker. Its configured maximum is 160. The synthetic peak-sessions fixture separately stipulates that reports needs all 160 on this instance during the web peak. It represents the fleet total and includes all open connections.

The web proposal is 25 slots per worker. Four web pools would use 100 slots. Postgres has 250, with ten reserved once for the instance. After the 160 for reports, web has 80, or 20 per pool with zero overflow. At the modeled web demand of 80 checkouts, that leaves no spare checkout capacity.

Run the calculator, draft, renderer and checker regressions from the repository root:

```sh
PYTHONPATH=tests python3 -B -m unittest test_decision_card.PoolCallerTests
```

The tests also remove the observation, retain the original single-service fixture, and route reports to an independent instance using the separate overlay. Without the observation, 25 fits only if reports uses at most 140 sessions during the web peak. Check timestamp-aligned session counts by application name on the shared instance.

The target-load regression uses `reporting-current.json` for the 40 sessions observed at 20 rps. At 2,000 rps, two reporting checkouts per request held for 40 ms model 160 concurrent checkouts. The separate synthetic schedule in `reporting-overlap.json` establishes that this workload runs during the web target. The card budgets 160 once, rejects 25, and accepts 20. Removing the schedule produces **measure first**: count open sessions by application name in the same 2,000 rps web window, including idle sessions. Four pools of 25 fit if reporting has at most 140 sessions. The shared-instance positive control models 120 overlapping sessions and accepts 25.
