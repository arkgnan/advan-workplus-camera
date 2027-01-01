"""Linux V4L2 device and profile operations for Advan WorkPlus Camera."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

APP_NAME = "advan-workplus-camera"
VID = "0c45"
PID = "6366"
CAPTURE_SIZE = "1280x720"

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / APP_NAME
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser() / APP_NAME
PROFILE_FILE = CONFIG_DIR / "profile"
HD_POLICY_FILE = CONFIG_DIR / "hd-policy"
HD_REQUEST_FILE = CACHE_DIR / "hd-request.json"

HD_POLICIES = ("auto", "25", "24", "15", "10", "off")
HD_PRIMARY = {"bright": "hd25", "dim": "hd15"}
HD_FALLBACK = {"bright": "hd24", "dim": "hd10"}


class CameraError(RuntimeError):
    """Camera missing or V4L2 operation failed."""


class BusyError(CameraError):
    """Another process currently owns the camera."""


@dataclass(frozen=True)
class CameraProfile:
    name: str
    exposure_time: int
    gain: int
    brightness: int
    contrast: int
    gamma: int
    saturation: int = 128
    hue: int = 0
    sharpness: int = 3
    backlight: int = 1
    white_balance_auto: bool = True
    power_line_frequency: int = 1


# Only camera-local restore and virtual-stream modes live here.
PROFILE_BY_NAME = {
    "natural": CameraProfile("natural", 1250, 0, 48, 40, 120),
    "default": CameraProfile("default", 157, 0, 0, 32, 100, saturation=50),
}
HD_PROFILES = {
    "hd25": CameraProfile("hd25", 400, 8, 32, 40, 120),
    "hd24": CameraProfile("hd24", 417, 8, 32, 40, 120),
    "hd15": CameraProfile("hd15", 667, 6, 48, 40, 120, saturation=112),
    "hd10": CameraProfile("hd10", 1000, 6, 48, 40, 120, saturation=112),
}

_CONTROL_FIELDS = (
    ("gain", "gain"),
    ("brightness", "brightness"),
    ("contrast", "contrast"),
    ("gamma", "gamma"),
    ("saturation", "saturation"),
    ("hue", "hue"),
    ("sharpness", "sharpness"),
    ("backlight_compensation", "backlight"),
    ("power_line_frequency", "power_line_frequency"),
)


def _run(args: list[str]) -> str:
    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=10)
    except FileNotFoundError as exc:
        raise CameraError("v4l2-ctl tidak ditemukan; pasang paket v4l-utils.") from exc
    except subprocess.TimeoutExpired as exc:
        raise BusyError("Kamera tidak merespons; tutup aplikasi kamera lain lalu coba lagi.") from exc
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout or str(exc)).strip()
        if "busy" in message.lower() or "resource temporarily unavailable" in message.lower():
            raise BusyError(message) from exc
        raise CameraError(message) from exc
    return result.stdout


def _is_target(node: Path) -> bool:
    target = (Path("/sys/class/video4linux") / node.name / "device").resolve()
    for parent in (target, *target.parents):
        try:
            vendor = (parent / "idVendor").read_text().strip().lower()
            product = (parent / "idProduct").read_text().strip().lower()
        except OSError:
            continue
        if vendor == VID and product == PID:
            return True
    return False


def find_camera(override: Optional[str] = None) -> str:
    if override:
        node = Path(override)
        if not node.exists():
            raise CameraError(f"Perangkat kamera tidak ada: {override}")
        _run(["v4l2-ctl", "--device", str(node), "--all"])
        return str(node)
    root = Path("/sys/class/video4linux")
    if root.exists():
        for entry in sorted(root.glob("video*"), key=lambda p: p.name):
            node = Path("/dev") / entry.name
            if node.exists() and _is_target(node):
                try:
                    info = _run(["v4l2-ctl", "--device", str(node), "--all"])
                except CameraError:
                    continue
                if "Video Capture" in info:
                    return str(node)
    raise CameraError(f"Webcam Advan WorkPlus ({VID}:{PID}) tidak ditemukan.")


def profile_controls(profile: CameraProfile) -> list[tuple[str, int]]:
    controls = [("auto_exposure", 1), ("exposure_time_absolute", profile.exposure_time)]
    controls.extend((control, int(getattr(profile, field))) for control, field in _CONTROL_FIELDS)
    controls.append(("white_balance_automatic", int(profile.white_balance_auto)))
    return controls


def apply_controls(device: str, controls: list[tuple[str, int]]) -> None:
    if not controls:
        return
    spec = ",".join(f"{name}={int(value)}" for name, value in controls)
    _run(["v4l2-ctl", "--device", device, f"--set-ctrl={spec}"])


def read_controls(device: str, names: list[str]) -> dict[str, int]:
    output = _run(["v4l2-ctl", "--device", device, f"--get-ctrl={','.join(names)}"])
    values: dict[str, int] = {}
    for line in output.splitlines():
        match = re.match(r"\s*([a-zA-Z0-9_]+):\s*(-?\d+)", line)
        if match:
            values[match.group(1)] = int(match.group(2))
    return values


def apply_profile(device: str, profile: CameraProfile) -> list[str]:
    controls = profile_controls(profile)
    # Manual exposure must be enabled before setting the absolute exposure.
    apply_controls(device, controls[:1])
    apply_controls(device, controls[1:])
    actual = read_controls(device, [name for name, _ in controls])
    return [f"{name}: mau {want}, terbaca {actual.get(name, 'tidak tersedia')}"
            for name, want in controls if actual.get(name) != want]


def load_profile() -> str:
    try:
        value = PROFILE_FILE.read_text().strip()
    except OSError:
        return "natural"
    return value if value in PROFILE_BY_NAME else "natural"


def save_profile(profile: str) -> None:
    if profile not in PROFILE_BY_NAME:
        raise ValueError(f"Profil tidak dikenal: {profile}")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_FILE.write_text(profile + "\n")


def load_hd_policy(default: str = "auto") -> str:
    try:
        value = HD_POLICY_FILE.read_text().strip()
    except OSError:
        return default
    return value if value in HD_POLICIES else default


def save_hd_policy(policy: str) -> None:
    if policy not in HD_POLICIES:
        raise ValueError(f"Policy tidak dikenal: {policy}")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    HD_POLICY_FILE.write_text(policy + "\n")


def send_hd_request(policy: str) -> None:
    if policy not in HD_POLICIES:
        raise ValueError(f"Policy tidak dikenal: {policy}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    HD_REQUEST_FILE.write_text(json.dumps({"policy": policy, "id": time.time_ns()}))


def read_hd_request() -> Optional[dict]:
    try:
        value = json.loads(HD_REQUEST_FILE.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("policy") in HD_POLICIES else None


def clear_hd_request() -> None:
    HD_REQUEST_FILE.unlink(missing_ok=True)
