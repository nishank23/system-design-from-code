"""Scripted developer verification. No participant observations."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        self.repo = self.cwd / "service with spaces"
        shutil.copytree(support.FIXTURES / "docker_postgres/repo", self.repo)
        self.cmd = [sys.executable, "-B", str(support.SCRIPTS / "card_run.py"), "analyze",
                    "--repo", str(self.repo), "--target", "10x"]

    def snapshot(self, directory):
        return {str(p.relative_to(directory)): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in directory.rglob("*") if ".scale-plan" not in p.relative_to(directory).parts}

    def invoke(self, *args, answers=None, status=0):
        before = self.snapshot(self.repo)
        stdin = {"stdin": subprocess.DEVNULL} if answers is None else {"input": answers}
        done = subprocess.run(self.cmd + list(args), cwd=self.cwd, capture_output=True, text=True,
                              timeout=15, **stdin)
        text = done.stdout + done.stderr
        self.assertEqual(done.returncode, status, text)
        self.assertEqual(self.snapshot(self.repo), before)
        self.assertNotIn("Traceback", text)
        if status == 0:
            self.assertIn("checks: pass", text)
            self.assertIn("**Check first:**", text)
            self.assertIn("## Decision:", text)
        else:
            self.assertNotIn("checks: pass", text)
        self.out = Path(text.splitlines()[0].removeprefix("Run directory "))
        return text

    def load(self, name="model"):
        return json.loads((self.out / (name + ".json")).read_text())

    def export(self):
        path = self.repo / "metrics" / "peak.csv"
        path.parent.mkdir()
        path.write_text("time,requests,workload\n" + "".join(
            f"2026-11-01T{h:02d}:00:00Z,{3600*(h+1)},items\n" for h in range(24)))
        return ["--metrics", "metrics/peak.csv", "--timestamp", "time", "--count", "requests",
                "--bucket-seconds", "3600"]

    def test_closed_stdin_and_exact_rerun(self):
        text = self.invoke()
        self.assertIn("Dockerfile:6", text)
        self.assertIn("measure first", text)
        self.assertEqual(self.out.parent, self.repo / ".scale-plan")
        self.assertRegex(self.out.name, r"^\d{8}T\d{6}\.\d{6}Z")
        self.assertIsNone(self.load()["baseline"]["load"])
        self.assertIsNone(self.load("capacity")["target_ready"])
        self.assertFalse((self.out / "next.json").exists())
        retry = shlex.split(text.splitlines()[-1])
        self.assertEqual(retry, self.cmd + ["--interactive"])
        previous = self.snapshot(self.out)
        old = self.out
        self.invoke("--interactive", answers="20\n")
        self.assertEqual(self.load()["baseline"]["status"], "user-provided")
        self.assertEqual(self.load("capacity")["target"]["load"], 200)
        self.assertNotEqual(old, self.out)
        self.assertEqual(self.snapshot(old), previous)

    def test_known_peak_and_range_decision(self):
        self.assertIn("Decision: keep", self.invoke("--peak-rps", "20"))
        self.assertEqual(self.load()["baseline"]["status"], "user-provided")
        text = self.invoke("--peak-rps", "200")
        self.assertIn("Decision: measure first", text)
        self.assertIn("1.4 ms", text)
        self.assertEqual(self.load("decision")["cards"][0]["next_limit"]["status"], "unknown")
        self.assertFalse((self.out / "next.json").exists())

    def test_export_replay_and_tamper(self):
        args = self.export()
        self.assertIn("busiest 3600 s", self.invoke(*args))
        base = self.load()["baseline"]
        self.assertEqual((base["load"], base["status"], base["source"]), (24, "measured", "metrics/peak.csv:2-25"))
        path = self.repo / args[1]
        path.write_text(path.read_text().replace("86400,items", "90000,items"))
        result = subprocess.run([sys.executable, "-B", str(support.SCRIPTS / "check_artifacts.py"),
                                 "--repo", self.repo, "--out", self.out, "--mode", "card"],
                                cwd=self.cwd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("25 rps", result.stdout)

    def test_short_or_invalid_export_is_not_a_measurement(self):
        args = self.export()
        path = self.repo / args[1]
        path.write_text(path.read_text().replace("86400,items", "oops,items"))
        self.assertIn("row 25", self.invoke(*args, status=2))
        path.write_text("\n".join(path.read_text().splitlines()[:8]))
        self.assertIn("24 hours", self.invoke(*args, status=2))
        self.assertFalse((self.out / "decision.json").exists())

    def test_bad_input_and_conflicts(self):
        for value in ("-1", "nan", "inf", "twenty"):
            self.assertIn("requests/s", self.invoke("--peak-rps", value, status=2))
        self.assertIn("conflict", self.invoke("--peak-rps", "4", "--metrics", "x.csv", status=2))
        self.assertIn("requests/bucket", self.invoke("--metrics", "x.csv", status=2))
        self.assertIn("requests/s", self.invoke("--peak-invocations-per-second", "1", status=2))

    def test_conflicts_precede_review_and_supplied_peak_needs_no_prompt(self):
        self.assertNotIn("Enter for unknown", self.invoke("--interactive", "--peak-rps", "20"))
        (self.repo / "alternate").mkdir()
        (self.repo / "alternate/Dockerfile").write_text('CMD ["gunicorn", "--workers", "30", "other:app"]\n')
        output = self.invoke("--interactive", "--peak-rps", "20", "--metrics", "peak.csv", status=2)
        self.assertIn("conflict", output)
        self.assertIn("requests/s", output)
        self.assertNotIn("Have you reviewed", output)

    def test_unknown_and_cancellation(self):
        self.invoke("--interactive", answers="I don’t know\n")
        self.assertIsNone(self.load()["baseline"]["load"])
        for answer in ("q\n", ""):
            self.assertIn("Cancelled", self.invoke("--interactive", answers=answer, status=130))
            self.assertFalse((self.out / "checks.json").exists())

    def test_explicit_output_cannot_clobber(self):
        out = self.cwd / "result with spaces"
        self.invoke("--out", str(out))
        previous = self.snapshot(out)
        self.assertIn("already exists", self.invoke("--out", str(out), status=2))
        self.assertEqual(self.snapshot(out), previous)

    def test_concurrent_runs_have_disjoint_paths(self):
        before = self.snapshot(self.repo)
        procs = [subprocess.Popen(self.cmd, cwd=self.cwd, stdin=subprocess.DEVNULL, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(3)]
        for proc in procs:
            text, _ = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, text)
        self.assertEqual(len(list(self.repo.glob(".scale-plan/*/checks.json"))), 3)
        self.assertEqual(self.snapshot(self.repo), before)

    def test_only_explicitly_reviewed_file_is_complete(self):
        for name in ("alternate", "other"):
            (self.repo / name).mkdir()
            (self.repo / name / "Dockerfile").write_text('CMD ["gunicorn", "--workers", "30", "other:app"]\n')
        output = self.invoke("--peak-rps", "20", status=2)
        self.assertIn("alternate/Dockerfile:1", output)
        self.assertIn("--interactive", output)
        self.assertIn("less -N", output)
        self.assertNotIn("set its read_status", output)
        self.invoke("--interactive", "--peak-rps", "20", answers="yes\nq\n", status=130)
        coverage = self.load("infra-coverage")
        self.assertEqual(coverage["inspection"]["reviewed_files"], ["alternate/Dockerfile"])
        self.assertEqual(coverage["unread_files"], ["other/Dockerfile"])
        self.invoke("--interactive", "--peak-rps", "20", answers="yes\nunknown\n", status=2)
        coverage = self.load("infra-coverage")
        self.assertEqual(coverage["inspection"]["reviewed_files"], ["alternate/Dockerfile"])
        self.assertEqual(coverage["unread_files"], ["other/Dockerfile"])
        viewed = self.invoke("--interactive", "--peak-rps", "20", answers="view\nyes\nyes\n")
        self.assertIn('1  CMD ["gunicorn", "--workers", "30"', viewed)
        self.assertTrue(self.load("infra-coverage")["inspection"]["human_review"])
        self.assertEqual(self.load()["components"][0]["limit"], 4)

    def test_conflicting_command_cannot_be_confirmed_away(self):
        compose = self.repo / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("build: .", "build: .\n    command: gunicorn -w 10 app.main:app"))
        text = self.invoke("--interactive", answers="yes\n", status=2)
        self.assertIn("docker-compose.yml:4", text)
        self.assertIn("Pending", text)
        self.assertFalse(self.load("infra-coverage")["inspection"]["human_review"])

    def test_unsupported_deployment(self):
        (self.repo / "docker-compose.yml").unlink()
        text = self.invoke(status=2)
        self.assertIn("Point --repo", text)
        self.assertIn("Flask", text)
        self.assertFalse((self.out / "model.json").exists())

    def test_artifact_failure_reaches_the_terminal(self):
        compose = self.repo / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("  db:", "  other:\n    image: other\n    cpus: 2\n  db:"))
        text = self.invoke(status=1)
        self.assertIn("CPU limit at docker-compose.yml:12", text)
        self.assertIn("checks: fail", text)
        self.assertTrue(self.load("checks")["failures"])

    def test_lambda_uses_invocation_rate(self):
        self.repo = self.cwd / "lambda"
        shutil.copytree(support.FIXTURES / "terraform_lambda/repo", self.repo)
        self.cmd[self.cmd.index("--repo") + 1] = str(self.repo)
        self.assertIn("invocations/s", self.invoke("--peak-rps", "20", status=2))
        text = self.invoke("--peak-invocations-per-second", "20")
        self.assertIn("200 invocations/s", text)
        self.assertIn("consumed write units", text)
        self.assertIsNone(self.load("decision")["cards"][0]["break_point"])

    def test_verified_dispatch_trial_and_unknown_cost(self):
        observation = dict(workload="app/main.py:9", window="2026-11-01T12:00:00Z/PT5M",
                           rps=2000, workers=4, mean_worker_ms=1.6, dispatch_queue_ms=3, downstream_queue_ms=0,
                           cpu_utilization=.4, database_utilization=.35)
        sample = self.repo / "dispatch.json"
        sample.write_text(json.dumps(observation))
        args = ["--peak-rps", "200", "--worker-sample", sample.name]
        pending = self.invoke("--worker-sample", sample.name, status=2)
        self.assertIn("peak in requests/s", pending)
        rerun = shlex.split(pending.splitlines()[-1])
        self.assertEqual(rerun, self.cmd + ["--interactive", "--worker-sample", sample.name])
        recovered = self.invoke(*rerun[len(self.cmd):], answers="200\n")
        self.assertIn("Decision: change a setting", recovered)
        output = self.invoke(*args)
        self.assertIn("Decision: change a setting", output)
        self.assertIn("3125 rps", output)
        self.assertIsNone(self.load("decision")["cards"][0]["cost"]["amount"])
        step = self.load("next")["steps"][0]
        self.assertEqual(step["changes"]["Gunicorn request slots"]["limit"], 5)
        self.assertEqual(step["changes"]["SQLAlchemy checkout pool"]["limit"], 50)
        guided = self.invoke("--interactive", answers="200\ndispatch.json\n")
        self.assertIn("Decision: change a setting", guided)
        sample.write_text(json.dumps(dict(observation, workload="another-service")))
        self.assertIn("Identify this handler", self.invoke(*args, status=2))
        sample.write_text(json.dumps(dict(observation, rps=12)))
        self.assertIn("2000 requests/s", self.invoke(*args, status=2))
        sample.write_text(json.dumps(dict(observation, dispatch_queue_ms=0)))
        self.assertIn("Decision: measure first", self.invoke(*args))
        self.assertFalse((self.out / "next.json").exists())

    def test_service_and_handler_selection_with_replay(self):
        compose = self.repo / "docker-compose.yml"
        compose.write_text(compose.read_text().replace("  db:\n", "  webui:\n    build: ./ui\n  db:\n"))
        app = self.repo / "app/main.py"
        app.write_text(app.read_text() + '\n@app.get("/health")\ndef status():\n    return "OK"\n')
        route = "/items/<int:item_id>"
        self.assertIn("api, webui", self.invoke(status=2))
        self.assertIn("/health", self.invoke("--service", "api", status=2))
        self.assertIn("--route", self.invoke("--service", "api", "--route", "/typo", status=2))
        text = self.invoke("--interactive", answers=f"api\n{route}\n20\n")
        self.assertIn("Excludes other traffic", text)
        self.assertEqual(self.load()["selection"], dict(service="api", route=route))
        self.assertEqual(self.load("capacity")["target"]["load"], 200)
        args = ("--service", "api", "--route", route, "--peak-rps", "20")
        self.assertIn("Decision: keep", self.invoke(*args))
        app.write_text(app.read_text().replace('return "OK"', 'return engine.connect()'))
        cmd = [sys.executable, "-B", support.SCRIPTS / "check_artifacts.py", "--repo", self.repo,
               "--out", self.out, "--mode", "card"]
        checked = subprocess.run(cmd, text=True, capture_output=True)
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn("other callers", checked.stdout)
        self.assertIn("--route-peak", self.invoke(*args, status=2))
        app.write_text(app.read_text().replace('return engine.connect()', 'return "OK"'))
        compose.write_text(compose.read_text().replace("build: ./ui", "build: ./ui\n    environment:\n"
                                                      "      DATABASE_URL: postgresql://app@db:5432/other"))
        self.assertIn("overlapping sessions", self.invoke(*args, status=2))

    def test_distinct_database_with_shared_name_prefix(self):
        compose = self.repo / "docker-compose.yml"
        original = compose.read_text()
        for peer in ("postgresql://reader@db_archive:5432/other", "postgresql://db_archive/other",
                     "postgresql://db:secret@db_archive/other",
                     "postgresql://db_archive/other?application_name=reports"):
            compose.write_text(original.replace("  db:\n", "  reports:\n    environment:\n"
                               f"      DATABASE_URL: {peer}\n  db_archive:\n    image: postgres:16\n  db:\n"))
            self.assertIn("Decision: keep", self.invoke("--peak-rps", "20"))
        for peer in ("postgresql://reader@DB:5432/other", "postgresql://db/other", "db:5432",
                     "postgresql://archive/other?host=db", "postgresql://db,archive/other", "${REPORT_URL}",
                     "host=db port=5432", "//reader@db/other", "postgresql://archive/other?service=app",
                     "host=archive,db", "postgresql://archive:invalid/other", "postgresql://db:6432/other"):
            compose.write_text(original.replace("  db:\n", "  reports:\n    environment:\n"
                               f"      DATABASE_URL: {peer}\n  db:\n"))
            self.assertIn("overlapping sessions", self.invoke("--peak-rps", "20", status=2), peer)
