"""Build two muted 9:16 videos. See README.md for the local render environment."""
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
W, H, FPS = 1080, 1920, 30
INK, BLUE, PAPER, MINT = "#11264c", "#1538b9", "#f5f8ff", "#88f3d1"
COMMAND = "python3 -B system-design-from-code/scripts/card_run.py --demo"
HOOKS = {"a": "4 or 40?", "b": "Would you approve pool_size 10 → 25?"}
# Times are in half seconds. Encode the common tail once.
SCENES = [
    (4, "guess", "One replica. Four sync workers.\nOne checkout per request."),
    (6, "sync", "Four at once. Each worker serves\none request at a time."),
    (5, "larger", "25 slots each. Still four callers.\nSkip the pool increase."),
    (7, "threads", "50 threads per worker. One local\nsample had 10 busy and 40 waiting."),
    (9, "budget", "Assume 40 ms at 2,000 requests/s.\n80 needed. Try 100 within 240."),
    (9, "demo", "Run both cards from the checkout.\n" + COMMAND),
]


@lru_cache(None)
def font(size, role):
    if role == "mono":
        return ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", size)
    return ImageFont.truetype("/System/Library/Fonts/Avenir Next.ttc", size,
                              index={"title": 0, "heavy": 8, "label": 5}[role])


def frame(scene, elapsed, progress):
    dark = scene in ("sync", "larger", "budget")
    paper, ink, accent = (BLUE, PAPER, MINT) if dark else (PAPER, INK, BLUE)
    image = Image.new("RGB", (W, H), paper)
    draw = ImageDraw.Draw(image)

    def line(y, words, size=56, role="title", color=None, x=94):
        face = font(size, role)
        while draw.textlength(words, font=face) > 912 - x:
            size -= 1
            face = font(size, role)
        if size < 40:
            raise ValueError(f"Too small at phone width: {words}")
        draw.text((x, y), words, font=face, fill=color or ink, anchor="lm")

    def box(top, bottom, color):
        draw.rounded_rectangle((76, top, 932, bottom), 36, fill=color)

    # Progress is decorative. Keep the message inside a conservative mobile safe area.
    draw.line((94, 245, 910, 245), fill="#5975de" if dark else "#cedafa", width=9)
    draw.line((94, 245, 94 + round(816 * progress), 245), fill=accent, width=9)
    line(321, "System Design from Code", 45, "title", accent)
    if scene in ("a", "b", "guess"):
        if scene == "a":
            line(637, "4 or 40?", 226, "heavy", accent)
        elif scene == "b":
            line(548, "Would you approve", 88)
            line(708, "pool_size 10 → 25?", 82, "mono", accent)
        else:
            line(542, "One replica.", 112, "heavy", accent)
            line(688, "How many at once?", 86)
        box(856, 1185, BLUE)
        line(956, "gunicorn --workers 4", 61, "mono", PAPER, 128)
        line(1085, "pool_size=10", 69, "mono", MINT, 128)
        line(1306, "Sync workers, no overflow.", 57)
        line(1396, "One checkout per request.", 55, "label")
    elif scene in ("sync", "larger"):
        slots = 10 if scene == "sync" else 25
        line(555, "Four at once." if slots == 10 else "Still four.", 128, "heavy", accent)
        line(707, f"4 workers × {slots} slots = {4 * slots}", 65)
        for row in range(4):
            y = 875 + row * 98
            line(y, f"GET {row + 1}", 46, "mono")
            draw.line((265, y, 320, y), fill=MINT, width=5)
            for n in range(slots):
                x = 332 + n * (550 / (slots - 1))
                r = 21 if slots == 10 else 9
                on = n == 0 and (slots == 25 or elapsed >= .12 * row)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=MINT if on else None,
                             outline=MINT if on else "#bdceff", width=3)
        line(1340, "One request per worker." if slots == 10 else "Skip the pool increase.", 62)
        line(1420, "One connection each." if slots == 10 else "The caller count holds.", 54, "label")
    elif scene == "threads":
        line(535, "Now give each", 96, "heavy")
        line(656, "worker 50 threads.", 92, "heavy", accent)
        box(815, 1195, BLUE)
        line(925, "10 checked out", 90, "title", PAPER, 127)
        line(1070, "40 waiting", 108, "heavy", MINT, 127)
        line(1315, "One local QueuePool sample", 54)
        line(1404, "SQLite · one process", 50, "label")
    elif scene == "budget":
        line(515, "Try 25 each.", 126, "heavy", accent)
        line(690, "2,000 requests/s", 75)
        line(790, "× 40 ms assumed hold", 66, "label")
        line(923, "= 80 slots needed", 82, "title", accent)
        draw.line((94, 1050, 910, 1050), fill="#8aa3ff", width=3)
        line(1168, "4 pools × 25 = 100", 70)
        line(1310, "Postgres budget", 52, "label")
        line(1405, "250 − 10 reserved = 240", 60)
    else:
        line(535, "Try both cards.", 114, "heavy", accent)
        line(697, "Checkout root · Python 3.9+", 56)
        box(822, 1215, BLUE)
        for i, part in enumerate(("python3 -B \\", "system-design-from-code/\\", "scripts/card_run.py --demo")):
            line(915 + i * 100, part, 49, "mono", PAPER, 109)
        line(1345, "checks: pass (0 failures)", 49, "mono", accent)
        line(1434, "Look for it twice.", 52, "label")
    return image


def encode(path, scenes, start):
    args = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264",
            "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(path)]
    with subprocess.Popen(args, stdin=subprocess.PIPE) as process:
        count = start
        for duration, scene, _ in scenes:
            for k in range(duration * FPS // 2):
                image = frame(scene, k / FPS, count / (22 * FPS - 1))
                process.stdin.write(image.tobytes())
                count += 1
    if process.returncode:
        raise SystemExit("Encoding failed")


def stamp(ticks):
    return f"00:00:{ticks//2:02d},{500*(ticks%2):03d}"


def main():
    subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests",
                    "-p", "test_challenge.py"], cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        encode(folder / "tail.mp4", SCENES, 2 * FPS)
        for name, question in HOOKS.items():
            hook = [(4, name, question)]
            encode(folder / "hook.mp4", hook, 0)
            (folder / "parts.txt").write_text("file hook.mp4\nfile tail.mp4\n")
            out = HERE / f"pool-{name}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-i", "parts.txt",
                            "-c", "copy", "-movflags", "+faststart", str(out)], cwd=folder, check=True)
            clock, captions = 0, []
            for n, (duration, _, caption) in enumerate(hook + SCENES, 1):
                captions.append(f"{n}\n{stamp(clock)} --> {stamp(clock+duration)}\n{caption}\n")
                clock += duration
            out.with_suffix(".srt").write_text("\n".join(captions), encoding="utf-8")
            print(out)


if __name__ == "__main__":
    main()
