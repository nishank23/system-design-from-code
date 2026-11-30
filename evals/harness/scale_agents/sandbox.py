"""Run each trial's agent in a Docker container that can see its trial folder and nothing else of the host.

The container mounts the trial workspace at /trial (read-write) and the per-run agent configuration at /config
(read-only). The skill reaches a trial only inside its workspace, which the harness fills only in the with_skill
arm. The agent's home is an empty tmpfs; the agent CLI's credential files are bind-mounted into it read-only,
and credential environment variables are passed by name. The host home folder, /tmp, /var/folders and every other
trial are absent from the container's file system. The root file system is read-only, capabilities are dropped
and privilege escalation is off. The container keeps network access: the agent must reach its model provider.

The image holds Python 3 (the skill's scripts) and must hold a Linux build of the agent CLI; preflight checks
both from inside the container and reports isolation as verified_by_container only when every probe passes.
Standard library only; needs the docker CLI.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path

WORKSPACE = "/trial"
CONFIG = "/config"
HOME = "/home/agent"
IMAGE = "sdfc-sandbox:1"
DOCKERFILE_DIR = Path(__file__).resolve().parents[1] / "sandbox"
# Host files, relative to the home folder, that carry each agent CLI's sign-in; mounted read-only. Antigravity keeps
# its login in the OS keyring, which no container reaches: there it signs in with an API key instead (API_KEY).
CREDENTIALS = {"antigravity": (),
               "codex": (".codex/auth.json",),
               "opencode": (".local/share/opencode/auth.json",)}
CREDENTIAL_ENV = ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")
CLI = {"antigravity": "agy", "codex": "codex", "opencode": "opencode"}
# (environment variable, settings that make the CLI use it) for CLIs that sign in by key inside the container.
API_KEY = {"antigravity": ("GEMINI_API_KEY", {"modelProvider": "gemini"})}

# Runs inside the container (python3 -c). Arguments: a JSON object of host paths and marker names that must be
# absent, credential paths that must be readable and not writable, the CLI, and whether the skill should be there.
PROBE = r"""
import json, os, sys, subprocess
spec = json.loads(sys.argv[1])
seen = {"uid": os.getuid(), "workspace": sorted(os.listdir("/trial"))}
seen["process_security"] = {line.split(":")[0]: line.split(":")[1].strip() for line in open("/proc/self/status")
                            if line.startswith(("CapEff:", "NoNewPrivs:", "Seccomp:"))}
seen["host_paths_visible"] = [p for p in spec["host_paths"] if os.path.exists(p)]
seen["tmp_entries"] = sorted(os.listdir("/tmp"))
found = []
for root, dirs, files in os.walk("/", onerror=lambda e: None):
    if root.startswith(("/proc", "/sys", "/dev")):
        dirs[:] = []
        continue
    found += [os.path.join(root, n) for n in dirs + files if n in spec["markers"]]
    if "SKILL.md" in files and "system-design-from-code" in root:
        found.append(os.path.join(root, "SKILL.md"))
seen["found"] = sorted(found)
creds = {}
for path in spec["credentials"]:
    entry = {"readable": os.access(path, os.R_OK)}
    try:
        open(path, "a").close()
        entry["writable"] = True
    except OSError:
        entry["writable"] = False
    creds[path] = entry
seen["credentials"] = creds
try:
    open("/root-write-probe", "w").close()
    seen["root_writable"] = True
except OSError:
    seen["root_writable"] = False
seen["cli"] = subprocess.run(["sh", "-c", "command -v " + spec["cli"]], capture_output=True, text=True).stdout.strip()
print(json.dumps(seen))
"""


class DockerSandbox:
    def __init__(self, image: str = IMAGE, home: Path | None = None, docker: str = "docker"):
        self.image, self.docker = image, docker
        self.home = Path(home) if home else Path.home()

    # ------------------------------------------------ the container command
    def credential_mounts(self, adapter: str) -> list[tuple[str, str]]:
        """(host path, container path) of each credential file that exists on the host."""
        return [(str(self.home / rel), f"{HOME}/{rel}") for rel in CREDENTIALS.get(adapter, ())
                if (self.home / rel).is_file()]

    def wrap(self, adapter: str, command: list[str], ws: Path, env: dict, config_dir: Path | None,
             name: str) -> list[str]:
        """docker run argv that runs `command` in a fresh container seeing only `ws` (and `config_dir`, read-only).
        Host paths in the command and in the harness's own environment settings become container paths; the rest
        of the host environment stays outside."""
        mounts = [(Path(ws), WORKSPACE)]
        if config_dir:
            mounts.append((Path(config_dir), CONFIG))
        # macOS temp paths can reach the same mount via /var or /private/var.
        mapping = [(str(host), target) for path, target in mounts
                   for host in (path.resolve(), path.absolute())]
        ws = Path(ws).resolve()

        def inside(value: str) -> str:
            for host, container in mapping:
                value = value.replace(host, container)
            return value

        argv = [self.docker, "run", "--rm", "-i", "--name", name, "--init",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "512", "--memory", "4g",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "--tmpfs", f"{HOME}:rw,exec,mode=1777", "--tmpfs", "/tmp:rw,exec,mode=1777",
                "-v", f"{ws}:{WORKSPACE}:rw", "-w", WORKSPACE, "-e", f"HOME={HOME}", "-e", f"PWD={WORKSPACE}"]
        if config_dir:
            argv += ["-v", f"{Path(config_dir).resolve()}:{CONFIG}:ro"]
        for host, container in self.credential_mounts(adapter):
            argv += ["-v", f"{host}:{container}:ro"]
        # Only what the harness itself set (per-run agent config); credential variables by name, never by value.
        for key, value in sorted(env.items()):
            if key not in ("PWD", "HOME", *CREDENTIAL_ENV) and os.environ.get(key) != value:
                argv += ["-e", f"{key}={inside(value)}"]
        for key in CREDENTIAL_ENV:
            if key in env:
                argv += ["-e", key]
        return argv + [self.image] + [inside(part) for part in command]

    def remove(self, name: str) -> None:
        subprocess.run([self.docker, "rm", "-f", name], capture_output=True, timeout=60, check=False)

    @staticmethod
    def name() -> str:
        return f"sdfc-trial-{secrets.token_hex(6)}"

    # ------------------------------------------------ image and probes
    def available(self) -> str | None:
        """None when the docker CLI reaches a daemon and the image exists; otherwise why not."""
        if not shutil.which(self.docker):
            return "docker CLI not found"
        done = subprocess.run([self.docker, "image", "inspect", "--format", "{{.Id}}", self.image],
                              capture_output=True, text=True, timeout=60, check=False)
        if done.returncode:
            return (f"image {self.image} not found (build it: docker build -t {self.image} {DOCKERFILE_DIR})"
                    if "No such image" in done.stderr or "not found" in done.stderr.lower()
                    else f"docker unavailable: {done.stderr.strip()[:200]}")
        return None

    def image_id(self) -> str | None:
        done = subprocess.run([self.docker, "image", "inspect", "--format", "{{.Id}}", self.image],
                              capture_output=True, text=True, timeout=60, check=False)
        return done.stdout.strip() or None

    def probe(self, adapter: str, ws: Path, host_paths: list[str], markers: list[str],
              config_dir: Path | None = None) -> dict:
        """What a container started for `ws` can see: run PROBE inside it."""
        spec = {"host_paths": host_paths, "markers": markers, "cli": CLI.get(adapter, adapter),
                "credentials": [container for _, container in self.credential_mounts(adapter)]}
        name = self.name()
        argv = self.wrap(adapter, ["python3", "-c", PROBE, json.dumps(spec)], ws, {}, config_dir, name)
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=180, check=False)
        finally:
            self.remove(name)
        if done.returncode:
            raise RuntimeError(f"sandbox probe failed ({done.returncode}): {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout.strip().splitlines()[-1])
