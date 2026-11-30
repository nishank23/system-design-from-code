## Decision: measure first
- **Why:** Today's peak is unknown. The source establishes no resource ceiling for 10x traffic. The breakpoint and target readiness are unknown. The workload appears in `app.go:79` (`mux.Handle("/", handle(whoamiHandler, verbose))`).
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** Count requests per minute and divide by 60 from ingress access logs across all replicas over the busiest minute in 7 days. Rerun the target with that peak as baseline.load.
- **Next limit after this:** unknown
