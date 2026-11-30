# Source-only forecast

Decision: measure CPU demand first. Predicted first resource: the whoami process's cgroup CPU quota. Point: 1,250 rps. Range: 625–2,500 rps. At 0.10 CPU seconds/s the budget is 100 CPU ms/s. Divide by 0.16, 0.08 and 0.04 ms/request respectively. The 70% planning threshold at 1,600 rps is 0.04375 ms/request.

Source: one Go net/http process, JSON encoding and per-request interface/address enumeration. No database, pool, queue, delay, TLS or remote call on this route. The reference table has no network-interface/JSON row. The prior comes unchanged from its Go net/http + pgx primary-key row as the closest runtime analogue. One process, negligible background CPU, constant CPU cost per request. Assume the small response and transient allocations fit 128 MiB and loopback traffic does not saturate the VM or client first. Source cannot establish those assumptions. Cost of a quota change is unknown.
