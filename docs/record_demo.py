#!/usr/bin/env python3
"""Record `card_run.py --demo` as docs/demo.gif: run the demo, then draw its real output line by line with ffmpeg.

Usage: python3 docs/record_demo.py [--font PATH]

Needs ffmpeg with drawtext (libfreetype). The default font is Menlo on macOS, DejaVu Sans Mono on Linux.
"""
import argparse
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMAND = "python3 system-design-from-code/scripts/card_run.py --demo"
FONTS = ("/System/Library/Fonts/Menlo.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
COLUMNS, WIDTH, HEIGHT, SIZE = 96, 1180, 560, 17


def screens(output):
    """The lines on screen after each step: the command typed, then one more output line at a time."""
    lines = [f"$ {COMMAND}"]
    steps = [lines.copy()]
    for line in output.splitlines():
        if line.startswith("## ") and not line.startswith("## Decision:"):
            lines = []
        lines.extend(textwrap.wrap(line, COLUMNS, subsequent_indent="  ") or [""])
        steps.append(lines.copy())
    return steps


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--font", default=next((f for f in FONTS if Path(f).is_file()), None))
    args = parser.parse_args(argv)
    if not args.font:
        sys.exit("error: no monospace font found; pass --font")
    demo = subprocess.run([sys.executable, "-B", *COMMAND.split()[1:]], cwd=ROOT, capture_output=True, text=True)
    if demo.returncode:
        sys.exit(f"error: the demo failed:\n{demo.stdout}{demo.stderr}")
    steps = screens(demo.stdout)
    height = max(HEIGHT, 48 + max(map(len, steps)) * (SIZE + 9))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        playlist = []
        for i, lines in enumerate(steps):
            draws = []  # one drawtext per line: drawtext shows a newline in a text file as a box
            for n, line in enumerate(lines):
                (tmp / f"{i}-{n}.txt").write_text(line)
                draws.append(f"drawtext=expansion=none:fontfile={args.font}:textfile={tmp / f'{i}-{n}.txt'}:fontcolor=0xe6e6e6:"
                             f"fontsize={SIZE}:x=24:y={24 + n * (SIZE + 9)}")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x1e1e1e:s={WIDTH}x{height}",
                            "-frames:v", "1", "-vf", ",".join(draws), str(tmp / f"{i}.png")], check=True)
            page_end = i == len(steps) - 1 or len(steps[i + 1]) < len(lines)
            hold = 1.5 if i == 0 else 5 if page_end else 0.3
            playlist += [f"file '{tmp / f'{i}.png'}'", f"duration {hold}"]
        playlist.append(f"file '{tmp / f'{len(steps) - 1}.png'}'")  # the concat demuxer drops the last duration
        (tmp / "frames.txt").write_text("\n".join(playlist) + "\n")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(tmp / "frames.txt"),
                        "-vf", "split[a][b];[a]palettegen=max_colors=16[p];[b][p]paletteuse", "-loop", "0",
                        str(ROOT / "docs" / "demo.gif")], check=True)
    print(f"wrote docs/demo.gif ({len(steps)} frames)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
