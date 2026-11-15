"""Shared paths and helpers for the script tests.

Run from the repository root:
  python3 -B -m unittest discover -s tests

Each fixture under fixtures/<name>/ has a small source tree (repo/) and the
files an analysis of it should produce (artifacts/). The price pages are
invented test pages on example.com, not real vendor prices; rails_sidekiq
quotes its price from a saved JSON feed.
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "system-design-from-code" / "scripts"
FIXTURES = TESTS / "fixtures"
NAMES = ("firebase_functions", "docker_postgres", "terraform_lambda", "rails_sidekiq")
# Every fixture price has fetched_at 2026-11-01T12:00:00Z, which is after this start time.
SINCE = "2026-01-01T00:00:00Z"

sys.dont_write_bytecode = True  # keep __pycache__ out of the installable skill folder
sys.path.insert(0, str(SCRIPTS))


def artifact(name, artifact_name):
    """Parsed artifacts/<artifact_name> JSON for one fixture (a fresh copy per call)."""
    return json.loads((FIXTURES / name / "artifacts" / artifact_name).read_text())


def pages(name):
    return FIXTURES / name / "artifacts" / "pages"


def workspace(case, name):
    """Copy a fixture to a temp directory; return (repo, out). Removed when the test ends."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    base = Path(tmp.name).resolve()
    shutil.copytree(FIXTURES / name / "repo", base / "repo")
    shutil.copytree(FIXTURES / name / "artifacts", base / "out")
    return base / "repo", base / "out"


def refresh_capacity(out):
    """Rewrite out/capacity.json from out/model.json, as rerunning capacity_calc.py would."""
    import capacity_calc
    model = json.loads((out / "model.json").read_text())
    (out / "capacity.json").write_text(json.dumps(capacity_calc.analyze(model), indent=2) + "\n")


def edit_json(path, change):
    """Load a JSON file, pass it to change(data), and write it back."""
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def run_main(main, argv):
    """Call a script's main(argv); return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()
