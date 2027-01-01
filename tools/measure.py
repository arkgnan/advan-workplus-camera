#!/usr/bin/env python3
"""Developer measurements. Nothing here runs during normal use.

  measure.py quality FILE.yuyv ...   raw 1280x720 YUYV of a STILL scene
  measure.py cpu [SECONDS]           CPU use of the running camera daemon
"""
import os
import sys
import time
from pathlib import Path

W, H = 1280, 720
FRAME = W * H * 2
SKIP = 25  # let the temporal filter and tone curve settle


def quality(path: str) -> None:
    # Odd steps, so samples do not always hit the same spot of an 8x8 JPEG block.
    offsets = [(y * W + x) * 2 for y in range(5, H - 8, 13) for x in range(5, W - 8, 17)]
    total = [0] * len(offsets)
    square = [0] * len(offsets)
    edge = [0] * len(offsets)
    frames = 0
    with open(path, "rb") as stream:
        stream.seek(SKIP * FRAME)
        while len(data := stream.read(FRAME)) == FRAME:
            frames += 1
            for i, o in enumerate(offsets):
                v = data[o]
                total[i] += v
                square[i] += v * v
                edge[i] += data[o + 4] - v
    if frames < 10:
        sys.exit(f"{path}: butuh minimal {SKIP + 10} frame")
    n = len(offsets)
    mean = [t / frames for t in total]
    # Median, so a small moving object does not dominate the result.
    noise = sorted(max(0.0, q / frames - m * m) for q, m in zip(square, mean))[n // 2] ** 0.5
    average = sum(mean) / n
    contrast = (sum((m - average) ** 2 for m in mean) / n) ** 0.5
    detail = sum(abs(e) / frames for e in edge) / n
    dark = 100 * sum(m <= 17 for m in mean) / n
    white = 100 * sum(m >= 234 for m in mean) / n
    print(f"{path}: frames={frames} brightness={average:.1f} contrast={contrast:.1f} "
          f"noise={noise:.2f} noise_pct={100 * noise / max(contrast, 0.1):.2f} "
          f"detail={detail:.2f} black%={dark:.1f} white%={white:.1f}")


def daemon_ticks() -> int:
    """User + system CPU ticks of the daemon and its children."""
    stats = {}
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        stats[int(entry.name)] = (int(fields[1]), int(fields[11]) + int(fields[12]), command)
    roots = {pid for pid, (_, _, cmd) in stats.items() if "advan-workplus-camera run" in cmd}
    if not roots:
        sys.exit("daemon kamera tidak berjalan")
    return sum(ticks for pid, (parent, ticks, _) in stats.items() if pid in roots or parent in roots)


def cpu(seconds: float) -> None:
    start, before = time.monotonic(), daemon_ticks()
    time.sleep(seconds)
    used = (daemon_ticks() - before) / os.sysconf("SC_CLK_TCK")
    print(f"cpu={100 * used / (time.monotonic() - start):.1f}% dari satu core")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "quality":
        for name in sys.argv[2:]:
            quality(name)
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "cpu":
        cpu(float(sys.argv[2]) if len(sys.argv) == 3 else 20.0)
    else:
        sys.exit(__doc__)
