#!/usr/bin/env python3
"""Unit checks for Linux camera mode and XDG state operations."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import camera_controls as controls  # noqa: E402


class CameraModeTests(unittest.TestCase):
    def test_linux_virtual_modes_have_expected_camera_intervals(self):
        self.assertEqual(controls.HD_PRIMARY, {"bright": "hd25", "dim": "hd15"})
        self.assertEqual(controls.HD_FALLBACK, {"bright": "hd24", "dim": "hd10"})
        self.assertEqual(
            {name: profile.exposure_time for name, profile in controls.HD_PROFILES.items()},
            {"hd25": 400, "hd24": 417, "hd15": 667, "hd10": 1000},
        )
        self.assertEqual(
            {name: profile.gain for name, profile in controls.HD_PROFILES.items()},
            {"hd25": 8, "hd24": 8, "hd15": 6, "hd10": 6},
        )
        self.assertEqual(controls.HD_PROFILES["hd15"].saturation, 112)
        self.assertEqual(controls.HD_PROFILES["hd10"].saturation, 112)
        self.assertEqual(controls.HD_PROFILES["hd15"].brightness, 48)
        self.assertEqual(controls.HD_PROFILES["hd10"].brightness, 48)
        self.assertEqual(dict(controls.profile_controls(controls.HD_PROFILES["hd25"]))["auto_exposure"], 1)

    def test_profile_application_sets_then_reads_controls(self):
        profile = controls.HD_PROFILES["hd25"]
        readback = "\n".join(f"{name}: {value}" for name, value in controls.profile_controls(profile))
        with patch.object(controls, "_run", side_effect=["", "", readback]) as run:
            self.assertEqual(controls.apply_profile("/dev/video0", profile), [])
        self.assertEqual(run.call_count, 3)


class XDGStateTests(unittest.TestCase):
    def test_profile_and_policy_are_validated_and_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(controls, "PROFILE_FILE", Path(temp) / "profile"), \
                 patch.object(controls, "HD_POLICY_FILE", Path(temp) / "hd-policy"):
                self.assertEqual(controls.load_profile(), "natural")
                controls.save_profile("natural")
                self.assertEqual(controls.load_profile(), "natural")
                with self.assertRaises(ValueError):
                    controls.save_profile("balanced")
                self.assertEqual(controls.load_hd_policy(), "auto")
                controls.save_hd_policy("15")
                self.assertEqual(controls.load_hd_policy(), "15")
                with self.assertRaises(ValueError):
                    controls.save_hd_policy("invalid")

    def test_live_policy_request_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(controls, "HD_REQUEST_FILE", Path(temp) / "request.json"), \
                 patch.object(controls, "CACHE_DIR", Path(temp)):
                self.assertIsNone(controls.read_hd_request())
                controls.send_hd_request("15")
                self.assertEqual(controls.read_hd_request()["policy"], "15")
                controls.clear_hd_request()
                self.assertIsNone(controls.read_hd_request())


if __name__ == "__main__":
    unittest.main(verbosity=2)
