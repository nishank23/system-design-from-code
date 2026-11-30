# Whoami CPU trial

Forecast before testing:

## Decision: change a setting
- **Why:** service CPU breaks first at 59.15 rps; the target is 1600 rps. `compose.yaml:5` sets `cpus: 0.10`.
- **Change:** `compose.yaml:5` `cpus` from `0.10` to `0.20`
- **Cost:** unknown
- **Check first:** mean service CPU time per completed request from whoami cgroup CPU and successful request counts over the target load window. Below 0.04375 ms, retain 0.10 vCPU.
- **Next limit after this:** service CPU has a modeled breakpoint of 59.15 rps before the change and 118.3 rps after it. The target is still out of reach.
- **Fine grid:** Median last pass 40 → 160 rps. Median first failure 80 → 200 rps. 3/3 doubled-CPU ramps stopped below 1,600 rps.
- **Original grid:** Median first failure 400 → 400 rps. Action score **miss**.
- **Post-change CPU attribution:** Inconclusive (1/3 fine-grid runs).
