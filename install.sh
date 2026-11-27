#!/bin/sh
# Install the system-design-from-code skill for one agent.
#
#   ./install.sh --claude              ~/.claude/skills/system-design-from-code
#   ./install.sh --codex               ~/.codex/skills/system-design-from-code
#   ./install.sh --opencode <project>  <project>/.opencode/skills/system-design-from-code
#
# A copy this script installed is replaced only while it is unchanged: every install records its files' SHA-256
# in .install-manifest. A copy with a changed, added or removed file, or one it did not install that differs from
# this checkout, is left alone and the script exits 1. Needs python3, which the skill needs anyway.
set -eu

usage() {
  echo "usage: $0 --claude | --codex | --opencode <project>" >&2
  exit 2
}

case "${1:-}" in
  --claude) [ $# -eq 1 ] || usage; skills="$HOME/.claude/skills" ;;
  --codex) [ $# -eq 1 ] || usage; skills="$HOME/.codex/skills" ;;
  --opencode) [ $# -eq 2 ] && [ -d "$2" ] || usage; skills="$2/.opencode/skills" ;;
  *) usage ;;
esac

source_dir="$(cd "$(dirname "$0")" && pwd)/system-design-from-code"
[ -f "$source_dir/SKILL.md" ] || { echo "error: $source_dir/SKILL.md not found" >&2; exit 2; }

exec python3 - "$source_dir" "$skills/system-design-from-code" <<'EOF'
import hashlib, json, shutil, sys, tempfile
from pathlib import Path

source, dest = Path(sys.argv[1]), Path(sys.argv[2])
MANIFEST = ".install-manifest"


def files(root):
    """{relative path: sha256} of the skill's files, without caches and Finder metadata."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts
            and p.name not in (".DS_Store", MANIFEST)}


new = files(source)
if dest.exists():
    have = files(dest)
    manifest = dest / MANIFEST
    if manifest.is_file():
        installed = json.loads(manifest.read_text())
        changed = sorted(set(have) ^ set(installed) | {p for p in have if have[p] != installed.get(p)})
        why = "changed since it was installed"
    else:
        changed = sorted(set(have) ^ set(new) | {p for p in have if have[p] != new.get(p)})
        why = "was not installed by install.sh and differs from this checkout"
    if changed:
        sys.exit(f"refusing to overwrite {dest}: it {why} ({', '.join(changed[:5])}"
                 f"{', ...' if len(changed) > 5 else ''}). Move it aside, then run install.sh again.")
dest.parent.mkdir(parents=True, exist_ok=True)
staged = Path(tempfile.mkdtemp(prefix=".sdfc-install-", dir=dest.parent)) / dest.name
shutil.copytree(source, staged, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", MANIFEST))
(staged / MANIFEST).write_text(json.dumps(new, indent=1) + "\n")
if dest.exists():
    shutil.rmtree(dest)
staged.rename(dest)
staged.parent.rmdir()
print(f"installed {dest}")
EOF
