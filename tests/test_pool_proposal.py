import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class PoolProposalTests(unittest.TestCase):
    def make(self, workers=6, *, threaded=False, shared=False, legacy=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.out = self.root / "inventory", self.root / "run"
        base = support.FIXTURES / "docker_postgres"
        shutil.copytree(base / "repo", self.repo)
        if threaded:
            base = support.FIXTURES / "threaded_postgres"
            shutil.copytree(base / "repo", self.repo, dirs_exist_ok=True)
        m = json.loads((base / "card-model.json").read_text())
        c, db = m["components"][-2:]
        if not threaded:
            cmd = f"command: gunicorn --workers {workers} --worker-class sync app.main:app"
            p = self.repo / "docker-compose.yml"
            p.write_text(p.read_text().replace("    build: .", "    build: .\n    " + cmd))
            p = self.repo / "app/db.py"
            p.write_text(p.read_text().replace("pool_size=10", "pool_size=8"))
            with (self.repo / "app/main.py").open("a") as f:
                f.write('\n@app.get("/health")\ndef health():\n    return "OK"\n')
            m.update(target="10x", name="inventory")
            launch = dict(cite="docker-compose.yml:4", quote=cmd)
            m["components"][0].update(limit=workers, limit_source=cmd, evidence=[launch])
            c.update(limit=8 * workers, limit_factors=[workers, 8], limit_source=f"{workers} workers, pool_size=8")
            c["evidence"][:2] = [launch, dict(cite="app/db.py:6", quote="pool_size=8, max_overflow=0")]
            c["checkout_pool"].update(workers=workers, pool_size=8)
            db["evidence"][0]["cite"] = "docker-compose.yml:13"
        if shared:
            shutil.copytree(base / "shared", self.repo, dirs_exist_ok=True)
            peer = copy.deepcopy(c)
            peer.update(name="reports", label="report connections", per_request=0, limit=160, limit_factors=[4, 4, 10])
            peer["evidence"].append(dict(cite="compose.reports.yml:6", quote="replicas: 4"))
            peer["checkout_pool"].update(replicas=4)
            del peer["checkout_pool"]["contention"]
            m["components"].append(peer)
        c["checkout_pool"]["proposed_pool_size"] = 25
        if not legacy:
            m["pool_proposal"] = dict(component=c["name"], requested_size=25, caller="app/main.py:11-12")
        self.cli("start")
        coverage = self.out / "infra-coverage.json"
        doc = json.loads(coverage.read_text())
        for e in doc["files"]:
            (self.repo / e["path"]).read_text()
            e["read_status"] = "complete"
        coverage.write_text(json.dumps(doc))
        self.cli("traffic")
        (self.out / "model.json").write_text(json.dumps(m))
        self.cli("draft")
        card = json.loads((self.out / "decision.draft.json").read_text())["cards"][0]
        if not card["check_first"]["what"]:
            card["check_first"].update(what="mean worker occupancy", source="request traces", window="peak hour",
                                       threshold=dict(operator="at least", value=workers * 3.5, unit="ms"),
                                       outcome="check dispatch delay")
        return card

    def cli(self, stage, ok=True):
        args = ["check_artifacts.py", "--mode", "card"] if stage == "check" else ["card_run.py", stage]
        args[0] = support.SCRIPTS / args[0]
        p = subprocess.run([sys.executable, "-B", *args, "--repo", self.repo, "--out", self.out],
                           cwd=self.root, text=True, capture_output=True, timeout=20)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def finish(self, card, ok=True):
        (self.out / "decision.json").write_text(json.dumps({"cards": [card]}))
        return self.cli("finish", ok)

    def test_secondary_proposal_and_tampering(self):
        card = self.make()
        self.assertEqual(card["component"], "Gunicorn request slots")
        self.assertEqual(card["decision"], "keep")
        self.assertIsNone(card["change"])
        self.assertFalse((self.out / "next.json").exists())
        self.assertIn("48 → 150", self.finish(card))
        self.cli("check")
        for bad in [dict(card, context=card["context"] + " Proposed configured maximum 49."),
                    dict(card, pool_proposal=dict(card["pool_proposal"], proposed_total=49))]:
            self.assertIn("pool_proposal", self.finish(bad, False))
        self.finish(card)
        md = self.out / "decision.md"
        md.write_text(md.read_text().replace("150", "49"))
        self.assertIn("decision.md", self.cli("check", False))
        self.finish(card)
        path = self.out / "model.json"
        original = path.read_text()
        for key, value in (("proposed_pool_size", 24), ("simultaneous_per_request", 2), ("worker_class", "gthread"),
                           ("threads", 2), ("additional_per_worker", 1)):
            m = json.loads(original)
            m["components"][1]["checkout_pool"][key] = value
            path.write_text(json.dumps(m))
            self.cli("check", False)
        for kind in ("user", "quote", "caller"):
            m = json.loads(original)
            if kind == "user":
                m["pool_proposal"]["requested_size"] = 24
            elif kind == "caller":
                m["pool_proposal"]["caller"] = "app/db.py:6"
            else:
                m["components"][1]["evidence"][1]["quote"] = "pool_size=9, max_overflow=0"
            path.write_text(json.dumps(m))
            self.cli("check", False)
        path.write_text(original)
        handler = self.repo / "app/main.py"
        handler.write_text(handler.read_text().replace("engine.connect()", "other.connect()"))
        self.cli("check", False)

    def test_worker_count(self):
        card = self.make(workers=5)
        p = card["pool_proposal"]
        self.assertEqual((p["current_total"], p["proposed_total"], p["caller_bound"]), (40, 125, 5))
        self.finish(card)
        self.cli("check")

    def test_legacy(self):
        card = self.make(legacy=True)
        self.assertNotIn("pool_proposal", card)
        self.finish(card)
        self.cli("check")

    def test_threaded_and_shared(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                card = self.make(threaded=True, shared=shared)
                if shared:
                    self.assertEqual(card["decision"], "measure first")
                    self.assertEqual(card["pool_proposal"]["uncertain_clients"], ["reports"])
                else:
                    self.assertEqual(card["decision"], "change a setting")
                    self.assertEqual(card["change"]["new"], 25)
                    card["check_first"].update(what="checkout waiters", source="pool events", window="peak hour",
                        threshold=dict(operator="at most", value=0, unit="waiters"), outcome="keep current size")
                    step = dict(title="try 25", changes={card["component"]: dict(limit=100)},
                                monthly_cost_delta=None, cost_status="unknown")
                    (self.out / "next.json").write_text(json.dumps({"steps": [step]}))
                self.finish(card)
                self.cli("check")
