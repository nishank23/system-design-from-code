## Decision: keep
- **Why:** route rate limit is the first limit, at 40 rps; the target is 10 rps (10x the user-provided baseline of 1 rps). `service.conf:1` sets `rate_limit = 40 # 1e99be9d9054ab25b9652313`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** peak request rate from ingress request counts over busiest minute of the last seven days. Above 4 rps, Above 4 rps, rerun the model; ten times that peak exceeds the route limit.
- **Next limit after this:** route rate limit at 40 rps
