## Decision: measure first
- **Why:** service CPU breaks first at 625 rps to 2500 rps; the target is 1600 rps. The assumed cpu_ms of service CPU decides it: below 0.0437 ms the action changes. `compose.yaml:5` sets `cpus: 0.10`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** CPU seconds per request for service CPU from whoami cgroup CPU delta divided by completed GET /api requests over three 20-second windows at 40 rps after warm-up. Below 0.04375 ms, keep the current capacity.
- **Next limit after this:** unknown
