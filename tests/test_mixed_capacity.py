"""Compare mixed workload predictions with a direct utilization search on synthetic traffic."""
import itertools
import unittest

import support
import capacity_calc


class MixedCapacityTests(unittest.TestCase):
    def test_two_routes_sharing_cpu_connections_and_queue(self):
        grid = itertools.product((0.25, 0.5, 0.75), (2, 4, 8), (0, 0.25), (8, 80), (4, 12, 32), (0, 0.5))
        for values in grid:
            with self.subTest(share_replicas_idle_hold_slots_exponent=values):
                self.check_workload(*values)

    def check_workload(self, share, replicas, idle, hold, slots, exponent):
        def route(name, weight, success, cpu, count, ms):
            jobs = dict(value=count, basis="assumed", range=dict(low=count / 2, high=count * 1.5))
            return dict(name=name, share=weight, success_rate=success, components={
                "cpu": dict(cpu_ms=cpu), "pool": dict(hold_ms=hold),
                "jobs": dict(hold_ms=ms, jobs_per_success=jobs)})

        model = dict(
            name="orders", target="10x", scenarios=[1, 10],
            baseline=dict(load=20, load_unit="rps", data_gb=10, status="assumed", source="synthetic scenario"),
            components=[
                dict(name="cpu", type="cpu", instances=replicas, limit=1, limit_source="scenario",
                     background_vcpu=idle, background_cpu_ms=1, basis="assumed", verify_with="CPU per request"),
                dict(name="pool", type="concurrency", limit=16, limit_source="scenario",
                     curve=dict(by="data_gb", exponent=exponent)),
                dict(name="jobs", type="concurrency", limit=slots, limit_source="scenario")],
            endpoints=[route("POST /orders", share, 0.75, 2, 1, 40),
                       route("POST /bulk", 1 - share, 0.5, 18, 2, 80)])
        result = capacity_calc.analyze(model)

        # Compute demand from the two streams without the calculator's aggregation or inverses.
        def usage(rate):
            orders, bulk = rate * share, rate * (1 - share)
            return dict(cpu=idle + (orders * 3 + bulk * 19) / (1000 * replicas),
                        pool=rate * hold * (rate / 20) ** exponent / (1000 * 16),
                        jobs=(orders * 0.75 * 0.04 + bulk * 0.5 * 2 * 0.08) / slots)

        def boundary(bound):
            low, high = 0, 10000
            for _ in range(60):
                mid = (low + high) / 2
                if max(usage(mid).values()) >= bound:
                    high = mid
                else:
                    low = mid
            return high

        first = result["first_failure"]
        full = boundary(1)
        self.assertAlmostEqual(first["break_load"], full)
        self.assertAlmostEqual(usage(full)[first["component"]], 1)
        self.assertAlmostEqual(first["safe_multiplier"] * 20, boundary(0.7))
        target = usage(200)
        self.assertEqual(result["target_ready"], max(target.values()) < 0.7)
        rows = {row["name"]: row for row in result["target"]["components"]}
        for name, row in rows.items():
            self.assertAlmostEqual(row["utilization"], target[name])
            self.assertAlmostEqual(usage(20 * row["safe_multiplier"])[name], 0.7)
        if target["jobs"] >= 0.7:
            arrivals = 200 * (share * 0.75 + (1 - share))
            self.assertAlmostEqual(rows["jobs"]["queue_balance"]["growth"],
                                   max(0, arrivals - arrivals / target["jobs"]))
