# node_redis: why the prediction missed

**Wrong input:** `node event loop` `hold_ms` 1 (range 0.5 to 3, assumed): the CPU time per request was about 0.15 ms, below even the range's low end.

| | rps |
|---|---|
| Predicted first failure: `node event loop` | 1,000 (range 333 to 2,000) |
| Measured break, median of 6,750 / 6,750 / 6,500 | 6,750 |
| Ratio | 6.75x, prediction too low |

The component was right. At the break the Node container was at 100% of its 1 vCPU while Redis used about 11%, so the single event loop ran out first, as the model said. The input was wrong: one vCPU at 6,750 requests per second means about 1 / 6,750 s = 0.15 ms of CPU per request for an Express route with two pipelined Redis commands. The model assumed 1 ms, a figure closer to a request that does real work in JavaScript.

What a model would need: CPU per request measured on the running process (event loop utilisation, or CPU seconds over requests served) instead of an assumed millisecond. A range should be wide enough to cover a thin I/O route; the 0.5 ms low end was not.

`redis commands` was not tested: at 6,750 rps it served 13,500 commands per second at 11% CPU, far below the assumed 50,000 limit.


## Re-modelled from static code with the default ranges (2026-11-20)

`references/limits.md` now gives assumed CPU and hold times by runtime and operation, from the recorded evidence
only. `tests/test_calibration.py` (`DefaultRangeTests`) rebuilds this model in memory from the code and those rows:

- The two CPU limits in `compose.override.yml` (`:7` api, `:16` Redis, `cpus: "1"` each) each get a `cpu`
  component citing the line. The locked model has neither, so `check_artifacts.py` now fails it.
- One Node process has one event loop, so its limit is CPU: the `node event loop` concurrency component (a hold
  time standing in for CPU time) becomes the api's `cpu` component, limit 1 vCPU. The api is Node.js 22 and
  Express, a key-value read: 0.15 ms of CPU (0.075 to 0.3). Redis, a key-value read of two commands: 0.016 ms.
- `redis commands` keeps its assumed 50,000 commands per second.

First failure: the app container's CPU at 6,667 rps (3,333 to 13,333), against 6,750 measured: 1.01x.

Why it lands, and why that proves little: there is no steady-rate CPU measurement for this stack. The Node row is
1 vCPU over this stack's own break (6,750 rps), so the re-model restates the break. What the case does show is the
component: CPU, not an event-loop hold time, and a range wide enough to hold a thin I/O route.

The rows were set from the four calibration stacks themselves, so this re-model checks that the defaults reproduce their sources, not that they transfer to a new stack. That would take a fifth stack, measured after the rows were fixed. The locked prediction is unchanged; `calibration/predictions.sha256` still holds its hash.
