# Scale report: orders-functions (fixture)

Infrastructure coverage: complete (computed by check_artifacts.py).
Baseline traffic is assumed at 5 rps; the repo holds no production metrics.
First to fail: sms provider rate limit at 40 rps to 200 rps: the 20 messages per second quota is reached at 40 rps if half of orders ask for a text and at 200 rps if one in ten does (uptake assumed).
