"""Build the participant files from the pinned local commit, excluding moderator and scoring material."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
REVISION = "8335f2ccb27493e8c55e31fe36659e8944ddcb36"
READER_FILES = [
    "LICENSE", "README.md", "install.sh", "system-design-from-code",
    "tests/fixtures/docker_postgres/card-model.json", "tests/fixtures/docker_postgres/repo",
    "tests/fixtures/threaded_postgres/card-model.json", "tests/fixtures/threaded_postgres/repo",
]


def archive(prefix, revision, *files):
    data = subprocess.check_output(["git", "archive", "--format=zip", f"--prefix={prefix}/",
                                    revision, "--", *files], cwd=ROOT)
    return ZipFile(BytesIO(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New ZIP file for an owner-approved study")
    args = parser.parse_args()
    with archive("reader", REVISION, *READER_FILES) as reader, \
            archive("ingest", REVISION, "tests/fixtures/terraform_lambda/repo") as service, \
            ZipFile(args.destination, "x") as out:
        out.comment = f"Candidate {REVISION}".encode()
        for source in (reader, service):
            for entry in source.infolist():
                if entry.is_dir():
                    continue
                data = source.read(entry)
                entry.filename = entry.filename.replace("ingest/tests/fixtures/terraform_lambda/repo/", "ingest/")
                out.writestr(entry, data)
    print(args.destination)


if __name__ == "__main__":
    main()
