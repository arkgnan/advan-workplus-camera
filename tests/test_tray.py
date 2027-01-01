#!/usr/bin/env python3
"""Offscreen checks for opt-in login autostart and tray actions."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory(prefix="advan-workplus-camera-tray-test-")
os.environ["XDG_CONFIG_HOME"] = TMP.name
os.environ["XDG_CACHE_HOME"] = str(Path(TMP.name) / "cache")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QPoint, QTimer  # noqa: E402

loader = importlib.machinery.SourceFileLoader("advan_workplus_tray_test", str(ROOT / "advan_workplus_tray.py"))
spec = importlib.util.spec_from_loader(loader.name, loader)
tray_module = importlib.util.module_from_spec(spec)
loader.exec_module(tray_module)


class TraySettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tray_module.AUTOSTART_FILE.unlink(missing_ok=True)
        self.auto_start_patch = patch.object(tray_module.Tray, "start_hd")
        self.auto_start_patch.start()
        self.tray = tray_module.Tray(self.app)

    def tearDown(self):
        self.tray.start_timer.stop()
        self.tray.poll_timer.stop()
        self.tray.tray.hide()
        self.auto_start_patch.stop()

    def test_autostart_checkbox_defaults_off_and_persists(self):
        self.assertFalse(self.tray.autostart_action.isChecked())
        self.tray.autostart_action.setChecked(True)
        self.assertTrue(tray_module.AUTOSTART_FILE.is_file())
        self.assertIn("advan-workplus-camera", tray_module.AUTOSTART_FILE.read_text())
        self.tray.autostart_action.setChecked(False)
        self.assertFalse(tray_module.AUTOSTART_FILE.exists())

    def test_auto_label_shows_detected_light_lane_without_auto_prefix(self):
        self.assertEqual(tray_module.header_policy_label("auto", "bright"), "Good light")
        self.assertEqual(tray_module.header_policy_label("auto", "dim"), "Low light")
        self.assertEqual(tray_module.policy_label("auto", "bright"), "Auto (Good light)")
        self.assertEqual(tray_module.policy_label("auto", "dim"), "Auto (Low light)")

    def test_preview_matches_unmirrored_virtual_camera(self):
        self.assertEqual(tray_module.PREVIEW_FILTER, "hflip,scale=640:360")

    def test_tray_icon_marks_virtual_camera_active(self):
        original = self.app.palette()
        dark_palette = QPalette(original)
        dark_palette.setColor(QPalette.ColorRole.Window, QColor(32, 32, 32))
        self.app.setPalette(dark_palette)
        idle_dark = tray_module.make_icon(False).pixmap(64, 64).toImage()
        active = tray_module.make_icon(True).pixmap(64, 64).toImage()
        light_palette = QPalette(original)
        light_palette.setColor(QPalette.ColorRole.Window, QColor(245, 245, 245))
        self.app.setPalette(light_palette)
        idle_light = tray_module.make_icon(False).pixmap(64, 64).toImage()
        self.app.setPalette(original)
        red_pixels = lambda image: sum(
            image.pixelColor(x, y).red() > 150 and image.pixelColor(x, y).green() < 80
            for y in range(64) for x in range(64)
        )
        self.assertGreater(red_pixels(active), 200)
        self.assertEqual(red_pixels(idle_dark), 0)
        self.assertEqual(red_pixels(idle_light), 0)
        self.assertGreater(idle_dark.pixelColor(52, 50).red(), 240)
        self.assertLess(idle_light.pixelColor(52, 50).red(), 100)
        for image in (idle_dark, idle_light, active):
            light_pixels = sum(
                image.pixelColor(x, y).red() > 210
                and image.pixelColor(x, y).green() > 210
                and image.pixelColor(x, y).alpha() > 0
                for y in range(64) for x in range(64)
            )
            self.assertGreater(light_pixels, 100)

    def test_login_tray_starts_idle_virtual_camera_without_activation(self):
        with patch.object(tray_module, "hd_active_state", return_value=None):
            tray = tray_module.Tray(self.app)
        try:
            self.assertTrue(tray.start_timer.isActive())
            self.assertFalse(tray.hd_active)
        finally:
            tray.start_timer.stop()
            tray.poll_timer.stop()
            tray.tray.hide()

    def test_header_contains_brand_profile_and_fps_without_duplicate_status(self):
        self.tray.hd_active = True
        self.tray.hd_state = {
            "mode": "25", "target_fps": 25, "measured_fps": 24.9,
            "display_fps": 25,
        }
        self.tray.update_ui()
        self.assertEqual(
            self.tray.header.text(),
            "Advan WorkPlus Camera — Aktif · Good light · 24.9 fps",
        )
        self.tray.menu.popup(QPoint(0, 0))
        self.app.processEvents()
        self.assertTrue(self.tray.toggle_action.isVisible())
        self.assertEqual(self.tray.toggle_action.text(), "Nonaktifkan webcam")
        self.tray.menu.close()
        self.assertEqual(self.tray.off_action.text(), "Tanpa tweak")
        self.assertIs(self.tray.mode_menu.actions()[0], self.tray.off_action)

    def test_stopped_header_is_concise(self):
        self.tray.hd_active = False
        self.tray.hd_starting = False
        self.tray.session_ready = False
        self.tray.update_ui()
        self.assertEqual(self.tray.header.text(), "Advan WorkPlus Camera — Berhenti")

    def test_idle_session_header_shows_virtual_camera_ready(self):
        self.tray.hd_active = False
        self.tray.hd_starting = False
        self.tray.session_ready = True
        self.tray.update_ui()
        self.assertEqual(
            self.tray.header.text(), "Advan WorkPlus Camera — Siaga · webcam tertutup"
        )

    def test_active_toggle_deactivates_webcam_without_stopping_session(self):
        self.tray.hd_active = True
        self.tray.hd_state = {"mode": "auto"}
        with patch.object(self.tray, "_start_worker") as worker:
            self.tray.toggle_hd()
        self.assertEqual(worker.call_args.args[0][-1], "deactivate")
        self.assertEqual(worker.call_args.args[2], "hd_deactivate")

    def test_inactive_toggle_starts_virtual_camera(self):
        self.tray.hd_active = False
        self.tray.session_ready = True
        with patch.object(tray_module, "hd_active_state", return_value=None), \
             patch.object(self.tray, "_start_worker") as worker:
            self.tray.toggle_hd()
        self.assertEqual(worker.call_args.args[0][-1], "activate")
        self.assertEqual(worker.call_args.args[2], "hd_activate")

    def test_profile_actions_are_exclusive_and_selected_auto_cannot_uncheck(self):
        self.assertTrue(self.tray.profile_group.isExclusive())
        self.tray.hd_active = True
        self.tray.hd_state = {"mode": "auto", "lane": "bright", "target_fps": 25}
        auto = self.tray.mode_actions["auto"]
        good = self.tray.mode_actions["25"]
        auto.setChecked(True)
        auto.trigger()
        self.assertTrue(auto.isChecked())
        self.assertFalse(good.isChecked())

    def test_unchecking_no_tweak_switches_back_to_auto(self):
        self.tray.hd_active = True
        self.tray.hd_state = {"mode": "auto"}
        self.tray.off_action.setEnabled(True)
        with patch.object(self.tray, "_start_worker") as start_worker:
            self.tray.off_action.trigger()
            self.assertEqual(start_worker.call_args.args[1:3], ("off", "hd_mode"))
            self.tray.hd_state = {"mode": "off"}
            self.tray.update_ui()
            self.tray.off_action.trigger()
        self.assertEqual(start_worker.call_args.args[1:3], ("auto", "hd_mode"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
