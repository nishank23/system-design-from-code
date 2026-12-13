"""Lock the offline challenge to the two checked deployments and their source excerpts."""
import html
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
PAGE = (ROOT / "docs/challenge.html").read_text(encoding="utf-8")


class ChallengeTests(unittest.TestCase):
    def test_excerpts_from_both_checked_cards(self):
        command = re.search(r'<code id="command">([^<]+)</code>', PAGE).group(1)
        self.assertEqual(command, "python3 -B system-design-from-code/scripts/card_run.py --demo")
        demo = subprocess.run([sys.executable, *command.split()[1:]], cwd=ROOT, check=True,
                              text=True, capture_output=True).stdout
        sync, threaded = demo.split("## threaded_postgres")
        for kind, card, decision in (("sync", sync, "measure first"), ("threaded", threaded, "change a setting")):
            self.assertIn("checks: pass (0 failures)", card)
            self.assertIn("## Decision: " + decision, card)
            excerpts = re.findall(fr'<span data-card="{kind}">([^<]+)</span>', PAGE)
            self.assertGreaterEqual(len(excerpts), 2)
            for line in excerpts:
                self.assertIn(html.unescape(line), card)
        self.assertIn("4 simultaneous across all workers", sync)
        self.assertIn("40 configured connections", sync)
        self.assertIn("At the assumed 40 ms, the target needs 80 slots.", threaded)
        self.assertIn("Database budget 250 less 10 reserved = 240", threaded)
        self.assertIn("10 checked out, 40 waiting", threaded)
        self.assertIn("2000 rps (100x the user-provided baseline of 20 rps)", threaded)
        self.assertIn("`pool_size` from `10` to `25`", threaded)

    def test_visible_configuration_and_caller_bound(self):
        sync = FIXTURES / "docker_postgres"
        threaded = FIXTURES / "threaded_postgres/repo"
        plain = PAGE.replace("<b>", "").replace("</b>", "")
        for name, number in (("Dockerfile", 6), ("app/db.py", 6), ("app/main.py", 11)):
            prefix = f"{name} · line {number}</small><code>"
            snippet = plain.split(prefix)[1].split("</code>")[0]
            self.assertIn(snippet, (sync / "repo" / name).read_text().splitlines()[number - 1])
        self.assertIn('"--threads", "50"', (threaded / "Dockerfile").read_text())
        self.assertIn("max_connections=50", (sync / "repo/docker-compose.yml").read_text())
        model = json.loads((sync / "card-model.json").read_text())
        pool = next(c["checkout_pool"] for c in model["components"] if "checkout_pool" in c)
        self.assertEqual(pool["worker_class"], "sync")
        workers = pool["replicas"] * pool["workers"]
        callers = workers * (pool["threads"] * pool["simultaneous_per_request"] + pool["additional_per_worker"])
        for size in (pool["pool_size"], 25):
            slots = workers * (size + pool["max_overflow"])
            self.assertIn(f"{callers} active requests → {min(callers, slots)} of {slots} slots", PAGE)
        self.assertIn(plain.split('<p id="prompt">')[1].split('</p>')[0], (ROOT / "README.md").read_text())
