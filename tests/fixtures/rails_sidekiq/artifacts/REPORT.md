# Scale report: timeline (fixture)

Infrastructure coverage: complete (computed by check_artifacts.py).
Baseline traffic is assumed at 4 rps.
First to fail: sidekiq job threads at 20 rps to 80 rps (most likely 40 rps; the 250 ms job time is assumed).
