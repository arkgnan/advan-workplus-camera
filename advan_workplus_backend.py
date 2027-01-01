#!/usr/bin/env python3
"""Advan WorkPlus Camera — Linux V2-style virtual camera with adaptive frame rate.

Pipeline:
  USB Camera (0c45:6366, 1280x720 MJPEG)
    -> FFmpeg quality filter (light spatial denoise, colour neutralisation,
       gentle gamma/contrast, warm balance, light sharpening)
    -> v4l2loopback device "Advan WorkPlus Camera" (a normal webcam for Zoom,
       Meet, Chrome, OBS, etc.)
    -> low-res luma tap -> adaptive mode controller

Adaptive target (auto):
  * Enough light : 25 fps primary (native 25 fps interval, exposure 400 ->
                   measured ~24.9 fps).  Fallback 24 fps (exposure 417 ->
                   ~23.9 fps) if 25 fps cannot be applied/maintained.
  * Low light    : 15 fps primary (native 15 fps interval, exposure 667 ->
                   measured ~15.0 fps), using neutral camera controls
                   (gain 0, gamma 120, lower brightness) so the image stays
                   clean and matches the camera's natural look.  Fallback
                    10 fps (exposure 1000 -> ~10 fps).
  Primary modes are the native 25/15 fps camera intervals with lower measured
  cadence jitter; 24/10 fps are silent automatic fallbacks (no normal UI
  option; available only for testing).  Fallback triggers automatically on
  apply errors, rounded-target fps loss, excessive cadence jitter, or unstable
  luma/flicker.  Measured fps are rounded to the nearest integer before being
  compared with the target (14.9 -> 15, 24.8 -> 25, 23.89 -> 24).
  Exposure/controls are changed live while FFmpeg is streaming, so no
  pipeline restart or freeze is needed when the light or policy changes.

Requires v4l2loopback (one-time sudo step: linux/setup-loopback.sh) and
ffmpeg.  Use `advan-workplus-camera run` in the foreground or `start`/`stop`.
"""
from __future__ import annotations

import argparse
import fcntl
from functools import lru_cache
import json
import math
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import camera_controls  # noqa: E402  (same directory)
import native_engine  # noqa: E402

LOOPBACK_LABEL = "Advan WorkPlus Camera"
DEFAULT_LOOPBACK_NR = os.environ.get("ADVPW_CAMERA_VIDEO_NR", "10")
CACHE_DIR = camera_controls.CACHE_DIR
STATE_FILE = CACHE_DIR / "hd-state.json"
ACTION_FILE = CACHE_DIR / "hd-action.json"
LOCK_FILE = CACHE_DIR / "hd.lock"
SLATE_FILE = CACHE_DIR / "slate.yuyv"
LOG_FILE = CACHE_DIR / "hd.log"
LOG_FILE_OLD = CACHE_DIR / "hd.log.old"

# Static luma tap size (bytes per frame = 64*36 = 2304).
STAT_W, STAT_H = 64, 36
STAT_SIZE = STAT_W * STAT_H
FRAME_W, FRAME_H = 1280, 720
FRAME_SIZE = FRAME_W * FRAME_H * 2
IDLE_FPS = 5  # still picture; more frames only waste CPU

def idle_slate(width: int = FRAME_W, height: int = FRAME_H) -> bytes:
    """Black YUYV frame with simple crossed-camera glyph; no branding text."""
    frame = bytearray([16, 128]) * (width * height)
    # Draw centered outlined camera body and crossed diagonal, neutral white.
    cx, cy, scale = width // 2, height // 2, max(4, min(width, height) // 24)
    def pixel(x: int, y: int) -> None:
        if 0 <= x < width and 0 <= y < height:
            i = (y * width + x) * 2
            frame[i] = 200
    def line(x0: int, y0: int, x1: int, y1: int) -> None:
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx - dy
        while True:
            pixel(x0, y0)
            if x0 == x1 and y0 == y1: break
            e2 = 2 * err
            if e2 > -dy: err -= dy; x0 += sx
            if e2 < dx: err += dx; y0 += sy
    left, right, top, bottom = cx - 3*scale, cx + 3*scale, cy - 2*scale, cy + 2*scale
    line(left, top, right, top); line(left, bottom, right, bottom)
    line(left, top, left, bottom); line(right, top, right, bottom)
    line(right, cy-scale, right+2*scale, cy-2*scale)
    line(right+2*scale, cy-2*scale, right+2*scale, cy+2*scale)
    line(right+2*scale, cy+2*scale, right, cy+scale)
    line(cx-3*scale, cy-3*scale, cx+3*scale, cy+3*scale)
    line(cx+3*scale, cy-3*scale, cx-3*scale, cy+3*scale)
    return bytes(frame)

# Shared cleanup; low-light gets stronger chroma denoise and red-midtones trim.
FILTER = (
    "format=yuv420p,"
    "removegrain=m0=4,"
    "hqdn3d=2.4:2.8:3.2:3.6,"
    "boxblur=lr=0:lp=0:cr=2:cp=1,"
    "eq=contrast=1.03:saturation=0.98:gamma=1.45:gamma_weight=0.85,"
    "colorbalance=rm=-0.12:bm=0.015:pl=1,"
    "unsharp=5:5:0.3:5:5:0"
)
LOW_LIGHT_FILTER = FILTER.replace(
    "hqdn3d=2.4:2.8:3.2:3.6,",
    "hqdn3d=2.8:3.8:4.0:5.0,",
).replace(
    "eq=contrast=1.03:saturation=0.98:gamma=1.45:gamma_weight=0.85,"
    "colorbalance=rm=-0.12:bm=0.015:pl=1",
    "eq=contrast=1.08:saturation=0.95:gamma=1.55:gamma_weight=0.85,"
    "colorbalance=rm=-0.20:bm=0.015:pl=1",
).replace(
    "unsharp=5:5:0.3:5:5:0",
    "unsharp=5:5:0.45:5:5:0",
)

# Center-region thresholds avoid a bright wall/lamp masking a dark face.
# The tap is 64x36, and the central 50% x / 61% y region is used for Auto.
THRESHOLDS = {
    "dark": float(os.environ.get("ADVPW_CAMERA_LIGHT_DARK", "10.5")),
    "dim_enter": float(os.environ.get("ADVPW_CAMERA_LIGHT_ENTER", "12.2")),
    "dim_exit": float(os.environ.get("ADVPW_CAMERA_LIGHT_EXIT", "13.0")),
}

# hidden test hook, scales the luma used for decisions only
LUMA_SCALE = float(os.environ.get("ADVPW_CAMERA_LUMA_SCALE", "1"))

MODE_LABELS = {
    "hd25": "25 fps",
    "hd24": "24 fps",
    "hd15": "15 fps",
    "hd10": "10 fps",
    "off": "default pabrik · passthrough",
}
TARGET_FPS = {"hd25": 25, "hd24": 24, "hd15": 15, "hd10": 10, "off": 0}

# Primary/fallback pairs come from camera_controls so the tray, CLI and docs agree:
#   bright: primary 25 fps (native interval 0.040 s), fallback 24 fps
#   dim   : primary 15 fps (native interval 0.067 s), fallback 10 fps
BRIGHT_MODES = (camera_controls.HD_PRIMARY["bright"], camera_controls.HD_FALLBACK["bright"])
DIM_MODES = (camera_controls.HD_PRIMARY["dim"], camera_controls.HD_FALLBACK["dim"])
ALL_MODES = BRIGHT_MODES + DIM_MODES
LANE = {m: "bright" for m in BRIGHT_MODES}
LANE.update({m: "dim" for m in DIM_MODES})

# Must match ref_contrast/ref_gamma in native/awc_dsp.c and eq filters above.
REF_CURVE = {"bright": (1.03, 1.45), "dim": (1.08, 1.55)}
# Measured values are provisional until Task 15.
BLACK_LEVEL = {"bright": 0.0, "dim": 0.0}
RESPONSE = {"bright": 1.0, "dim": 0.917}


@lru_cache(maxsize=4096)
def _camera_level(luma: float, lane: str) -> float:
    """Undo reference curve: reported luma 0..255 -> camera level 0..1."""
    contrast, gamma = REF_CURVE[lane]
    target, low, high = luma / 255.0, 0.0, 1.0
    for _ in range(20):
        middle = (low + high) / 2
        v = max(0.0, contrast * (middle - 0.5) + 0.5)
        if v * 0.15 + v ** (1 / gamma) * 0.85 < target:
            low = middle
        else:
            high = middle
    return low


def light_index(luma: float, mode: str) -> float:
    """Scene brightness on one scale; about 12.5 = limit 25 fps."""
    lane = LANE[mode]
    black = BLACK_LEVEL[lane]
    level = max(0.0, (_camera_level(round(luma, 1), lane) - black) / (1 - black))
    exposure = camera_controls.HD_PROFILES[mode].exposure_time / 400
    return 100 * level ** 2.2 / (exposure * RESPONSE[lane])

ALTERNATE = {
    BRIGHT_MODES[0]: BRIGHT_MODES[1],
    BRIGHT_MODES[1]: BRIGHT_MODES[0],
    DIM_MODES[0]: DIM_MODES[1],
    DIM_MODES[1]: DIM_MODES[0],
}
INITIAL_MODE = {
    "auto": BRIGHT_MODES[0],
    "25": "hd25",
    "24": "hd24",
    "15": "hd15",
    "10": "hd10",
}

# Silent automatic fallback.  The target is judged using user-visible
# rounding: 14.9 is 15 fps, 24.8 is 25 fps, 23.89 is 24 fps.  Therefore a mode
# falls back when measured fps drops below target - 0.5 after FALLBACK_SETTLE
# seconds.  Jitter (CV of frame intervals) and luma flicker are extra
# automatic triggers for glitches / mains-flicker shadows.
FALLBACK_SETTLE = float(os.environ.get("ADVPW_CAMERA_FALLBACK_SETTLE", "5.0"))
FALLBACK_JITTER_CV = float(os.environ.get("ADVPW_CAMERA_FALLBACK_JITTER", "0.35"))
FALLBACK_FLICKER = float(os.environ.get("ADVPW_CAMERA_FALLBACK_FLICKER", "4.0"))
BANDING_LIMIT = float(os.environ.get("ADVPW_CAMERA_BANDING_LIMIT", "3.0"))
# Hidden testing override: absolute minimum measured fps (e.g. 26 forces 25 ->
# 24 fallback; 16 forces 15 -> 16).  Unset = use rounding rule.
_raw_min_fps = os.environ.get("ADVPW_CAMERA_FALLBACK_MIN_FPS", "").strip()
FALLBACK_MIN_FPS = float(_raw_min_fps) if _raw_min_fps else None


def rounded_fps(fps: float) -> int:
    """Round half up to the nearest integer fps (24.5 -> 25, 23.5 -> 24)."""
    return int(math.floor(fps + 0.5))


def initial_mode_for(policy: str) -> str:
    return "off" if policy == "off" else INITIAL_MODE.get(policy, BRIGHT_MODES[0])


def filter_for_mode(mode: str) -> Optional[str]:
    if mode == "off":
        return None
    return LOW_LIGHT_FILTER if mode in DIM_MODES else FILTER


def cadence_jitter(samples) -> float:
    """Coefficient of variation of inter-frame arrival intervals."""
    items = list(samples)
    if len(items) < 4:
        return 0.0
    intervals = [b[0] - a[0] for a, b in zip(items, items[1:]) if b[0] > a[0]]
    if len(intervals) < 3:
        return 0.0
    mean = sum(intervals) / len(intervals)
    if mean <= 0:
        return 0.0
    var = sum((x - mean) ** 2 for x in intervals) / len(intervals)
    return math.sqrt(var) / mean


def luma_flicker(samples) -> float:
    """Mean absolute frame-to-frame average-luma change (flicker heuristic)."""
    items = list(samples)
    if len(items) < 4:
        return 0.0
    lv = [l for _, l in items]
    return sum(abs(b - a) for a, b in zip(lv, lv[1:])) / (len(lv) - 1)


def row_banding(frame: bytes, width: int = STAT_W, height: int = STAT_H) -> float:
    """Score horizontal light bands in one gray tap frame (0..255 luma)."""
    if len(frame) != width * height or height < 5:
        return 0.0
    rows = [sum(frame[y * width:(y + 1) * width]) / width for y in range(height)]
    residual = []
    for y in range(2, height - 2):
        trend = sum(rows[y - 2:y + 3]) / 5
        residual.append(rows[y] - trend)
    return math.sqrt(sum(value * value for value in residual) / len(residual))


def center_luma(frame: bytes, width: int = STAT_W, height: int = STAT_H) -> float:
    """Average central image region, excluding bright peripheral background."""
    x0, x1 = width // 4, width * 3 // 4
    y0, y1 = height * 19 // 100, height * 81 // 100
    return sum(frame[y * width + x] for y in range(y0, y1) for x in range(x0, x1)) / ((x1 - x0) * (y1 - y0))


def fallback_reason(current: str, measured_fps: float, elapsed: float,
                    tried: bool, jitter: float = 0.0, flicker: float = 0.0,
                    min_fps: Optional[float] = None,
                    jitter_limit: Optional[float] = None,
                    flicker_limit: Optional[float] = None) -> Optional[str]:
    """Return a human reason when `current` should switch to its alternate."""
    if tried or elapsed < FALLBACK_SETTLE:
        return None
    if measured_fps <= 0:
        return None
    if min_fps is None:
        min_fps = FALLBACK_MIN_FPS
    threshold = min_fps if min_fps is not None else TARGET_FPS[current] - 0.5
    if measured_fps < threshold:
        return (
            f"fps {measured_fps:.1f} (dibulatkan {rounded_fps(measured_fps)}, "
            f"target {TARGET_FPS[current]})"
        )
    jl = FALLBACK_JITTER_CV if jitter_limit is None else jitter_limit
    if jitter > jl:
        return f"jitter {jitter:.2f} > {jl:.2f}"
    fl = FALLBACK_FLICKER if flicker_limit is None else flicker_limit
    if flicker > fl:
        return f"luma tidak stabil {flicker:.1f} > {fl:.1f}"
    return None


def should_fallback_mode(current: str, measured_fps: float, elapsed: float,
                         tried: bool, min_fps: Optional[float] = None,
                         jitter: float = 0.0, flicker: float = 0.0) -> bool:
    return fallback_reason(
        current, measured_fps, elapsed, tried, jitter=jitter, flicker=flicker,
        min_fps=min_fps,
    ) is not None


class HDError(RuntimeError):
    pass


class AlreadyRunning(HDError):
    pass


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def read_state() -> Optional[dict]:
    try:
        data = json.loads(STATE_FILE.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def send_action(action: str) -> int:
    request_id = time.time_ns()
    _atomic_write_json(ACTION_FILE, {"action": action, "id": request_id})
    return request_id


def _pid_cmdline(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _pid_is_hd(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    cmdline = _pid_cmdline(pid)
    args = cmdline.split()
    script = next((Path(arg).name for arg in args if "advan-workplus-camera" in arg), "")
    return script == "advan-workplus-camera" and "run" in args


def active_state() -> Optional[dict]:
    state = read_state()
    if not state:
        return None
    pid = int(state.get("pid") or 0)
    if state.get("status") == "running" and _pid_is_hd(pid):
        return state
    return None


def _loopback_name(devnode: str) -> str:
    try:
        node = Path("/sys/class/video4linux") / Path(devnode).name
        return (node / "name").read_text().strip()
    except OSError:
        return ""


def find_loopback(override: Optional[str] = None) -> Optional[str]:
    """Find the v4l2loopback device.

    Prefers a device labelled "Advan WorkPlus Camera" (set by setup-loopback.sh),
    but also accepts a loopback loaded with a bare `modprobe v4l2loopback`
    (card label "Dummy video device ...", driver "v4l2 loopback").
    """
    if override:
        return override if Path(override).exists() else None
    env = os.environ.get("ADVPW_CAMERA_DEVICE")
    if env:
        return env if Path(env).exists() else None
    root = Path("/sys/class/video4linux")
    if not root.exists():
        return None
    nodes = sorted(root.glob("video*"), key=lambda p: int("".join(ch for ch in p.name if ch.isdigit()) or 0))
    labelled: list[str] = []
    fallback: list[str] = []
    for node in nodes:
        try:
            name = (node / "name").read_text().strip()
        except OSError:
            continue
        if LOOPBACK_LABEL.lower() in name.lower():
            labelled.append(f"/dev/{node.name}")
            continue
        if "dummy video device" in name.lower():
            fallback.append(f"/dev/{node.name}")
            continue
        devnode = f"/dev/{node.name}"
        try:
            proc = subprocess.run(
                ["v4l2-ctl", "-d", devnode, "--info"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0 and "v4l2 loopback" in proc.stdout.lower():
            fallback.append(devnode)
    if labelled:
        return labelled[0]
    return fallback[0] if fallback else None


def loopback_missing_message() -> str:
    return (
        f"Kamera virtual '{LOOPBACK_LABEL}' belum tersedia.\n"
        "Jalankan sekali (butuh sudo):\n"
        "  sudo ~/.local/share/advan-workplus-camera/setup-loopback.sh\n"
        "atau dari repo: sudo linux/setup-loopback.sh\n"
        "Setelah itu buka ulang daftar kamera di aplikasi video call."
    )


def build_ffmpeg_cmd(camera: str, sink: str, mode: str = "hd25") -> list[str]:
    """Build the FFmpeg command.

    sink = "v4l2:/dev/videoN" -> live virtual camera
           "file:/path.mkv"    -> test recording (no loopback needed)
           "null"              -> discard main output (test)
    The gray luma stream is always written to stdout.
    """
    image_filter = filter_for_mode(mode)
    fc = (
        f"[0:v]split=2[out][stat];[stat]scale={STAT_W}:{STAT_H}:flags=area,format=gray[gray]"
        if image_filter is None else
        f"[0:v]{image_filter},split=2[out][stat];"
        f"[stat]scale={STAT_W}:{STAT_H}:flags=area,format=gray[gray]"
    )
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "v4l2", "-input_format", "mjpeg", "-video_size", camera_controls.CAPTURE_SIZE,
        "-framerate", "30", "-i", camera,
        "-filter_complex", fc,
        "-map", "[out]", "-fps_mode", "passthrough",
    ]
    if sink.startswith("v4l2:"):
        dev = sink.split(":", 1)[1]
        cmd += ["-f", "v4l2", "-pix_fmt", "yuyv422", dev]
    elif sink.startswith("file:"):
        path = sink.split(":", 1)[1]
        cmd += ["-c:v", "mjpeg", "-q:v", "3", "-y", path]
    elif sink == "null":
        cmd += ["-f", "null", "-"]
    else:
        raise HDError(f"Sink tidak dikenal: {sink}")
    # Each output needs passthrough: otherwise FFmpeg defaults to CFR 30 fps
    # and duplicates frames (wrong fps readout and duplicated frames in the
    # virtual camera).  With passthrough the camera's real 24/25/15 fps cadence
    # is preserved on both the sink and the luma tap.
    cmd += ["-map", "[gray]", "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    return cmd


def build_capture_cmd(camera: str, mode: str) -> list[str]:
    """Capture/filter camera frames for relay; virtual-device writer stays open."""
    image_filter = filter_for_mode(mode)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "v4l2", "-input_format", "mjpeg", "-video_size", camera_controls.CAPTURE_SIZE,
        "-framerate", "30", "-i", camera,
    ]
    if image_filter:
        cmd += ["-vf", image_filter]
    return cmd + ["-fps_mode", "passthrough", "-pix_fmt", "yuyv422", "-f", "rawvideo", "pipe:1"]


def build_loopback_writer_cmd(device: str) -> list[str]:
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "rawvideo", "-pixel_format", "yuyv422", "-video_size", f"{FRAME_W}x{FRAME_H}",
        "-framerate", "30", "-use_wallclock_as_timestamps", "1", "-i", "pipe:0",
        "-fps_mode", "passthrough", "-pix_fmt", "yuyv422", "-f", "v4l2", device,
    ]


def write_all(stream, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise BrokenPipeError("stream closed during frame write")
        view = view[written:]


def _sink_default(devnode: Optional[str]) -> str:
    if not devnode:
        raise HDError(loopback_missing_message())
    return f"v4l2:{devnode}"


class StatsReader(threading.Thread):
    """Read 64x36 gray frames and enqueue (time, luma, horizontal-band score)."""

    def __init__(self, stream, out: "queue.Queue[tuple[float, float, float, float]]"):
        super().__init__(daemon=True, name="hd-stats")
        self.stream = stream
        self.out = out
        self.stop_flag = threading.Event()
        self.prev_rows: Optional[list[float]] = None

    def run(self) -> None:
        try:
            while not self.stop_flag.is_set():
                data = self.stream.read(STAT_SIZE)
                if not data or len(data) < STAT_SIZE:
                    break
                rows = [sum(data[y * STAT_W:(y + 1) * STAT_W]) / STAT_W for y in range(STAT_H)]
                luma = center_luma(data)
                banding = row_banding(data)
                motion = 0.0 if self.prev_rows is None else sum(abs(a - b) for a, b in zip(rows, self.prev_rows)) / STAT_H
                self.prev_rows = rows
                self.out.put((time.monotonic(), luma, banding, motion))
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.out.put((time.monotonic(), -1.0, 0.0, 0.0))
            except Exception:
                pass


class ModeController:
    """Hysteresis + debounce controller for adaptive 25/24 <-> 15/10 fps modes."""

    FLIP_WINDOW = 180.0
    NOISE_LIMIT = float(os.environ.get("ADVPW_CAMERA_NOISE_LIMIT", "5.0"))

    def __init__(self, policy: str, start_mode: str, thresholds: Optional[dict] = None):
        self.policy = policy  # auto | 25 | 24 | 15 | 10
        self.current = start_mode
        # Lane memory always starts at the primary mode. A test start in 24/10
        # must not become the remembered user preference.
        self.bright_mode = BRIGHT_MODES[0]
        self.dim_mode = DIM_MODES[0]
        self.fallback_tried = {"bright": False, "dim": False}
        self.th = dict(THRESHOLDS)
        if thresholds:
            self.th.update(thresholds)
        self.window: deque[tuple[float, float]] = deque()
        self.flips: deque[float] = deque()
        self.pending: Optional[str] = None
        self.pending_since = 0.0
        self.suppress_until = 0.0
        self.last_eval = 0.0
        self.noise: Optional[float] = None  # None = FFmpeg path, light only

    @property
    def target_fps(self) -> int:
        return TARGET_FPS[self.current]

    def reset_window(self, now: float) -> None:
        self.window.clear()
        self.pending = None
        self.suppress_until = now + 2.2

    def add(self, now: float, luma: float) -> None:
        self.window.append((now, luma))
        # Short window: light-level decisions follow recent frames; the
        # debounce below rejects brief shadows/blips without letting a 2 s
        # moving average linger on a short dark spike.
        cutoff = now - 0.8
        while self.window and self.window[0][0] < cutoff:
            self.window.popleft()

    def average(self) -> Optional[float]:
        if not self.window:
            return None
        return sum(v for _, v in self.window) / len(self.window)

    def fallback_candidate(self, measured_fps: float, elapsed: float,
                           jitter: float = 0.0, flicker: float = 0.0,
                           min_fps: Optional[float] = None
                           ) -> Optional[tuple[str, str]]:
        """Return (alternate_mode, reason) when the current mode should fall back."""
        if self.current == "off":
            return None
        lane = LANE[self.current]
        reason = fallback_reason(
            self.current, measured_fps, elapsed, self.fallback_tried[lane],
            jitter=jitter, flicker=flicker, min_fps=min_fps,
        )
        if reason is None:
            return None
        return ALTERNATE[self.current], reason

    def mark_fallback(self, new_mode: str) -> None:
        """Remember that this lighting lane switched to its fallback."""
        lane = LANE[new_mode]
        self.fallback_tried[lane] = True
        if lane == "bright":
            self.bright_mode = new_mode
        else:
            self.dim_mode = new_mode

    def set_policy(self, policy: str) -> str:
        """Change policy live; return the mode that policy wants now."""
        if policy not in camera_controls.HD_POLICIES:
            raise ValueError(f"Kebijakan HD tidak dikenal: {policy}")
        self.policy = policy
        if policy == "auto":
            # Resume the lane's remembered working mode (primary unless that
            # lane already fell back automatically), not a temporary test mode.
            if self.current == "off" or LANE[self.current] == "bright":
                return self.bright_mode
            return self.dim_mode
        if policy == "25":
            return self.bright_mode
        if policy == "24":
            return "hd24"
        if policy == "15":
            return self.dim_mode
        if policy == "10":
            return "hd10"
        return "off"

    def exit_level(self, now: float) -> float:
        """Raise dim exit threshold after repeated mode flips."""
        while self.flips and self.flips[0] < now - self.FLIP_WINDOW:
            self.flips.popleft()
        extra = max(0, len(self.flips) - 2)
        return self.th["dim_exit"] * min(1.25, 1.08 ** extra)

    def _candidate(self, light: float, now: float) -> Optional[str]:
        if self.policy != "auto":
            return None
        if self.current in BRIGHT_MODES:
            if self.noise is None:
                dim = light < self.th["dim_enter"]
            else:
                dim = light < self.th["dark"] or (
                    light < self.th["dim_exit"] and self.noise > self.NOISE_LIMIT
                )
            return self.dim_mode if dim else None
        if self.current in DIM_MODES:
            return self.bright_mode if light > self.exit_level(now) else None
        return None

    def evaluate(self, now: float) -> Optional[str]:
        """Return the new mode if a switch should happen now."""
        if now < self.suppress_until:
            return None
        if now - self.last_eval < 0.25:
            return None
        if len(self.window) < 5:
            return None
        span = self.window[-1][0] - self.window[0][0]
        if span < 0.3:
            return None
        self.last_eval = now
        avg = self.average()
        if avg is None:
            return None
        cand = self._candidate(avg, now)
        if cand is None:
            self.pending = None
            return None
        if cand != self.pending:
            self.pending = cand
            self.pending_since = now
            return None
        if now - self.pending_since < 1.5:
            return None
        self.current = cand
        self.pending = None
        self.flips.append(now)
        self.reset_window(now)
        return cand


class HDSession:
    def __init__(self, camera: Optional[str], sink: str, policy: str, duration: Optional[float],
                 luma_scale: float):
        self.camera = camera
        self.sink = sink
        self.policy = policy
        self.duration = duration
        self.luma_scale = luma_scale
        self.saved_profile = camera_controls.load_profile() if camera else None
        self.start_mode = initial_mode_for(policy)
        self.controller = ModeController(policy, self.start_mode)
        self.mode_since = time.monotonic()
        self.proc: Optional[subprocess.Popen] = None
        self.reader: Optional[StatsReader] = None
        self.q: "queue.Queue[tuple[float, float, float, float]]" = queue.Queue()
        self.samples: deque[tuple[float, float]] = deque()
        self.band_samples: deque[tuple[float, float]] = deque()
        self.prev_luma_rows: Optional[list[float]] = None
        self.motion_samples: deque[tuple[float, float]] = deque()
        self.stop_event = threading.Event()
        self.started_at = time.monotonic()
        self.last_state_write = 0.0
        self.last_policy_check = 0.0
        self.last_request_id = None
        self.last_log = ""
        self.last_error: Optional[str] = None
        self.lock_fd = None
        self.writer: Optional[subprocess.Popen] = None
        self.relay_stop = threading.Event()
        self.active = False
        self.last_action_id = None
        self.engine: Optional[native_engine.NativeEngine] = None

    # -- lock ---------------------------------------------------------------
    def acquire_lock(self) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.lock_fd = open(LOCK_FILE, "w")
        try:
            fcntl.flock(self.lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunning("Sesi Advan WorkPlus Camera sudah aktif.") from exc

    # -- logging ------------------------------------------------------------
    def log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)

    # -- mode controls ------------------------------------------------------
    def apply_mode(self, mode: str) -> None:
        profile = (camera_controls.PROFILE_BY_NAME["default"] if mode == "off"
                   else camera_controls.HD_PROFILES[mode])
        mismatches = camera_controls.apply_profile(self.camera, profile)
        if mismatches:
            raise HDError("Kontrol kamera gagal diverifikasi: " + "; ".join(mismatches))
        self.controller.current = mode
        self.mode_since = time.monotonic()
        if self.engine and self.active:
            self.engine.set_mode(mode)
        self.log(f"mode -> {mode} ({MODE_LABELS[mode]}, exposure={profile.exposure_time})")

    def restart_ffmpeg(self) -> None:
        """Rebuild graph when crossing filtered/passthrough boundary."""
        if self.reader:
            self.reader.stop_flag.set()
        self.stop_ffmpeg()
        self.q = queue.Queue()
        self.start_ffmpeg()

    def switch_mode(self, target: str, now: float, prev: Optional[str] = None,
                    prefix: str = "") -> bool:
        """Apply target; on error try its lane fallback, else restore prev."""
        if prev is None:
            prev = self.controller.current
        try:
            self.apply_mode(target)
            if self.engine is None and filter_for_mode(target) != filter_for_mode(prev):
                self.restart_ffmpeg()
            return True
        except (camera_controls.CameraError, camera_controls.BusyError, HDError) as exc:
            alt = ALTERNATE.get(target)
            lane = LANE.get(target)
            if alt and lane and not self.controller.fallback_tried[lane]:
                self.controller.mark_fallback(alt)
                self.log(
                    f"{prefix}{MODE_LABELS[target]} gagal diterapkan ({exc}); "
                    f"fallback ke {MODE_LABELS[alt]}"
                )
                try:
                    self.apply_mode(alt)
                    self.samples.clear()
                    self.band_samples.clear()
                    self.controller.reset_window(time.monotonic())
                    return True
                except (camera_controls.CameraError, camera_controls.BusyError, HDError) as exc2:
                    self.log(f"fallback {MODE_LABELS[alt]} gagal: {exc2}")
            else:
                self.log(f"{prefix}gagal pindah mode {MODE_LABELS[target]}: {exc}")
            self.controller.current = prev
            return False

    def change_policy(self, policy: str, now: float) -> bool:
        """Live policy change via the tray/CLI (`advan-workplus-camera mode`)."""
        old_policy = self.policy
        target = self.controller.set_policy(policy)
        self.policy = policy
        self.log(f"profil -> {policy} (sebelumnya {old_policy})")
        if target == self.controller.current:
            return False
        prev = self.controller.current
        self.switch_mode(target, now, prev=prev, prefix="profil: ")
        self.samples.clear()
        self.band_samples.clear()
        self.motion_samples.clear()
        self.controller.reset_window(now)
        return True

    # -- state --------------------------------------------------------------
    def write_state(self, now: float, fps: float, luma: Optional[float],
                    banding: Optional[float] = None, status: str = "running") -> None:
        if status == "running":
            lane = LANE.get(self.controller.current, "off")
            data = {
                "status": "running",
                "camera_active": self.active,
                "action_id": self.last_action_id,
                "pid": os.getpid(),
                "started": _now_iso(),
                "mode": self.policy,
                "profile": self.controller.current,
                "label": MODE_LABELS[self.controller.current],
                "lane": lane,
                "target_fps": self.controller.target_fps,
                "measured_fps": round(fps, 1),
                "display_fps": rounded_fps(fps) if fps > 0 else 0,
                "luma": round(luma, 1) if luma is not None else None,
                "light_index": (round(light_index(luma, self.controller.current), 1)
                                if luma is not None and self.controller.current != "off" else None),
                "banding": round(banding, 2) if banding is not None else None,
                "banding_detected": banding is not None and banding >= BANDING_LIMIT,
                "power_line_frequency_hz": 50,
                "luma_scale": self.luma_scale,
                "sink": self.sink,
                "device": self.camera,
                "updated": time.time(),
                "auto": self.policy == "auto",
                "engine": "native" if self.engine else "ffmpeg",
                "noise": self.engine.noise if self.engine and self.active else None,
                "visible": self.engine.visible if self.engine and self.active else None,
                "noise_limit": self.controller.NOISE_LIMIT,
            }
            if self.last_error:
                data["error"] = self.last_error
            _atomic_write_json(STATE_FILE, data)
        self.last_state_write = now

    # -- process management -------------------------------------------------
    def start_ffmpeg(self) -> None:
        if self.engine:
            self.engine.open(self.camera, self.controller.current)
            return
        cmd = (build_capture_cmd(self.camera, self.controller.current)
               if self.sink.startswith("v4l2:") else
               build_ffmpeg_cmd(self.camera, self.sink, self.controller.current))
        self.log("ffmpeg: " + " ".join(cmd))
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, bufsize=STAT_SIZE,
        )
        if not self.sink.startswith("v4l2:"):
            self.reader = StatsReader(self.proc.stdout, self.q)
            self.reader.start()

    def stop_ffmpeg(self) -> str:
        if self.engine:
            if self.engine.proc.poll() is None:
                self.engine.close()
            return ""
        if not self.proc:
            return ""
        proc = self.proc
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        err = ""
        try:
            if proc.stderr:
                err = proc.stderr.read().decode("utf-8", "replace").strip()
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        self.proc = None
        return err

    def restore_camera(self) -> None:
        if not self.camera or not self.saved_profile:
            return
        profile = camera_controls.PROFILE_BY_NAME.get(self.saved_profile) or camera_controls.PROFILE_BY_NAME["natural"]
        for attempt in range(4):
            try:
                mismatches = camera_controls.apply_profile(self.camera, profile)
                if not mismatches:
                    self.log(f"kamera asli dipulihkan: {profile.name}")
                    return
                self.log("pemulihan kamera asli sebagian: " + "; ".join(mismatches))
            except (camera_controls.CameraError, camera_controls.BusyError) as exc:
                if attempt == 3:
                    self.log(f"pemulihan kamera asli gagal: {exc}")
                    return
                time.sleep(0.35)
            else:
                return

    def relay_frames(self) -> None:
        """Feed one persistent loopback writer from camera frames or idle slate."""
        assert self.writer is not None and self.writer.stdin is not None
        slate = idle_slate()
        next_idle = time.monotonic()
        while not self.relay_stop.is_set():
            proc = self.proc if self.active else None
            if proc is not None and proc.stdout is not None:
                try:
                    frame = proc.stdout.read(FRAME_SIZE)
                except (OSError, ValueError):
                    frame = b""
                if len(frame) != FRAME_SIZE:
                    time.sleep(0.01)
                    continue
                try:
                    write_all(self.writer.stdin, frame)
                except (BrokenPipeError, OSError) as exc:
                    self.last_error = f"Loopback writer berhenti: {exc}"
                    self.stop_event.set()
                    return
                gray = bytes(
                    frame[((y * FRAME_H // STAT_H) * FRAME_W + x * FRAME_W // STAT_W) * 2]
                    for y in range(STAT_H) for x in range(STAT_W)
                )
                rows = [sum(gray[y * STAT_W:(y + 1) * STAT_W]) / STAT_W for y in range(STAT_H)]
                now = time.monotonic()
                self.q.put((now, center_luma(gray), row_banding(gray),
                            0.0 if self.prev_luma_rows is None else
                            sum(abs(a - b) for a, b in zip(rows, self.prev_luma_rows)) / STAT_H))
                self.prev_luma_rows = rows
                continue
            try:
                write_all(self.writer.stdin, slate)
            except (BrokenPipeError, OSError) as exc:
                self.last_error = f"Loopback writer berhenti: {exc}"
                self.stop_event.set()
                return
            next_idle += 1 / IDLE_FPS
            self.relay_stop.wait(max(0, next_idle - time.monotonic()))

    def _activate(self) -> None:
        if self.active:
            return
        self.camera = camera_controls.find_camera()
        self.saved_profile = camera_controls.load_profile()
        self.controller.current = self.start_mode = initial_mode_for(self.policy)
        try:
            self.apply_mode(self.start_mode)
            time.sleep(0.25)
            self.start_ffmpeg()
            self.active = True
            self.mode_since = time.monotonic()
            self.samples.clear()
            self.band_samples.clear()
            self.motion_samples.clear()
            self.prev_luma_rows = None
            self.log("kamera fisik aktif; loopback tetap tersambung")
        except Exception:
            self.restore_camera()
            self.camera = None
            self.saved_profile = None
            raise

    def _deactivate(self) -> None:
        if not self.active and not self.proc:
            return
        self.stop_ffmpeg()
        self.active = False
        self.restore_camera()
        self.camera = None
        self.saved_profile = None
        self.samples.clear()
        self.band_samples.clear()
        self.motion_samples.clear()
        self.prev_luma_rows = None
        self.log("kamera fisik berhenti; slate idle dikirim")

    def start_engine(self, device: str) -> bool:
        """Start the native engine; False means the FFmpeg path must be used."""
        binary = native_engine.find_engine()
        if binary is None:
            self.log("engine native tidak tersedia; memakai FFmpeg")
            return False
        try:
            SLATE_FILE.write_bytes(idle_slate())
            self.engine = native_engine.NativeEngine(binary, device, SLATE_FILE, self.q)
        except (OSError, native_engine.EngineError) as exc:
            self.log(f"{exc}; memakai FFmpeg")
            return False
        self.log("engine native aktif")
        return True

    def run_persistent(self) -> int:
        """Keep loopback advertised; access physical camera only after activate."""
        self.acquire_lock()
        camera_controls.clear_hd_request()
        ACTION_FILE.unlink(missing_ok=True)
        STATE_FILE.unlink(missing_ok=True)
        device = self.sink.split(":", 1)[1]
        relay = None
        if self.start_engine(device):
            self.writer = self.engine.proc
        else:
            self.writer = subprocess.Popen(
                build_loopback_writer_cmd(device), stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=FRAME_SIZE,
            )
            time.sleep(0.5)
            if self.writer.poll() is not None:
                raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
            relay = threading.Thread(target=self.relay_frames, daemon=True, name="camera-relay")
            relay.start()
        self.started_at = time.monotonic()
        self.controller.current = "off"
        self.active = False
        last_fps = 0.0
        last_luma = None
        last_banding = None
        action_id = None
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                try:
                    action = json.loads(ACTION_FILE.read_text())
                except (OSError, ValueError):
                    action = None
                if action and action.get("id") != action_id:
                    action_id = action.get("id")
                    self.last_action_id = action_id
                    if action.get("action") == "activate":
                        self.last_error = None
                        try:
                            self._activate()
                        except (camera_controls.CameraError, camera_controls.BusyError, HDError,
                                native_engine.EngineError, OSError) as exc:
                            self.last_error = str(exc)
                            self.log(f"Aktivasi gagal: {exc}")
                    elif action.get("action") == "deactivate":
                        self._deactivate()
                        last_fps = 0.0
                        last_luma = last_banding = None
                    elif action.get("action") == "shutdown":
                        self.stop_event.set()
                        break

                if now - self.last_policy_check >= 0.4:
                    self.last_policy_check = now
                    req = camera_controls.read_hd_request()
                    if req and req.get("id") != self.last_request_id:
                        self.last_request_id = req.get("id")
                        requested = req.get("policy")
                        if requested and requested != self.policy:
                            if self.active:
                                if self.change_policy(requested, now):
                                    last_fps = 0.0
                                    last_luma = None
                            else:
                                self.policy = requested
                                self.controller = ModeController(requested, initial_mode_for(requested))
                                self.start_mode = self.controller.current

                while True:
                    try:
                        ts, luma, banding, motion = self.q.get_nowait()
                    except queue.Empty:
                        break
                    self.samples.append((ts, luma))
                    self.band_samples.append((ts, banding))
                    self.motion_samples.append((ts, motion))
                    if self.active and self.controller.current != "off":
                        self.controller.add(
                            ts, light_index(luma, self.controller.current) * self.luma_scale)
                cutoff = now - 2.0
                while self.samples and self.samples[0][0] < cutoff:
                    self.samples.popleft()
                while self.band_samples and self.band_samples[0][0] < cutoff:
                    self.band_samples.popleft()
                while self.motion_samples and self.motion_samples[0][0] < cutoff:
                    self.motion_samples.popleft()
                if self.active and len(self.samples) >= 2:
                    span = self.samples[-1][0] - self.samples[0][0]
                    last_fps = (len(self.samples) - 1) / span if span > 0.15 else 0.0
                    last_luma = sum(v for _, v in self.samples) / len(self.samples)
                    last_banding = sum(v for _, v in self.band_samples) / len(self.band_samples)
                    self.controller.noise = self.engine.visible if self.engine else None
                    new_mode = self.controller.evaluate(now) if self.policy == "auto" else None
                    if new_mode:
                        self.switch_mode(new_mode, now)
                        self.samples.clear()
                        self.band_samples.clear()
                        self.controller.reset_window(time.monotonic())
                    if len(self.samples) >= 8:
                        jitter = cadence_jitter(self.samples)
                        flicker = luma_flicker(self.samples)
                        motion = sum(v for _, v in self.motion_samples) / max(1, len(self.motion_samples))
                        if motion > 7.0:
                            flicker = 0.0
                    else:
                        jitter = flicker = 0.0
                    result = self.controller.fallback_candidate(
                        last_fps, now - self.mode_since, jitter=jitter, flicker=flicker,
                    )
                    if result:
                        alt, reason = result
                        current = self.controller.current
                        self.controller.mark_fallback(alt)
                        self.log(f"{MODE_LABELS[current]} fallback otomatis -> {MODE_LABELS[alt]} ({reason})")
                        try:
                            self.apply_mode(alt)
                        except (camera_controls.CameraError, camera_controls.BusyError, HDError) as exc:
                            self.log(f"fallback {MODE_LABELS[alt]} gagal: {exc}")
                        self.samples.clear()
                        self.band_samples.clear()
                        self.controller.reset_window(time.monotonic())
                    engine_error = self.engine.take_error() if self.engine else None
                    if engine_error or (self.proc and self.proc.poll() is not None):
                        self.last_error = engine_error or "Capture FFmpeg berhenti."
                        self.log(f"Kamera berhenti: {self.last_error}")
                        self._deactivate()
                        last_fps = 0.0
                        last_luma = last_banding = None
                if now - self.last_state_write >= 0.4:
                    self.write_state(now, last_fps, last_luma, last_banding)
                if self.writer.poll() is not None:
                    raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
                self.stop_event.wait(0.1)
            return 0
        except Exception as exc:
            self.last_error = str(exc)
            self.log(f"Gagal | {exc}")
            return 1
        finally:
            self._deactivate()
            self.relay_stop.set()
            if self.engine:
                self.engine.stop()
            if self.writer.poll() is None:
                self.writer.terminate()
                try:
                    self.writer.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.writer.kill()
                    self.writer.wait()
            try:
                self.writer.stdin.close()
            except (AttributeError, OSError):
                pass
            if relay:
                relay.join(timeout=2)
            STATE_FILE.unlink(missing_ok=True)
            ACTION_FILE.unlink(missing_ok=True)
            if self.lock_fd:
                fcntl.flock(self.lock_fd.fileno(), fcntl.LOCK_UN)
                self.lock_fd.close()

    # -- main loop ----------------------------------------------------------
    def run(self) -> int:
        if self.sink.startswith("v4l2:") and self.duration is None:
            return self.run_persistent()
        self.acquire_lock()
        # A request left over from a previous session must not override an
        # explicit --mode (e.g. CLI testing with --mode 25).
        camera_controls.clear_hd_request()
        self.controller.current = self.start_mode

        # Apply initial HD profile before opening the stream.  A short pause
        # lets the sensor flush queued frames after a previous long exposure.
        try:
            self.apply_mode(self.start_mode)
        except (camera_controls.CameraError, camera_controls.BusyError, HDError) as exc:
            alt = ALTERNATE.get(self.start_mode)
            lane = LANE.get(self.start_mode)
            if alt and lane and not self.controller.fallback_tried[lane]:
                self.log(
                    f"{MODE_LABELS[self.start_mode]} tidak bisa diterapkan ({exc}); "
                    f"fallback ke {MODE_LABELS[alt]}"
                )
                self.controller.mark_fallback(alt)
                self.apply_mode(alt)
            else:
                raise
        time.sleep(0.7)
        # Remove any stale state after lock acquisition.
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        self.start_ffmpeg()
        assert self.proc is not None
        assert self.reader is not None
        self.started_at = time.monotonic()
        self.mode_since = self.started_at

        last_fps = 0.0
        last_luma: Optional[float] = None
        last_banding: Optional[float] = None
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                if self.duration is not None and now - self.started_at >= self.duration:
                    self.log("durasi uji selesai")
                    break

                # Live profile switch requested by the tray (`mode` command).
                if now - self.last_policy_check >= 0.4:
                    self.last_policy_check = now
                    req = camera_controls.read_hd_request()
                    if req and req.get("id") != self.last_request_id:
                        self.last_request_id = req.get("id")
                        requested = req.get("policy")
                        if requested and requested != self.policy:
                            if self.change_policy(requested, now):
                                last_fps = 0.0
                                last_luma = None

                # Drain samples (also notices EOF sentinel -1).
                while True:
                    try:
                        ts, luma, banding, motion = self.q.get_nowait()
                    except queue.Empty:
                        break
                    if luma < 0:
                        # reader ended
                        if self.proc.poll() is not None:
                            break
                        continue
                    self.samples.append((ts, luma))
                    self.band_samples.append((ts, banding))
                    self.motion_samples.append((ts, motion))
                    if self.controller.current != "off":
                        self.controller.add(
                            ts, light_index(luma, self.controller.current) * self.luma_scale)
                cutoff = now - 2.0
                while self.samples and self.samples[0][0] < cutoff:
                    self.samples.popleft()
                while self.band_samples and self.band_samples[0][0] < cutoff:
                    self.band_samples.popleft()
                while self.motion_samples and self.motion_samples[0][0] < cutoff:
                    self.motion_samples.popleft()
                if len(self.samples) >= 2:
                    t0, _ = self.samples[0]
                    t1, _ = self.samples[-1]
                    span = t1 - t0
                    last_fps = (len(self.samples) - 1) / span if span > 0.15 else 0.0
                    last_luma = sum(v for _, v in self.samples) / len(self.samples)
                    if self.band_samples:
                        last_banding = sum(v for _, v in self.band_samples) / len(self.band_samples)

                prev_mode = self.controller.current
                self.controller.noise = self.engine.visible if self.engine else None
                new_mode = self.controller.evaluate(now) if self.policy == "auto" else None
                if new_mode:
                    self.switch_mode(new_mode, now, prev=prev_mode)
                    # Give the camera a moment to settle after exposure change.
                    self.samples.clear()
                    self.band_samples.clear()
                    self.controller.reset_window(time.monotonic())
                    last_fps = 0.0
                    last_luma = None
                    last_banding = None

                # Silent automatic fallback: rounding-based fps target,
                # cadence jitter, or luma flicker.
                if self.policy != "off" and len(self.samples) >= 8:
                    jitter = cadence_jitter(self.samples)
                    flicker = luma_flicker(self.samples)
                    motion = sum(v for _, v in self.motion_samples) / max(1, len(self.motion_samples))
                    # Screen/camera motion changes scene brightness legitimately;
                    # only interpret average-luma swings as flicker in a static view.
                    if motion > 7.0:
                        flicker = 0.0
                else:
                    jitter = flicker = 0.0
                result = self.controller.fallback_candidate(
                    last_fps, now - self.mode_since,
                    jitter=jitter, flicker=flicker,
                )
                if result:
                    alt, reason = result
                    cur = self.controller.current
                    self.controller.mark_fallback(alt)
                    self.log(
                        f"{MODE_LABELS[cur]} fallback otomatis -> "
                        f"{MODE_LABELS[alt]} ({reason})"
                    )
                    try:
                        self.apply_mode(alt)
                    except (camera_controls.CameraError, camera_controls.BusyError, HDError) as exc:
                        self.log(f"fallback {MODE_LABELS[alt]} gagal: {exc}")
                    self.samples.clear()
                    self.band_samples.clear()
                    self.controller.reset_window(time.monotonic())
                    last_fps = 0.0
                    last_luma = None

                if now - self.last_state_write >= 0.4:
                    self.write_state(now, last_fps, last_luma, last_banding)
                    if last_banding is not None:
                        detected = last_banding >= BANDING_LIMIT
                        if detected != getattr(self, "banding_detected", False):
                            self.banding_detected = detected
                            self.log(
                                "horizontal light banding terdeteksi "
                                f"(score={last_banding:.2f}, anti-flicker 50 Hz aktif)"
                                if detected else "horizontal light banding tidak terdeteksi"
                            )

                # Watch FFmpeg process.
                rc = self.proc.poll()
                if rc is not None:
                    err = self.stop_ffmpeg()
                    # Reader may have ended normally after duration; that's still an error
                    # if we did not request stop/duration.
                    raise HDError(f"Aliran FFmpeg berhenti (kode {rc}). {err[-400:]}".strip())
                time.sleep(0.05)

            # duration / signal exit
            err = self.stop_ffmpeg()
            if self.duration is None and not self.stop_event.is_set() and err:
                self.log("ffmpeg: " + err[-300:])
            return 0
        except Exception as exc:
            self.last_error = str(exc)
            self.log("Gagal | " + str(exc))
            self.stop_ffmpeg()
            return 1
        finally:
            self.stop_event.set()
            if self.reader:
                self.reader.stop_flag.set()
            try:
                STATE_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                self.restore_camera()
            except Exception as exc:
                self.log(f"peringatan saat memulihkan saved: {exc}")
            try:
                if self.lock_fd:
                    fcntl.flock(self.lock_fd.fileno(), fcntl.LOCK_UN)
                    self.lock_fd.close()
            except OSError:
                pass


def _spawn_log_rotation() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 512 * 1024:
            LOG_FILE.replace(LOG_FILE_OLD)
    except OSError:
        pass


def cmd_start(policy: Optional[str], sink: Optional[str]) -> int:
    if policy is None:
        policy = camera_controls.load_hd_policy()
    existing = active_state()
    if existing:
        print(
            "Sesi HD sudah aktif. | {} | {:.1f} fps".format(
                existing.get("label", existing.get("profile")), float(existing.get("measured_fps") or 0)
            )
        )
        return 1
    # Fail fast with a useful message when loopback is absent, unless a test
    # sink was explicitly requested.
    if sink is None:
        lb = find_loopback()
        if not lb:
            print(loopback_missing_message())
            return 2
    _spawn_log_rotation()
    cmd = [sys.executable, str(HERE / "advan-workplus-camera"), "run", "--mode", policy]
    if sink:
        cmd += ["--sink", sink]
    logf = open(LOG_FILE, "ab")
    proc = subprocess.Popen(
        cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
    logf.close()
    started = time.time()
    deadline = started + 12.0
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        st = read_state()
        if st and st.get("status") == "running" and int(st.get("pid") or 0) == proc.pid:
            print("OK kamera virtual siap; webcam fisik belum dibuka.")
            return 0
        time.sleep(0.15)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
    stale = read_state()
    if stale and int(stale.get("pid") or 0) == proc.pid:
        STATE_FILE.unlink(missing_ok=True)
    log_tail = ""
    try:
        log_tail = LOG_FILE.read_text(errors="replace")[-1200:].strip()
    except OSError:
        pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
    print("Gagal memulai Advan WorkPlus Camera.")
    print("Tidak ada frame kamera yang terbaca saat startup; matikan kamera di Meet lalu coba Aktifkan lagi.")
    if log_tail:
        print(log_tail)
    return 1


def cmd_mode(policy: str) -> int:
    """Save the virtual-camera policy; a running session picks it up live."""
    try:
        camera_controls.save_hd_policy(policy)
    except ValueError as exc:
        print(str(exc))
        return 1
    st = active_state()
    if st:
        camera_controls.send_hd_request(policy)
        print(f"OK profil {policy} diminta ({'aktif' if st.get('camera_active') else 'tersimpan untuk aktivasi'})")
    else:
        print(f"OK profil {policy} disimpan")
    return 0


def cmd_stop() -> int:
    st = read_state()
    if not st or st.get("status") != "running":
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        print("HD tidak aktif.")
        return 0
    pid = int(st.get("pid") or 0)
    if not _pid_is_hd(pid):
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        print("HD tidak aktif.")
        return 0
    try:
        send_action("shutdown")
    except OSError as exc:
        print(f"Gagal menutup kamera virtual: {exc}")
        return 1
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if not _pid_is_hd(pid):
            try:
                STATE_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            print("OK kamera virtual berhenti")
            return 0
        time.sleep(0.15)
    print("HD belum berhenti. Coba lagi atau periksa hd.log.")
    return 1


def cmd_camera_action(action: str) -> int:
    st = active_state()
    if not st:
        print("Kamera virtual belum siap. Jalankan start dulu.")
        return 1
    try:
        request_id = send_action(action)
    except OSError as exc:
        print(f"Gagal mengirim perintah kamera: {exc}")
        return 1
    expected = action == "activate"
    deadline = time.time() + (18 if expected else 8)
    while time.time() < deadline:
        current = active_state()
        if not current:
            break
        if current.get("action_id") == request_id and bool(current.get("camera_active")) == expected:
            print("OK kamera aktif" if expected else "OK slate idle; virtual camera tetap tersambung")
            return 0
        if current.get("action_id") == request_id and expected and current.get("error"):
            print(f"Aktivasi gagal: {current['error']}")
            return 1
        time.sleep(0.1)
    print("Perintah kamera timeout; periksa hd.log.")
    return 1


def cmd_status(as_json: bool = False) -> int:
    st = active_state()
    if as_json:
        print(json.dumps(st or {"status": "inactive"}))
        return 0
    if not st:
        print("Kamera virtual tidak berjalan.")
        return 0
    if not st.get("camera_active"):
        print("Siaga | virtual camera tersambung | webcam fisik tertutup")
        print(f"pid {st.get('pid')} | sink {st.get('sink')}")
        return 0
    print(
        "Aktif | profil {} | {} | target {} fps | {:.1f} fps terukur (dibulatkan {}) | luma {}".format(
            st.get("mode"), st.get("label"), st.get("target_fps"),
            float(st.get("measured_fps") or 0),
            st.get("display_fps", rounded_fps(float(st.get("measured_fps") or 0))),
            st.get("luma"),
        )
    )
    print(f"pid {st.get('pid')} | sink {st.get('sink')} | kamera {st.get('device')}")
    return 0


def cmd_check() -> int:
    rc = 0
    lb = find_loopback()
    if lb:
        label = _loopback_name(lb)
        print(f"OK loopback: {lb} ({label or 'tanpa label'})")
        if LOOPBACK_LABEL.lower() not in (label or "").lower():
            print(
                "Catatan: label loopback belum 'Advan WorkPlus Camera'. Jalankan sekali "
                "(butuh sudo) agar aplikasi video call menampilkan nama tersebut:"
            )
            print("  sudo ~/.local/share/advan-workplus-camera/setup-loopback.sh")
    else:
        print("BELUM ADA loopback.")
        print(loopback_missing_message())
        rc = 1
    try:
        cam = camera_controls.find_camera()
        print(f"OK kamera: {cam}")
    except camera_controls.CameraError as exc:
        print(f"KAMERA: {exc}")
        rc = 1
    for tool in ("ffmpeg", "v4l2-ctl"):
        import shutil
        path = shutil.which(tool)
        print(f"{'OK' if path else 'HILANG'} {tool}: {path or '-'}")
        if not path:
            rc = 1
    return rc


def cmd_run(policy: str, sink: Optional[str], duration: Optional[float]) -> int:
    if sink:
        sink_spec = sink
    else:
        devnode = find_loopback()
        sink_spec = _sink_default(devnode)
    camera = None if sink_spec.startswith("v4l2:") and duration is None else camera_controls.find_camera()
    session = HDSession(camera, sink_spec, policy, duration, LUMA_SCALE)

    def _handle_signal(signum, frame):
        session.stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    try:
        return session.run()
    except AlreadyRunning as exc:
        print(str(exc))
        return 1
    except (HDError, camera_controls.CameraError, camera_controls.BusyError) as exc:
        print(f"Gagal | {exc}")
        return 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="advan-workplus-camera",
        description="Backend kamera virtual Advan WorkPlus Camera (auto good light 25 ↔ low light 15)",
    )
    sub = parser.add_subparsers(dest="command")
    p_start = sub.add_parser("start", help="mulai kamera virtual di latar belakang")
    p_start.add_argument("--mode", choices=camera_controls.HD_POLICIES, default=None,
                         help="auto (default tersimpan) | 25/15 utama | 24/16 khusus uji")
    p_start.add_argument("--sink", help=argparse.SUPPRESS)  # testing only

    sub.add_parser("activate", help="buka webcam fisik dan kirim stream ke kamera virtual")
    sub.add_parser("deactivate", help="tutup webcam fisik; kamera virtual tetap menampilkan slate")

    p_run = sub.add_parser("run", help="jalankan kamera virtual di foreground")
    p_run.add_argument("--mode", choices=camera_controls.HD_POLICIES, default="auto")
    p_run.add_argument("--sink", help="test sink: file:/path.mkv atau null (default: loopback)")
    p_run.add_argument("--duration", type=float, default=None, help="berhenti otomatis setelah N detik (uji)")
    p_mode = sub.add_parser("mode", help="ganti profil kamera virtual (live bila sedang aktif)")
    p_mode.add_argument("policy", choices=camera_controls.HD_POLICIES)
    sub.add_parser("stop", help="hentikan kamera virtual dan pulihkan kamera asli")
    p_status = sub.add_parser("status", help="status kamera virtual")
    p_status.add_argument("--json", action="store_true")
    sub.add_parser("check", help="periksa loopback, kamera, dan ffmpeg")
    args = parser.parse_args(argv)

    if args.command == "start":
        return cmd_start(args.mode, args.sink)
    if args.command == "activate":
        return cmd_camera_action("activate")
    if args.command == "deactivate":
        return cmd_camera_action("deactivate")
    if args.command == "run":
        return cmd_run(args.mode, args.sink, args.duration)
    if args.command == "mode":
        return cmd_mode(args.policy)
    if args.command == "stop":
        return cmd_stop()
    if args.command == "status":
        return cmd_status(args.json)
    if args.command == "check":
        return cmd_check()
    parser.print_help()
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
