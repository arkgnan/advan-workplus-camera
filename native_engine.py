"""Control the native camera engine (native/awc_engine.c) from Python."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
START_TIMEOUT = 3.0
LOOKS = {"hd25": "bright", "hd24": "bright", "hd15": "dim", "hd10": "dim", "off": "off"}


class EngineError(RuntimeError):
    """Engine is missing or did not start."""


def find_engine() -> Optional[Path]:
    """Installed binary first, then a checkout build. None = use FFmpeg."""
    if os.environ.get("ADVPW_CAMERA_ENGINE") == "ffmpeg":
        return None
    for path in (HERE / "awc-engine", HERE / "native" / "awc-engine"):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


class NativeEngine:
    """One long-running engine process that owns the loopback device.

    Per-frame statistics go to `samples` as (time, luma, banding, motion), the
    same tuple the FFmpeg path produces.
    """

    def __init__(self, binary: Path, device: str, slate: Path, samples: "queue.Queue"):
        self.samples = samples
        self.noise: Optional[float] = None
        self.visible: Optional[float] = None
        self._error: Optional[str] = None
        self._started = False
        self._ready = threading.Event()  # set on "ready" and also when the process ends
        self.proc = subprocess.Popen(
            [str(binary), "serve", device, str(slate)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1,
        )
        self._reader = threading.Thread(target=self._read, daemon=True, name="awc-engine")
        self._reader.start()
        self._ready.wait(START_TIMEOUT)
        if not self._started:
            error = self._error or "tidak merespons"
            self.stop()
            raise EngineError(f"Engine native gagal mulai: {error}")

    def _read(self) -> None:
        for line in self.proc.stdout:
            kind, _, rest = line.strip().partition(" ")
            if kind == "stat":
                try:
                    ts, luma, banding, motion, noise, _lift, visible = map(float, rest.split())
                except ValueError:
                    continue
                self.noise = noise
                self.visible = visible
                self.samples.put((ts, luma, banding, motion))
            elif kind == "ready":
                self._started = True
                self._ready.set()
            elif kind == "error":
                self._error = rest
        self._ready.set()

    def _send(self, command: str) -> None:
        try:
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise EngineError(f"Engine native berhenti: {exc}") from exc

    def take_error(self) -> Optional[str]:
        """Return the last camera error once."""
        error, self._error = self._error, None
        return error

    def open(self, camera: str, mode: str) -> None:
        self._error = None
        self.visible = None
        self._send(f"open {camera} {LOOKS[mode]}")

    def set_mode(self, mode: str) -> None:
        self._send(f"look {LOOKS[mode]}")

    def close(self) -> None:
        self._send("close")

    def stop(self) -> None:
        try:
            self.proc.stdin.close()  # end of stdin = quit
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._reader.join(timeout=1)
        self.proc.stdout.close()
