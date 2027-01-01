#!/usr/bin/env python3
"""End-to-end checks for the native engine using a fake V4L2 camera (no hardware)."""
import os
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import advan_workplus_backend as backend  # noqa: E402
import native_engine  # noqa: E402

NATIVE = ROOT / "native"
ENGINE = NATIVE / "awc-engine"
FAKE = NATIVE / "fake_v4l2.so"


def wait_for(condition, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


class FindEngineTests(unittest.TestCase):
    def test_environment_can_force_ffmpeg(self):
        with patch.dict(os.environ, {"ADVPW_CAMERA_ENGINE": "ffmpeg"}):
            self.assertIsNone(native_engine.find_engine())

    def test_missing_binary_means_ffmpeg(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(native_engine, "HERE", Path(temp)):
            self.assertIsNone(native_engine.find_engine())

    def test_every_mode_has_a_look(self):
        self.assertEqual(set(native_engine.LOOKS), set(backend.TARGET_FPS))


@unittest.skipUnless(ENGINE.exists() and FAKE.exists(),
                     "jalankan: make -C native all ./fake_v4l2.so")
class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        jpeg = self.dir / "frame.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=0x646464:s=1280x720",
             "-frames:v", "1", "-pix_fmt", "yuvj422p", "-c:v", "mjpeg", str(jpeg)], check=True)
        self.slate = self.dir / "slate"
        self.slate.write_bytes(backend.idle_slate())
        self.sink = self.dir / "sink"
        self.sink.touch()
        self.env = {"LD_PRELOAD": str(FAKE), "FAKE_JPEG": str(jpeg)}

    def start(self, **env):
        with patch.dict(os.environ, {**self.env, **env}):
            engine = native_engine.NativeEngine(ENGINE, str(self.sink), self.slate, queue.Queue())
        self.addCleanup(lambda: engine.proc.poll() is None and engine.stop())
        return engine

    def test_idle_sends_slate_slowly(self):
        engine = self.start()
        time.sleep(1.0)
        engine.stop()
        frames = self.sink.stat().st_size / backend.FRAME_SIZE
        self.assertTrue(4 <= frames <= 7, frames)
        self.assertEqual(engine.proc.returncode, 0)

    def test_open_streams_frames_and_stats_then_close_stops_them(self):
        engine = self.start()
        engine.open("/dev/fakecam", "hd25")
        time.sleep(1.5)
        engine.close()
        time.sleep(0.3)
        count = engine.samples.qsize()
        self.assertTrue(28 <= count <= 40, count)  # 25 fps for 1.5 s
        ts, luma, banding, _motion = engine.samples.get()
        self.assertLess(abs(ts - time.monotonic()), 5)
        self.assertTrue(110 < luma < 140, luma)
        self.assertLess(banding, 0.5)
        time.sleep(0.3)
        self.assertEqual(engine.samples.qsize(), count - 1)
        self.assertIsNone(engine.take_error())

    def test_mode_change_keeps_streaming(self):
        engine = self.start()
        engine.open("/dev/fakecam", "hd25")
        self.assertTrue(wait_for(lambda: engine.samples.qsize() > 5))
        engine.set_mode("hd15")
        before = engine.samples.qsize()
        self.assertTrue(wait_for(lambda: engine.samples.qsize() > before + 5))

    def test_unplugged_camera_reports_error_and_engine_survives(self):
        engine = self.start(FAKE_FRAMES="5")
        engine.open("/dev/fakecam", "hd25")
        self.assertTrue(wait_for(lambda: engine._error))
        self.assertIn("baca kamera", engine.take_error())
        self.assertIsNone(engine.proc.poll())

    def test_missing_camera_reports_error(self):
        engine = self.start()
        engine.open("/dev/does-not-exist", "hd25")
        self.assertTrue(wait_for(lambda: engine._error))
        self.assertIn("buka kamera", engine.take_error())

    def test_bad_loopback_raises(self):
        with self.assertRaises(native_engine.EngineError):
            native_engine.NativeEngine(ENGINE, str(self.dir / "none"), self.slate, queue.Queue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
