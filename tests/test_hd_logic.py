#!/usr/bin/env python3
"""Unit tests for the single-app virtual camera controller (no camera)."""
import importlib.machinery
import importlib.util
import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
spec = importlib.util.spec_from_loader(
    "kjhd", importlib.machinery.SourceFileLoader("kjhd", str(HERE.parent / "advan_workplus_backend.py"))
)
kjhd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kjhd)


def feed(ctrl, start, end, luma, step=0.1):
    t = start
    switches = []
    while t < end:
        ctrl.add(t, luma)
        new = ctrl.evaluate(t)
        if new:
            switches.append((t, new))
        t += step
    return switches, t


class ControllerTests(unittest.TestCase):
    TH = {"dim_enter": 122, "dim_exit": 136}

    def test_initial_modes_and_primary_pairs(self):
        self.assertEqual(kjhd.BRIGHT_MODES, ("hd25", "hd24"))
        self.assertEqual(kjhd.DIM_MODES, ("hd15", "hd10"))
        self.assertEqual(kjhd.initial_mode_for("auto"), "hd25")
        self.assertEqual(kjhd.initial_mode_for("25"), "hd25")
        self.assertEqual(kjhd.initial_mode_for("24"), "hd24")
        self.assertEqual(kjhd.initial_mode_for("15"), "hd15")
        self.assertEqual(kjhd.initial_mode_for("10"), "hd10")
        self.assertEqual(kjhd.ALTERNATE["hd25"], "hd24")
        self.assertEqual(kjhd.ALTERNATE["hd24"], "hd25")
        self.assertEqual(kjhd.ALTERNATE["hd15"], "hd10")
        self.assertEqual(kjhd.ALTERNATE["hd10"], "hd15")

    def test_dim_filter_lifts_midtones_with_highlight_weighting(self):
        dim_filter = kjhd.filter_for_mode("hd15")
        self.assertIn("gamma=1.55:gamma_weight=0.85", dim_filter)
        self.assertEqual(kjhd.filter_for_mode("hd10"), dim_filter)
        self.assertIn("gamma=1.45:gamma_weight=0.85", kjhd.filter_for_mode("hd25"))

    def test_denoise_and_red_midtones_scale_with_light_lane(self):
        bright = kjhd.filter_for_mode("hd25")
        dim = kjhd.filter_for_mode("hd15")
        self.assertIn("hqdn3d=2.4:2.8:3.2:3.6", bright)
        self.assertIn("hqdn3d=2.8:3.8:4.0:5.0", dim)
        self.assertIn("colorbalance=rm=-0.12:bm=0.015:pl=1", bright)
        self.assertIn("colorbalance=rm=-0.20:bm=0.015:pl=1", dim)

    def test_measured_pair_indices_separate_room_lanes(self):
        bright = [kjhd.light_index(x, "hd25") for x in (81.2, 98.9, 131.1)]
        dim = [kjhd.light_index(x, "hd15") for x in (120.6, 143.2, 178.6)]
        self.assertAlmostEqual(kjhd.THRESHOLDS["dark"], kjhd.THRESHOLDS["dim_enter"] * 0.85)
        self.assertLess(max(bright[:2]), kjhd.THRESHOLDS["dim_enter"])
        self.assertGreater(bright[2], kjhd.THRESHOLDS["dim_enter"])
        self.assertLess(max(dim[:2]), kjhd.THRESHOLDS["dim_exit"])
        self.assertGreater(dim[2], kjhd.THRESHOLDS["dim_exit"])

    def test_measured_rooms_choose_requested_fps(self):
        cases = (("hd25", "hd25", 81.2, 1.28, ["hd15"]),
                 ("hd25", "hd25", 98.9, 1.26, ["hd15"]),
                 ("hd25", "hd25", 131.1, 1.17, []),
                 ("hd15", "hd15", 143.2, 1.04, []),
                 ("hd15", "hd15", 178.6, 1.32, ["hd25"]))
        for start, mode, luma, noise, expected in cases:
            c = kjhd.ModeController("auto", start)
            c.noise = noise
            switches, _ = feed(c, 0.0, 8.0, kjhd.light_index(luma, mode))
            self.assertEqual([m for _, m in switches], expected, (start, luma))

    def test_task15_measured_lanes_and_noise_limit(self):
        self.assertEqual(kjhd.BLACK_LEVEL, {"bright": 0.073468, "dim": 0.138385})
        self.assertEqual(kjhd.RESPONSE, {"bright": 1.0, "dim": 1.3147})
        self.assertEqual(kjhd.REF_CURVE["dim"][1], 1.55)
        self.assertEqual(kjhd.ModeController.NOISE_LIMIT, 1.17)
        indices = [kjhd.light_index(x, mode) for mode, x in (
            ("hd25", 81.2), ("hd25", 98.9), ("hd25", 131.1),
            ("hd15", 120.6), ("hd15", 143.2), ("hd15", 178.6))]
        for actual, expected in zip(indices, (3.441, 6.67, 15.751, 3.65, 6.87, 14.35)):
            self.assertAlmostEqual(actual, expected, places=2)

    def test_flipping_widens_the_gap_then_recovers(self):
        c = kjhd.ModeController("auto", "hd15")
        normal = c.exit_level(0.0)
        c.flips.extend((1.0, 5.0))
        self.assertEqual(c.exit_level(6.0), normal)
        c.flips.extend((9.0, 13.0))
        self.assertGreater(c.exit_level(14.0), normal * 1.1)
        self.assertEqual(c.exit_level(500.0), normal)

    def test_noise_decides_only_in_the_grey_zone(self):
        for light, noise, dim in ((9.0, 0.0, True), (11.5, 1.0, False),
                                  (11.5, 9.0, True), (12.8, 9.0, True),
                                  (14.0, 99.0, False)):
            c = kjhd.ModeController("auto", "hd25", {"dark": 10.5, "dim_enter": 12.2, "dim_exit": 13.0})
            c.noise = noise
            switches, _ = feed(c, 0.0, 6.0, light)
            self.assertEqual(bool(switches), dim, (light, noise))

    def test_low_noise_never_returns_to_25_by_itself(self):
        c = kjhd.ModeController("auto", "hd15")
        c.noise = 0.0
        switches, _ = feed(c, 0.0, 6.0, 2.5)
        self.assertEqual(switches, [])

    def test_daemon_detection_accepts_only_unified_entrypoint(self):
        with patch.object(kjhd, "_pid_cmdline", return_value="python3 /opt/advan-workplus-camera run --mode auto"):
            self.assertTrue(kjhd._pid_is_hd(os.getpid()))
        with patch.object(kjhd, "_pid_cmdline", return_value="python3 /old/kamera-jernih-hd run"):
            self.assertFalse(kjhd._pid_is_hd(os.getpid()))

    def test_bright_room_stays_25(self):
        c = kjhd.ModeController("auto", "hd25", self.TH)
        switches, _ = feed(c, 0.0, 6.0, 170.0)
        self.assertEqual(switches, [])
        self.assertEqual(c.current, "hd25")

    def test_dim_room_switches_to_15_and_stays(self):
        c = kjhd.ModeController("auto", "hd25", self.TH)
        switches, _ = feed(c, 0.0, 10.0, 90.0)
        self.assertEqual([m for _, m in switches], ["hd15"])
        self.assertEqual(c.current, "hd15")

    def test_hysteresis_blocks_oscillation(self):
        c = kjhd.ModeController("auto", "hd25", self.TH)
        s1, t = feed(c, 0.0, 6.0, 90.0)
        self.assertEqual([m for _, m in s1], ["hd15"])
        s2, _ = feed(c, t, t + 10.0, 120.0)   # between 112 and 140: stay dim
        self.assertEqual(s2, [])
        self.assertEqual(c.current, "hd15")
        s3, _ = feed(c, t + 10.0, t + 20.0, 200.0)
        self.assertEqual([m for _, m in s3], ["hd25"])
        self.assertEqual(c.current, "hd25")

    def test_fixed_policies_never_switch_by_luma(self):
        cases = (("25", "hd25", 10.0), ("24", "hd24", 10.0),
                  ("15", "hd15", 250.0), ("10", "hd10", 250.0))
        for policy, mode, luma in cases:
            c = kjhd.ModeController(policy, mode, self.TH)
            switches, _ = feed(c, 0.0, 6.0, luma)
            self.assertEqual(switches, [])
            self.assertEqual(c.current, mode)

    def test_short_blip_ignored(self):
        c = kjhd.ModeController("auto", "hd25", self.TH)
        feed(c, 0.0, 2.0, 170.0)
        feed(c, 2.0, 3.0, 50.0)
        switches, _ = feed(c, 3.0, 6.0, 170.0)
        self.assertEqual(switches, [])
        self.assertEqual(c.current, "hd25")

    def test_fallback_uses_rounding_target(self):
        # User-visible rounding: 14.9 == 15, 24.8 == 25, 23.89 == 24.
        for mode, fps in (("hd25", 24.9), ("hd25", 24.8), ("hd24", 23.89),
                           ("hd15", 14.9), ("hd10", 9.95)):
            self.assertIsNone(kjhd.fallback_reason(mode, fps, 6.0, False), (mode, fps))
        self.assertIsNone(kjhd.fallback_reason("hd25", 24.5, 6.0, False))
        self.assertIsNotNone(kjhd.fallback_reason("hd25", 24.49, 6.0, False))
        self.assertIsNone(kjhd.fallback_reason("hd24", 23.5, 6.0, False))
        self.assertIsNotNone(kjhd.fallback_reason("hd24", 23.49, 6.0, False))
        self.assertIsNone(kjhd.fallback_reason("hd15", 14.5, 6.0, False))
        self.assertIsNotNone(kjhd.fallback_reason("hd15", 14.49, 6.0, False))
        self.assertIsNotNone(kjhd.fallback_reason("hd10", 9.49, 6.0, False))

    def test_fallback_predicate_guards_and_metrics(self):
        self.assertIsNone(kjhd.fallback_reason("hd25", 18.0, 2.0, False))   # too early
        self.assertIsNone(kjhd.fallback_reason("hd25", 18.0, 6.0, True))    # tried
        self.assertIsNone(kjhd.fallback_reason("hd25", 0.0, 6.0, False))
        r = kjhd.fallback_reason("hd25", 18.0, 6.0, False)
        self.assertIn("18", r)
        self.assertIn("25", r)
        # jitter and luma flicker are automatic fallback triggers
        self.assertIsNone(kjhd.fallback_reason("hd25", 24.9, 6.0, False, jitter=0.1, flicker=0.2))
        self.assertIn("jitter", kjhd.fallback_reason("hd25", 24.9, 6.0, False, jitter=0.5))
        self.assertIn("luma", kjhd.fallback_reason("hd25", 24.9, 6.0, False, flicker=8.0))
        # hidden testing override forces the fallback even when rounding would pass
        self.assertIsNotNone(kjhd.fallback_reason("hd25", 24.9, 6.0, False, min_fps=26))
        self.assertIsNotNone(kjhd.fallback_reason("hd15", 14.9, 6.0, False, min_fps=16))

    def test_jitter_and_flicker_helpers(self):
        steady = [(i * 0.04, 100.0) for i in range(20)]
        self.assertLess(kjhd.cadence_jitter(steady), 0.01)
        self.assertEqual(kjhd.luma_flicker(steady), 0.0)
        irregular = [(0.0, 100.0), (0.02, 100.0), (0.10, 100.0), (0.12, 100.0),
                     (0.22, 100.0), (0.24, 100.0)]
        self.assertGreater(kjhd.cadence_jitter(irregular), 0.35)
        flicker = [(i * 0.04, 100.0 + (20 if i % 2 else -20)) for i in range(20)]
        self.assertGreater(kjhd.luma_flicker(flicker), 4.0)

    def test_row_banding_detects_horizontal_stripes_not_smooth_gradient(self):
        flat = bytes([100] * (64 * 36))
        gradient = bytes(min(255, y * 5) for y in range(36) for _ in range(64))
        stripes = bytes((110 if y % 2 else 90) for y in range(36) for _ in range(64))
        self.assertLess(kjhd.row_banding(flat), 0.01)
        self.assertLess(kjhd.row_banding(gradient), 1.0)
        self.assertGreater(kjhd.row_banding(stripes), 5.0)

    def test_center_luma_ignores_bright_edges(self):
        frame = bytes(20 if 16 <= x < 48 else 240 for _y in range(36) for x in range(64))
        self.assertLess(kjhd.center_luma(frame), 21.0)

    def test_idle_slate_is_black_yuyv_with_crossed_glyph(self):
        frame = kjhd.idle_slate(64, 36)
        self.assertEqual(len(frame), 64 * 36 * 2)
        self.assertEqual(frame[1], 128)
        self.assertEqual(frame[3], 128)
        self.assertEqual(min(frame[0::2]), 16)
        self.assertGreater(max(frame[0::2]), 16)

    def test_persistent_writer_and_camera_capture_are_separate_pipelines(self):
        writer = kjhd.build_loopback_writer_cmd("/dev/video10")
        capture = kjhd.build_capture_cmd("/dev/video0", "hd25")
        self.assertEqual(writer[writer.index("-f", writer.index("-i") + 2) + 1], "v4l2")
        self.assertEqual(writer[-1], "/dev/video10")
        self.assertIn("pipe:0", writer)
        self.assertIn("pipe:1", capture)
        self.assertNotIn("/dev/video10", capture)
        self.assertIn("hqdn3d=2.4:2.8:3.2:3.6", capture[capture.index("-vf") + 1])

    def test_idle_daemon_start_does_not_probe_physical_camera(self):
        with patch.object(kjhd, "find_loopback", return_value="/dev/video10"), \
             patch.object(kjhd.camera_controls, "find_camera") as find_camera, \
             patch.object(kjhd, "HDSession") as session:
            session.return_value.run.return_value = 0
            self.assertEqual(kjhd.cmd_run("25", None, None), 0)
        find_camera.assert_not_called()
        session.assert_called_once_with(None, "v4l2:/dev/video10", "25", None, kjhd.LUMA_SCALE)

    def test_off_builds_unfiltered_virtual_stream(self):
        passthrough = kjhd.build_ffmpeg_cmd("/dev/video0", "v4l2:/dev/video10", "off")
        filtered = kjhd.build_ffmpeg_cmd("/dev/video0", "v4l2:/dev/video10", "hd25")
        low_light = kjhd.build_ffmpeg_cmd("/dev/video0", "v4l2:/dev/video10", "hd15")
        graph = passthrough[passthrough.index("-filter_complex") + 1]
        self.assertNotIn("removegrain", graph)
        self.assertIn("removegrain", filtered[filtered.index("-filter_complex") + 1])
        self.assertIn("colorbalance=rm=-0.20:bm=0.015:pl=1", low_light[low_light.index("-filter_complex") + 1])
        self.assertIn("eq=contrast=1.08:saturation=0.95:gamma=1.55", low_light[low_light.index("-filter_complex") + 1])
        self.assertIn("eq=contrast=1.03:saturation=0.98:gamma=1.45", filtered[filtered.index("-filter_complex") + 1])
        self.assertIn("hqdn3d=2.8:3.8:4.0:5.0", low_light[low_light.index("-filter_complex") + 1])
        self.assertIn("unsharp=5:5:0.45:5:5:0", low_light[low_light.index("-filter_complex") + 1])
        self.assertIn("unsharp=5:5:0.3:5:5:0", filtered[filtered.index("-filter_complex") + 1])
        self.assertIn("colorbalance=rm=-0.12:bm=0.015:pl=1", filtered[filtered.index("-filter_complex") + 1])

    def test_bright_fallback_target_and_lane_memory(self):
        c = kjhd.ModeController("auto", "hd25", self.TH)
        result = c.fallback_candidate(18.0, 6.0)
        self.assertEqual(result[0], "hd24")
        self.assertIn("fps", result[1])
        c.mark_fallback(result[0])
        self.assertEqual(c.bright_mode, "hd24")
        self.assertTrue(c.fallback_tried["bright"])
        # Once tried, this lane never flips again automatically.
        c.current = "hd24"
        self.assertIsNone(c.fallback_candidate(18.0, 6.0))
        # Dim switch uses the primary dim mode, not the bright fallback.
        switches, t = feed(c, 0.0, 6.0, 90.0)
        self.assertEqual([m for _, m in switches], ["hd15"])
        # Dim fallback -> hd10, remembered for the next dim period.
        self.assertEqual(c.fallback_candidate(10.0, 6.0)[0], "hd10")
        c.mark_fallback("hd10")
        c.current = "hd10"
        self.assertEqual(c.dim_mode, "hd10")
        # Back to bright: returns to hd24 because bright fell back earlier.
        switches, _ = feed(c, t, t + 10.0, 200.0)
        self.assertEqual([m for _, m in switches], ["hd24"])

    def test_dim_fallback_target(self):
        c = kjhd.ModeController("auto", "hd15", self.TH)
        self.assertEqual(c.fallback_candidate(10.0, 6.0)[0], "hd10")
        c.mark_fallback("hd10")
        self.assertEqual(c.dim_mode, "hd10")

    def test_low_light_falls_back_to_ten_fps(self):
        c = kjhd.ModeController("auto", "hd15", self.TH)
        self.assertEqual(c.fallback_candidate(14.0, 6.0)[0], "hd10")
        self.assertIsNone(c.fallback_candidate(15.0, 6.0))
        self.assertEqual(kjhd.TARGET_FPS["hd10"], 10)
        self.assertEqual(c.set_policy("10"), "hd10")

    def test_fixed_policy_falls_back_within_lane(self):
        c = kjhd.ModeController("24", "hd24", self.TH)
        self.assertEqual(c.fallback_candidate(18.0, 6.0)[0], "hd25")
        c.mark_fallback("hd25")
        c.current = "hd25"
        switches, _ = feed(c, 0.0, 6.0, 10.0)
        self.assertEqual(switches, [])
        c2 = kjhd.ModeController("15", "hd15", self.TH)
        self.assertEqual(c2.fallback_candidate(10.0, 6.0)[0], "hd10")

    def test_set_policy_live(self):
        c = kjhd.ModeController("auto", "hd15", self.TH)
        self.assertEqual(c.set_policy("25"), "hd25")  # good light targets primary
        self.assertEqual(c.set_policy("auto"), "hd15")  # auto keeps current lane
        self.assertEqual(c.set_policy("15"), "hd15")
        self.assertEqual(c.set_policy("24"), "hd24")
        self.assertEqual(c.set_policy("10"), "hd10")
        self.assertEqual(c.policy, "10")
        self.assertEqual(c.set_policy("off"), "off")
        self.assertEqual(c.set_policy("auto"), "hd15")
        self.assertEqual(c.policy, "auto")
        # auto from a forced fallback returns to that lane's primary mode
        c_fb = kjhd.ModeController("10", "hd10", self.TH)
        self.assertEqual(c_fb.set_policy("auto"), "hd15")
        c_fb2 = kjhd.ModeController("24", "hd24", self.TH)
        self.assertEqual(c_fb2.set_policy("auto"), "hd25")
        # fallback memory is used by the lane's manual profile
        c2 = kjhd.ModeController("auto", "hd25", self.TH)
        c2.mark_fallback("hd24")
        self.assertEqual(c2.set_policy("25"), "hd24")
        with self.assertRaises(ValueError):
            c2.set_policy("nope")


if __name__ == "__main__":
    unittest.main(verbosity=2)
