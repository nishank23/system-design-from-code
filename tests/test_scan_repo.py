"""scan_repo: candidate capacity settings, with the same exclusions as check_artifacts."""
import json
import tempfile
import unittest
from pathlib import Path

import support
import check_artifacts
import scan_repo

FILES = {
    # Python
    "app/db.py": 'engine = create_engine(URL, pool_size=10, max_overflow=0)\nrequests.get(url, timeout=5)\n',
    "gunicorn.conf.py": "workers = 4\nthreads = 2\n# workers = 99\nbacklog = 2048\n",
    "celeryconfig.py": 'worker_concurrency = int(os.environ.get("CELERY_CONCURRENCY", 8))\n',
    # Ruby
    "config/puma.rb": 'workers ENV.fetch("WEB_CONCURRENCY") { 2 }\nthreads threads_count, threads_count\n'
                      "worker_timeout 60\n",
    "config/database.yml": 'production:\n  pool: <%= ENV.fetch("DB_POOL") { 5 } %>\n',
    "config/sidekiq.yml": ":concurrency: 10\n",
    # Node
    "src/db.js": "const pool = mysql.createPool({ connectionLimit: 10 });\n"
                 "const size = process.env.UV_THREADPOOL_SIZE || 16;\n",
    "functions/index.js": "exports.api = onRequest({ maxInstances: 10, concurrency: 80, timeoutSeconds: 60 }, app);\n",
    "ecosystem.config.js": "module.exports = { apps: [{ instances: 4, max_memory_restart: '300M' }] };\n",
    # Go
    "internal/db.go": "db.SetMaxOpenConns(25)\ndb.SetMaxIdleConns(5)\nsrv := &http.Server{ReadTimeout: 10 * time.Second}\n",
    # Java
    "src/main/resources/application.properties":
        "spring.datasource.hikari.maximum-pool-size=20\nserver.tomcat.threads.max=200\n",
    "src/main/java/Db.java": "config.setMaximumPoolSize(15);\nexecutor.setQueueCapacity(500);\n",
    "Dockerfile.jvm": 'ENV JAVA_OPTS="-Xmx512m -Xms256m"\n',
    # YAML, TOML, env sample
    "fly.toml": "[http_service]\n  min_machines_running = 1\n[http_service.concurrency]\n  hard_limit = 25\n"
                "[[vm]]\n  memory = '512mb'\n  cpus = 2\n",
    ".env.sample": "WEB_CONCURRENCY=2\n# DB_POOL=5\nRATE_LIMIT_PER_MINUTE=600\nSECRET_KEY=\n",
    # Dockerfile, Compose
    "Dockerfile": 'CMD ["gunicorn", "--workers", "4", "--timeout", "30", "app:app"]\n',
    "docker-compose.yml": "services:\n  web:\n    mem_limit: 512m\n    cpus: \"0.5\"\n  db:\n"
                          "    command: postgres -c max_connections=50\n",
    # systemd
    "deploy/web.service": "[Service]\nMemoryMax=1G\nCPUQuota=200%\nLimitNOFILE=65536\nTimeoutStopSec=30\n",
    # Terraform
    "infra/main.tf": 'resource "aws_lambda_function" "f" {\n  memory_size = 256\n  timeout = 10\n'
                     "  reserved_concurrent_executions = var.reserved\n}\n"
                     'resource "aws_db_instance" "db" {\n  allocated_storage = 100\n  iops = 3000\n'
                     '  instance_class = "db.t4g.micro"\n}\n'
                     'resource "aws_dynamodb_table" "t" {\n  read_capacity = 5\n  write_capacity = 25\n}\n',
    # Helm values, nginx
    "chart/values.yaml": "replicaCount: 2\nautoscaling:\n  minReplicas: 1\n  maxReplicas: 10\nresources:\n"
                         "  limits:\n    cpu: 500m\n    memory: 512Mi\n",
    "nginx.conf": "worker_connections 1024;\nclient_max_body_size 10m;\nlimit_req zone=api burst=20;\n",
}
WANT = {
    ("app/db.py", "pool_size", "10", "pool"), ("app/db.py", "max_overflow", "0", "pool"),
    ("app/db.py", "timeout", "5", "timeout"),
    ("gunicorn.conf.py", "workers", "4", "workers"), ("gunicorn.conf.py", "threads", "2", "workers"),
    ("gunicorn.conf.py", "backlog", "2048", "queue"),
    ("celeryconfig.py", "worker_concurrency", 'int(os.environ.get("CELERY_CONCURRENCY", 8))', "concurrency"),
    ("celeryconfig.py", "CELERY_CONCURRENCY", "8", "concurrency"),
    ("config/puma.rb", "workers", 'ENV.fetch("WEB_CONCURRENCY") { 2 }', "workers"),
    ("config/puma.rb", "worker_timeout", "60", "timeout"),
    ("config/database.yml", "pool", '<%= ENV.fetch("DB_POOL") { 5 } %>', "pool"),
    ("config/sidekiq.yml", "concurrency", "10", "concurrency"),
    ("src/db.js", "connectionLimit", "10", "pool"), ("src/db.js", "process.env.UV_THREADPOOL_SIZE", "16", "workers"),
    ("functions/index.js", "maxInstances", "10", "instances"), ("functions/index.js", "concurrency", "80", "concurrency"),
    ("functions/index.js", "timeoutSeconds", "60", "timeout"),
    ("ecosystem.config.js", "instances", "4", "instances"), ("ecosystem.config.js", "max_memory_restart", "300M", "memory"),
    ("internal/db.go", "db.SetMaxOpenConns", "25", "pool"), ("internal/db.go", "db.SetMaxIdleConns", "5", "pool"),
    ("internal/db.go", "ReadTimeout", "10", "timeout"),
    ("src/main/resources/application.properties", "spring.datasource.hikari.maximum-pool-size", "20", "pool"),
    ("src/main/resources/application.properties", "server.tomcat.threads.max", "200", "workers"),
    ("src/main/java/Db.java", "config.setMaximumPoolSize", "15", "pool"),
    ("src/main/java/Db.java", "executor.setQueueCapacity", "500", "queue"),
    ("Dockerfile.jvm", "Xmx", "512m", "memory"), ("Dockerfile.jvm", "Xms", "256m", "memory"),
    ("fly.toml", "min_machines_running", "1", "instances"), ("fly.toml", "hard_limit", "25", "concurrency"),
    ("fly.toml", "memory", "512mb", "memory"), ("fly.toml", "cpus", "2", "cpu"),
    (".env.sample", "WEB_CONCURRENCY", "2", "workers"), (".env.sample", "DB_POOL", "5", "pool"),
    (".env.sample", "RATE_LIMIT_PER_MINUTE", "600", "rate_limit"),
    ("Dockerfile", "workers", "4", "workers"), ("Dockerfile", "timeout", "30", "timeout"),
    ("docker-compose.yml", "mem_limit", "512m", "memory"), ("docker-compose.yml", "cpus", "0.5", "cpu"),
    ("docker-compose.yml", "max_connections", "50", "pool"),
    ("deploy/web.service", "MemoryMax", "1G", "memory"), ("deploy/web.service", "CPUQuota", "200%", "cpu"),
    ("deploy/web.service", "LimitNOFILE", "65536", "queue"), ("deploy/web.service", "TimeoutStopSec", "30", "timeout"),
    ("infra/main.tf", "memory_size", "256", "memory"), ("infra/main.tf", "timeout", "10", "timeout"),
    ("infra/main.tf", "reserved_concurrent_executions", "var.reserved", "concurrency"),
    ("infra/main.tf", "allocated_storage", "100", "storage"), ("infra/main.tf", "iops", "3000", "storage"),
    ("infra/main.tf", "instance_class", "db.t4g.micro", "instance_size"),
    ("infra/main.tf", "read_capacity", "5", "rate_limit"), ("infra/main.tf", "write_capacity", "25", "rate_limit"),
    ("chart/values.yaml", "replicaCount", "2", "instances"), ("chart/values.yaml", "minReplicas", "1", "instances"),
    ("chart/values.yaml", "maxReplicas", "10", "instances"), ("chart/values.yaml", "cpu", "500m", "cpu"),
    ("chart/values.yaml", "memory", "512Mi", "memory"),
    ("nginx.conf", "worker_connections", "1024", "workers"), ("nginx.conf", "client_max_body_size", "10m", "storage"),
    ("nginx.conf", "burst", "20", "rate_limit"),
}


def make_repo(case, files):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    repo = Path(tmp.name).resolve()
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    return repo


def rows(result):
    return {(c["path"], c["setting"], c["value"], c["kind"]) for c in result["candidates"]}


class IdiomTests(unittest.TestCase):
    def test_settings_are_found_across_languages_and_config_formats(self):
        found = rows(scan_repo.scan(make_repo(self, FILES)))
        self.assertEqual(sorted(WANT - found), [])
        self.assertEqual(sorted(found - WANT), [])  # nothing else: no comment, no name without a value

    def test_every_kind_is_covered(self):
        result = scan_repo.scan(make_repo(self, FILES))
        self.assertEqual(set(result["counts"]), set(scan_repo.KIND_NAMES))
        self.assertEqual(sum(result["counts"].values()), len(result["candidates"]))

    def test_candidate_quotes_the_line_as_written(self):
        for name in support.NAMES:
            repo = support.FIXTURES / name / "repo"
            result = scan_repo.scan(repo)
            self.assertTrue(result["candidates"], name)
            for c in result["candidates"]:
                with self.subTest(fixture=name, path=c["path"], line=c["line"]):
                    self.assertEqual(set(c), {"path", "line", "quote", "setting", "value", "kind"})
                    line = (repo / c["path"]).read_text().splitlines()[c["line"] - 1]
                    self.assertEqual(c["quote"], line.strip())
                    self.assertIn(c["setting"], line)
                    self.assertIn(c["value"], line)
                    # A quote is usable as evidence as it stands.
                    self.assertIsNone(check_artifacts.evidence_error(
                        repo, {"cite": f"{c['path']}:{c['line']}", "quote": c["quote"]}))

    def test_fixture_limits_the_models_cite_are_all_proposed(self):
        want = {"docker_postgres": {("app/db.py", 6, "pool_size", "10"), ("Dockerfile", 6, "workers", "4"),
                                    ("docker-compose.yml", 12, "max_connections", "50")},
                "firebase_functions": {("functions/index.js", 10, "maxInstances", "10"),
                                       ("functions/index.js", 10, "concurrency", "80")},
                "terraform_lambda": {("infra/main.tf", 25, "write_capacity", "25")},
                "rails_sidekiq": {("config/sidekiq.yml", 1, "concurrency", "10")}}
        for name, expected in want.items():
            with self.subTest(fixture=name):
                found = {(c["path"], c["line"], c["setting"], c["value"])
                         for c in scan_repo.scan(support.FIXTURES / name / "repo")["candidates"]}
                self.assertEqual(expected - found, set())


class ExclusionTests(unittest.TestCase):
    """The walk is check_artifacts.walk_repo, so what the checker never reads is never scanned."""
    LINE = "pool_size = 5\n"

    def test_same_exclusions_as_the_checker(self):
        skipped = ["node_modules/pg/index.js", ".venv/lib/db.py", "vendor/gem/pool.rb", ".git/config.py",
                   ".env", ".env.production", "terraform.tfstate.json.tfstate", ".scale-plan/20261115T074400Z/x.py",
                   "dist/bundle.js", "build/app.py"]
        kept = ["src/db.py", ".env.example", "dist/nginx.conf", "config/settings.yml"]
        repo = make_repo(self, dict.fromkeys(skipped + kept, self.LINE))
        self.assertEqual(sorted({c["path"] for c in scan_repo.scan(repo)["candidates"]}), sorted(kept))
        walked = {rel.as_posix() for _, rel in check_artifacts.walk_repo(repo, repo / ".scale-plan")}
        self.assertEqual(walked, set(kept))

    def test_output_directory_is_left_out(self):
        repo = make_repo(self, {"src/db.py": self.LINE, "results/model.py": self.LINE})
        self.assertEqual(len(scan_repo.scan(repo)["candidates"]), 2)
        self.assertEqual([c["path"] for c in scan_repo.scan(repo, repo / "results")["candidates"]], ["src/db.py"])

    def test_documents_lockfiles_binaries_and_minified_lines_are_not_scanned(self):
        repo = make_repo(self, {"README.md": self.LINE, "notes.txt": self.LINE, "package-lock.json": '"timeout": 5\n',
                                "yarn.lock": self.LINE, "app.min.js": "var timeout=5;\n",
                                "src/big.js": "var timeout=5;" + "x" * 400 + "\n", "src/ok.js": "var timeout = 5;\n"})
        (repo / "src" / "blob.py").write_bytes(b"pool_size = 5\n\0\0")
        result = scan_repo.scan(repo)
        self.assertEqual([c["path"] for c in result["candidates"]], ["src/ok.js"])
        self.assertEqual(result["files_scanned"], 2)  # big.js is read, its long line is skipped

    def test_comments_and_names_without_a_value_are_not_candidates(self):
        repo = make_repo(self, {"a.py": "# pool_size = 5\nself.timeout = timeout\ndef workers(self):\n"
                                        "    return self.pool\nimport concurrency\n",
                                "b.js": "// timeout: 30\n/* maxInstances: 3 */\nconst { timeout } = options;\n",
                                "c.conf": "; workers = 3\n"})
        self.assertEqual(scan_repo.scan(repo)["candidates"], [])


class MainTests(unittest.TestCase):
    def test_prints_json_and_says_candidates_only(self):
        repo = support.FIXTURES / "docker_postgres" / "repo"
        code, out, _ = support.run_main(scan_repo.main, [str(repo)])
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(result["counts"], {"workers": 1, "pool": 3})
        self.assertIn("Candidates only", result["note"])
        self.assertEqual(result["candidates"][0], {
            "path": "Dockerfile", "line": 6, "setting": "workers", "value": "4", "kind": "workers",
            "quote": 'CMD ["gunicorn", "--workers", "4", "--bind", "0.0.0.0:8000", "app.main:app"]'})

    def test_kind_filter(self):
        repo = support.FIXTURES / "docker_postgres" / "repo"
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--kind", "workers"])
        self.assertEqual([c["kind"] for c in json.loads(out)["candidates"]], ["workers"])

    def test_brief_prints_one_line_per_candidate_line(self):
        repo = make_repo(self, {"src/db.py": "engine = make(pool_size=10, max_overflow=0)\n",
                                "src/http.py": "client = Client(timeout=30)\n"})
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--brief"])
        self.assertEqual(code, 0)
        lines = out.strip().split("\n")
        self.assertEqual(lines[0], "src/db.py:1 pool_size=10, max_overflow=0 | engine = make(pool_size=10, max_overflow=0)")
        self.assertEqual(len(lines), 2)  # the timeout is no component of a card's model
        self.assertIn("1 timeout lines left out (--kind timeout lists them)", lines[1])
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--brief", "--kind", "timeout"])
        self.assertTrue(out.startswith("src/http.py:1 timeout=30 | client = Client(timeout=30)\n"), out)

    def test_brief_ranks_the_request_path_first(self):
        repo = make_repo(self, {"infra/main.tf": 'max_instances = 4\nallocated_storage = 20\n',
                                "app/db.py": "engine = make(pool_size=10)\n",
                                "Procfile": "web: gunicorn --workers 3 app:app\n"})
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--brief"])
        self.assertEqual([line.split(" ")[0] for line in out.strip().split("\n")[:-1]],
                         ["Procfile:1", "app/db.py:1", "infra/main.tf:1", "infra/main.tf:2"])

    def test_brief_is_capped_and_says_how_many_lines_it_left_out(self):
        settings = "".join(f"max_instances = {n}\n" for n in range(scan_repo.BRIEF_LINES + 5))
        repo = make_repo(self, {"infra/main.tf": settings, "app/db.py": "engine = make(pool_size=10)\n"})
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--brief"])
        lines = out.strip().split("\n")
        self.assertEqual(len(lines), scan_repo.BRIEF_LINES + 1)
        self.assertTrue(lines[0].startswith("app/db.py:1 "), lines[0])
        self.assertIn("; 6 lower-ranked lines left out", lines[-1])
        code, out, _ = support.run_main(scan_repo.main, [str(repo)])
        self.assertEqual(len(json.loads(out)["candidates"]), scan_repo.BRIEF_LINES + 6)  # the JSON keeps them all

    def test_instance_and_node_sizes_are_an_instance_size_kind(self):
        repo = make_repo(self, {"infra/db.tf": 'resource "aws_db_instance" "db" {\n  instance_class = "db.t4g.micro"\n}\n',
                                "infra/cache.tf": 'node_type = "cache.t3.micro"\n',
                                "infra/gke.tf": 'machine_type = "n2-standard-4"\ninstance_type = var.instance_type\n',
                                "infra/sql.tf": 'settings {\n  tier = "db-custom-2-7680"\n}\nprice_tier = 3\n',
                                "infra/azure.json": '{"vm_size": "Standard_D2s_v3", "sku_name": "B_Gen5_1"}\n'})
        found = sorted((c["setting"], c["value"]) for c in scan_repo.scan(repo)["candidates"]
                       if c["kind"] == "instance_size")
        self.assertEqual(found, [("instance_class", "db.t4g.micro"), ("instance_type", "var.instance_type"),
                                 ("machine_type", "n2-standard-4"), ("node_type", "cache.t3.micro"),
                                 ("sku_name", "B_Gen5_1"), ("tier", "db-custom-2-7680"),
                                 ("vm_size", "Standard_D2s_v3")])

    def candidates(self, path, text):
        return [(c["setting"], c["value"], c["kind"]) for c in scan_repo.scan(make_repo(self, {path: text}))["candidates"]]

    def test_node_postgres_pool_max_is_a_pool(self):  # Next.js: pg sizes its pool with a bare `max`
        self.assertEqual(self.candidates("lib/db.ts", "export const pool = new Pool({ connectionString: "
                                         "process.env.DATABASE_URL, max: 10 });\n"), [("max", "10", "pool")])

    def test_vercel_max_duration_is_a_timeout(self):
        self.assertEqual(self.candidates("vercel.json", '{"functions": {"api/*.ts": {"maxDuration": 10}}}\n'),
                         [("maxDuration", "10", "timeout")])

    def test_redis_maxclients_is_a_pool(self):  # Django with Celery: the Redis broker's client limit
        self.assertEqual(self.candidates("docker-compose.yml", "    command: redis-server --maxclients 200\n"),
                         [("maxclients", "200", "pool")])

    def test_php_fpm_max_children_and_supervisor_numprocs_are_workers(self):  # Laravel
        self.assertEqual(self.candidates("docker/www.conf", "pm.max_children = 10\n"),
                         [("pm.max_children", "10", "workers")])
        self.assertEqual(self.candidates("docker/supervisord.conf", "numprocs=4\n"), [("numprocs", "4", "workers")])

    def test_a_constructed_object_is_not_a_setting_value(self):
        self.assertEqual(self.candidates("db.js", "const pool = new Pool({ connectionString: process.env.DB });\n"), [])
        self.assertEqual(self.candidates("db.rb", "pool = ENV['DB_POOL']\n"), [("pool", "ENV['DB_POOL']", "pool")])

    def test_missing_directory_exits_2(self):
        code, out, err = support.run_main(scan_repo.main, ["/nonexistent/repo"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("is not a directory", err)

    def test_scan_does_not_write_into_the_repo(self):
        repo = make_repo(self, {"src/db.py": "pool_size = 5\n"})
        scan_repo.scan(repo)
        self.assertEqual(sorted(p.name for p in repo.rglob("*")), ["db.py", "src"])


if __name__ == "__main__":
    unittest.main()


BOOT_FILES = {
    "Dockerfile": 'CMD ["gunicorn", "--workers", "4", "app:app"]\n',
    "infra/main.tf": 'module "net" {\n  source = "git::https://example.com/net.git?ref=v1"\n}\n',
    ".github/workflows/lint.yml": "on: push\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n"
                                  "      - run: ruff check .\n",
    ".github/workflows/deploy.yml": "on: push\njobs:\n  ship:\n    runs-on: ubuntu-latest\n    steps:\n"
                                    "      - run: docker build -t app . && docker push app\n",
}


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        for rel, text in BOOT_FILES.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        self.out = self.repo / ".scale-plan" / "20261117T090000Z"

    def boot(self):
        code, stdout, err = support.run_main(scan_repo.main, [str(self.repo), "--out", str(self.out), "--bootstrap"])
        self.assertEqual(code, 0, err)
        return json.loads(stdout)

    def read(self, name):
        return json.loads((self.out / name).read_text())

    def test_writes_the_three_starters(self):
        result = self.boot()
        self.assertEqual(result["bootstrap"], {"written": ["run.json", "deployment.json", "infra-coverage.json"],
                                               "kept": []})
        self.assertTrue(result["candidates"])  # the scan itself still runs
        self.assertEqual(self.read("run.json"), {"stages": []})
        deployment = self.read("deployment.json")
        self.assertEqual(deployment["verified"]["status"], "unverified")
        self.assertIsNone(deployment["current_monthly_spend_usd"])
        self.assertEqual(deployment["spend_status"], "unknown")

    def test_coverage_lists_every_discovered_file_unread(self):
        self.boot()
        coverage = self.read("infra-coverage.json")
        discovered, refs = check_artifacts.discover_infra(self.repo.resolve(), self.out.resolve())
        files = {f["path"]: f for f in coverage["files"]}
        self.assertEqual(sorted(files), sorted(discovered))
        self.assertTrue(all(f["read_status"] == "unread" for f in files.values()))
        self.assertEqual(files[".github/workflows/lint.yml"]["classification"], "ci-non-deploy")
        self.assertEqual(files[".github/workflows/deploy.yml"]["classification"], "unresolved")
        self.assertEqual([u["reference"] for u in coverage["unresolved"]], refs)
        self.assertTrue(refs)  # the remote Terraform module
        self.assertEqual(coverage["status"], "partial")

    def test_checker_reads_the_starter_as_partial_with_nothing_missing(self):
        self.boot()
        failures, computed = check_artifacts.check_coverage(self.repo.resolve(), self.out.resolve(),
                                                           self.read("infra-coverage.json"), "")
        self.assertEqual(failures, [])
        self.assertEqual((computed["status"], computed["missing_files"]), ("partial", []))
        self.assertIn("Dockerfile", computed["unread_files"])
        self.assertNotIn(".github/workflows/lint.yml", computed["unread_files"])

    def test_existing_files_are_kept(self):
        self.out.mkdir(parents=True)
        (self.out / "run.json").write_text('{"stages": [{"stage": "1 read", "start": "2026-11-17T09:00:00Z"}]}')
        result = self.boot()
        self.assertEqual(result["bootstrap"]["kept"], ["run.json"])
        self.assertEqual(len(self.read("run.json")["stages"]), 1)

    def test_bootstrap_needs_out(self):
        code, _, err = support.run_main(scan_repo.main, [str(self.repo), "--bootstrap"])
        self.assertEqual(code, 2)
        self.assertIn("--bootstrap needs --out", err)


OUTBOUND_FILES = {
    "web/sms.js": "async function send(to) {\n"
                  "  await fetch(url, { method: 'POST', signal: AbortSignal.timeout(5000) });\n"
                  "  fetch(audit);\n"  # not awaited: the request does not wait for it
                  "}\n",
    "web/orders.ts": "export const charge = async (id) => {\n"
                     "  return axios.post(`/charge/${id}`, body, {\n"
                     "    timeout: 3000,\n"
                     "  });\n"
                     "};\n",
    "app/client.py": "import requests, httpx\n"
                     "def lookup(key):\n"
                     "    return requests.get(URL, params={'k': key}, timeout=(3, 10))\n"
                     "CLIENT = httpx.Client(timeout=7)\n",
    "app/report.py": "REQUEST_TIMEOUT = 30\n"
                     "def fetch_report():\n"
                     "    return requests.post(URL)\n",
    "lib/rates.rb": "def rates\n"
                    "  Net::HTTP.start(host, 443, use_ssl: true, read_timeout: 15) { |http| http.get(path) }\n"
                    "  ENV.fetch('RATE_URL')\n"
                    "end\n",
    "svc/main.go": "func newClient() *http.Client {\n"
                   "\treturn &http.Client{Timeout: 2 * time.Second}\n"
                   "}\n",
}


class OutboundTests(unittest.TestCase):
    def calls(self, repo):
        return {(c["path"], c["line"]): c for c in scan_repo.outbound_calls(repo)}

    def test_awaited_calls_are_found_with_their_own_timeout(self):
        calls = self.calls(make_repo(self, OUTBOUND_FILES))
        want = {("web/sms.js", 2): ("fetch", "send", 5000), ("web/orders.ts", 2): ("axios", "charge", 3000),
                ("app/client.py", 3): ("requests", "lookup", 10_000), ("app/client.py", 4): ("httpx", None, 7000),
                ("lib/rates.rb", 2): ("Net::HTTP", "rates", 15_000),
                ("svc/main.go", 2): ("http.Client", "newClient", 2000)}
        for place, (client, function, ms) in want.items():
            with self.subTest(place=place):
                call = calls[place]
                self.assertEqual((call["client"], call["function"], call["timeout"]["ms"], call["timeout"]["source"]),
                                 (client, function, ms, "own"))
        self.assertNotIn(("web/sms.js", 3), calls)  # fire-and-forget fetch
        self.assertNotIn(("lib/rates.rb", 3), calls)  # ENV.fetch reads a variable
        self.assertEqual(calls[("web/orders.ts", 2)]["timeout"]["cite"], "web/orders.ts:2-4")

    def test_a_call_without_a_timeout_takes_the_request_timeout_around_it(self):
        call = self.calls(make_repo(self, OUTBOUND_FILES))[("app/report.py", 3)]
        self.assertEqual(call["timeout"], {"ms": 30_000, "source": "enclosing", "cite": "app/report.py:1",
                                           "quote": "REQUEST_TIMEOUT = 30"})

    def test_the_firebase_sms_call_is_bounded_by_the_function_timeout(self):
        calls = scan_repo.outbound_calls(support.FIXTURES / "firebase_functions" / "repo")
        self.assertEqual(len(calls), 1)
        self.assertEqual({k: calls[0][k] for k in ("path", "line", "client", "function")},
                         {"path": "functions/index.js", "line": 21, "client": "fetch", "function": "sendSms"})
        self.assertEqual(calls[0]["timeout"], {
            "ms": 60_000, "source": "enclosing", "cite": "functions/index.js:10",
            "quote": "{ maxInstances: 10, concurrency: 80, timeoutSeconds: 60 },"})

    def test_kind_outbound_lists_only_the_calls_and_brief_prints_them(self):
        repo = support.FIXTURES / "firebase_functions" / "repo"
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--kind", "outbound"])
        result = json.loads(out)
        self.assertEqual((code, result["candidates"], len(result["outbound_calls"])), (0, [], 1))
        code, out, _ = support.run_main(scan_repo.main, [str(repo), "--brief"])
        self.assertIn("functions/index.js:21 outbound fetch in sendSms, timeout 60000 ms (enclosing, "
                      "functions/index.js:10) | await fetch(", out)
