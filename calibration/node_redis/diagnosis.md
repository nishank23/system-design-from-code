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
