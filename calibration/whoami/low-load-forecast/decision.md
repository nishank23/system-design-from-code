## Decision: change a setting
- **Why:** service CPU breaks first at 59.15 rps; the target is 1600 rps. `compose.yaml:5` sets `cpus: 0.10`.
- **Change:** `compose.yaml:5` `cpus` from `0.10` to `0.20`
- **Cost:** unknown
- **Check first:** mean service CPU time per completed request from whoami cgroup CPU and successful request counts over the target load window. Below 0.04375 ms, retain 0.10 vCPU.
- **Next limit after this:** service CPU at 118.3 rps, not enough for the target
