"""Build a minimal reader checkout with a distinct service exercise and no moderator material."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
REVISION = "8b92b2e67204bd042569e076f3c5881dbdbede7c"
READER = ["LICENSE", "README.md", "install.sh", "system-design-from-code", "docs/demo.gif",
          "tests/fixtures/docker_postgres/card-model.json", "tests/fixtures/docker_postgres/repo",
          "tests/fixtures/threaded_postgres/card-model.json", "tests/fixtures/threaded_postgres/repo",
          "tests/fixtures/threaded_postgres/measure.py", "tests/fixtures/measured_routes/repo"]
SERVICE = "tests/fixtures/measured_routes/repo/"


def archive(*files):
    raw = subprocess.check_output(["git", "archive", "--format=zip", REVISION, "--", *files], cwd=ROOT)
    return ZipFile(BytesIO(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    with ZipFile(args.destination, "x") as out:
        out.comment = f"Decision study 2026-12-13, {REVISION}".encode()
        for prefix, files in [("reader/", READER), ("shop/", [SERVICE])]:
            with archive(*files) as src:
                for entry in src.infolist():
                    if entry.is_dir():
                        continue
                    data = src.read(entry)
                    if prefix == "shop/":
                        entry.filename = entry.filename.removeprefix(SERVICE)
                        if entry.filename == "app/db.py":
                            assert data.count(b"pool_size=20") == 1
                            data = data.replace(b"pool_size=20", b"pool_size=16")
                        if entry.filename == "metrics/route_peak.json":
                            assert data.count(b'": 120}') == 1
                            data = data.replace(b'": 120}', b'": 80}')
                    entry.filename = prefix + entry.filename
                    out.writestr(entry, data)
    print(args.destination)


if __name__ == "__main__":
    main()
