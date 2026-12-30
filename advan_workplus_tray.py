#!/usr/bin/env python3
"""Tray UI for Advan WorkPlus Camera on Linux."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import camera_controls  # noqa: E402

try:
    from PySide6.QtCore import QTimer, QThread, Qt, QUrl, Signal, QProcess
    from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QIcon, QImage, QPainter, QPalette, QPen, QPixmap
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMenu, QMessageBox, QSystemTrayIcon, QVBoxLayout
except Exception as exc:  # pragma: no cover - only on systems without PySide6
    print(
        "PySide6 belum terpasang. Pasang paket sistem misalnya:\n"
        "  sudo pacman -S pyside6\n"
        "Backend tetap bisa dipakai: advan-workplus-camera --help",
        file=sys.stderr,
    )
    if os.environ.get("ADVPW_CAMERA_IMPORT_ONLY") == "1":
        raise
    raise SystemExit(2)

HDCTL = HERE / "advan-workplus-camera"
README = HERE / "README.md"
STATE_FILE = camera_controls.CACHE_DIR / "hd-state.json"
TRAY_LOCK = camera_controls.CACHE_DIR / "tray.lock"
AUTOSTART_FILE = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "autostart" / "advan-workplus-camera.desktop"
VIRTUAL_SIZE = (1280, 720)
PREVIEW_SIZE = (640, 360)
PREVIEW_FILTER = f"hflip,scale={PREVIEW_SIZE[0]}:{PREVIEW_SIZE[1]}"

AUTO_LABELS = {
    "bright": "Auto (Good light)",
    "dim": "Auto (Low light)",
}
POLICY_LABELS = {
    "auto": "Auto",
    "25": "Good light",
    "15": "Low light",
    "24": "Fallback terang (uji)",
    "16": "Fallback redup (uji)",
}


def lane_label(lane: object) -> str:
    return AUTO_LABELS.get(str(lane or ""), "Auto")


def policy_label(policy: str, lane: object = None) -> str:
    if policy == "auto":
        return lane_label(lane)
    return POLICY_LABELS.get(policy, policy)


def header_policy_label(policy: str, lane: object = None) -> str:
    if policy == "auto":
        return {"bright": "Good light", "dim": "Low light"}.get(str(lane or ""), "Auto")
    return policy_label(policy, lane)


def _run_capture(cmd: list[str], timeout: float = 30.0) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=timeout, check=False,
        )
        return p.returncode, (p.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return -1, "Waktu tunggu kamera habis."
    except OSError as exc:
        return -1, str(exc)


def hd_active_state() -> dict | None:
    """Read the HD daemon state file and verify its PID is still hd daemon."""
    try:
        data = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") != "running":
        return None
    pid = int(data.get("pid") or 0)
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    except OSError:
        return None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        is_new_daemon = "advan-workplus-camera" in cmdline and " run " in f" {cmdline} "
        if not is_new_daemon:
            return None
    except OSError:
        return None
    return data


class Worker(QThread):
    done = Signal(int, str, str, str, bool)  # rc, output, request, kind, notify_success

    def __init__(self, args: list[str], request: str = "", kind: str = "hd",
                 notify_success: bool = False, timeout: float = 45.0):
        super().__init__()
        self.args = args
        self.request = request
        self.kind = kind
        self.notify_success = notify_success
        self.timeout = timeout

    def run(self) -> None:
        rc, out = _run_capture(self.args, self.timeout)
        self.done.emit(rc, out, self.request, self.kind, self.notify_success)


def make_icon(active: bool = False) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    ink = QColor(80, 80, 80)
    p.setPen(QPen(QColor(235, 235, 235), 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(8, 19, 48, 34, 7, 7)
    p.drawRoundedRect(22, 12, 16, 8, 3, 3)
    p.drawEllipse(21, 25, 22, 22)
    p.setPen(QPen(ink, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(8, 19, 48, 34, 7, 7)
    p.drawRoundedRect(22, 12, 16, 8, 3, 3)
    p.drawEllipse(21, 25, 22, 22)
    dark_theme = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
    p.setPen(Qt.PenStyle.NoPen if active else QPen(ink if dark_theme else QColor(235, 235, 235), 2))
    p.setBrush(QColor(220, 38, 38) if active else QColor(255, 255, 255) if dark_theme else ink)
    size = 22 if active else 14
    offset = (40, 38) if active else (45, 43)
    p.drawEllipse(offset[0], offset[1], size, size)
    p.end()
    return QIcon(pix)


class Preview(QDialog):
    """Small live preview sourced from the virtual V4L2 camera."""

    def __init__(self, device: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Preview — Advan WorkPlus Camera")
        self.setMinimumSize(*PREVIEW_SIZE)
        self.label = QLabel("Menunggu frame kamera virtual…", self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QVBoxLayout(self)
        layout.addWidget(self.label)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self._read_frames)
        self.process.errorOccurred.connect(self._process_error)
        self.frame_bytes = PREVIEW_SIZE[0] * PREVIEW_SIZE[1] * 3
        self.buffer = bytearray()
        self.process.start("ffmpeg", [
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "v4l2", "-input_format", "yuyv422",
            "-video_size", f"{VIRTUAL_SIZE[0]}x{VIRTUAL_SIZE[1]}",
            "-framerate", "30", "-i", device,
            "-vf", PREVIEW_FILTER,
            "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
        ])

    def _read_frames(self) -> None:
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while len(self.buffer) >= self.frame_bytes:
            frame = bytes(self.buffer[:self.frame_bytes])
            del self.buffer[:self.frame_bytes]
            image = QPixmap.fromImage(QImage(
                frame, PREVIEW_SIZE[0], PREVIEW_SIZE[1], PREVIEW_SIZE[0] * 3,
                QImage.Format.Format_RGB888,
            ).copy())
            self.label.setPixmap(image)

    def _process_error(self, _error) -> None:
        self.label.setText("Preview tidak dapat membaca kamera virtual.")

    def closeEvent(self, event) -> None:
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
        super().closeEvent(event)


class Tray:
    def __init__(self, app: QApplication):
        self.app = app
        self.busy = False
        self.last_error = ""
        self.hd_active = False
        self.session_ready = False
        self.hd_starting = False
        self.hd_state: dict | None = None
        self.policy = camera_controls.load_hd_policy()
        self.last_active_policy = self.policy if self.policy in camera_controls.HD_POLICIES and self.policy != "off" else "auto"
        self.preview: Preview | None = None

        self.tray = QSystemTrayIcon(make_icon(self.hd_active), app)
        self.tray.setToolTip("Advan WorkPlus Camera")
        self.menu = QMenu()

        self.header = QAction("Advan WorkPlus Camera — memeriksa…", self.menu)
        self.header.setEnabled(False)
        self.menu.addAction(self.header)
        self.toggle_action = QAction("Aktifkan kamera virtual", self.menu)
        self.toggle_action.triggered.connect(self.toggle_hd)
        self.menu.addAction(self.toggle_action)
        self.preview_action = QAction("Buka preview", self.menu)
        self.preview_action.triggered.connect(self.open_preview)
        self.menu.addAction(self.preview_action)
        self.autostart_action = QAction("Tampilkan di systray saat login", self.menu)
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(AUTOSTART_FILE.is_file())
        self.autostart_action.toggled.connect(self.set_autostart)
        self.menu.addAction(self.autostart_action)
        self.menu.addSeparator()

        # Daily-use profiles: only Auto / Good light / Low light.
        self.mode_menu = QMenu("Profil kamera virtual", self.menu)
        self.mode_actions: dict[str, QAction] = {}
        self.profile_group = QActionGroup(self.mode_menu)
        self.profile_group.setExclusive(True)
        self.off_action = QAction("Tanpa tweak", self.menu)
        self.off_action.setCheckable(True)
        self.off_action.triggered.connect(
            lambda checked: self.select_policy("off" if checked else "auto")
        )
        self.mode_menu.addAction(self.off_action)
        self.mode_menu.addSeparator()
        for policy, label in (
            ("auto", "Auto"),
            ("25", "Good light — 25 fps"),
            ("15", "Low light — 15 fps"),
        ):
            act = QAction(label, self.menu)
            act.setCheckable(True)
            self.profile_group.addAction(act)
            act.triggered.connect(lambda checked=False, p=policy: self.select_policy(p))
            self.mode_menu.addAction(act)
            self.mode_actions[policy] = act
        self.menu.addMenu(self.mode_menu)

        # Fallback modes are silent automatic behaviour; expose them only as a
        # small testing submenu so normal users never have to think about them.
        self.test_menu = QMenu("Pengujian (fallback)", self.menu)
        self.test_24 = QAction("Paksa fallback terang — 24 fps", self.menu)
        self.test_24.triggered.connect(lambda: self.select_policy("24"))
        self.test_16 = QAction("Paksa fallback redup — 16 fps", self.menu)
        self.test_16.triggered.connect(lambda: self.select_policy("16"))
        self.test_menu.addAction(self.test_24)
        self.test_menu.addAction(self.test_16)
        self.menu.addMenu(self.test_menu)

        self.menu.addSeparator()
        readme_action = QAction("Buka README", self.menu)
        readme_action.triggered.connect(self.open_readme)
        self.menu.addAction(readme_action)
        exit_action = QAction("Keluar", self.menu)
        exit_action.triggered.connect(self.quit)
        self.menu.addAction(exit_action)

        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

        self.poll_timer = QTimer()
        self.poll_timer.setInterval(1000)
        self.poll_timer.timeout.connect(self.refresh_hd_state)
        self.start_timer = QTimer()
        self.start_timer.setSingleShot(True)
        self.start_timer.timeout.connect(lambda: self.start_hd(self.last_active_policy))

        self.refresh_hd_state()
        self.tray.show()
        self.poll_timer.start()
        # Start persistent virtual-device slate; physical camera remains opt-in.
        if not self.session_ready:
            self.start_timer.start(0)

    # -- worker management --------------------------------------------------
    def _start_worker(self, args: list[str], request: str, kind: str,
                      notify_success: bool = False, timeout: float = 45.0) -> bool:
        if self.busy:
            self.notify("Advan WorkPlus Camera", "Proses sebelumnya masih berjalan.")
            return False
        self.busy = True
        worker = Worker(args, request, kind, notify_success, timeout)
        worker.done.connect(self._worker_done)
        worker.finished.connect(worker.deleteLater)
        self.worker = worker
        worker.start()
        return True

    def _hd_args(self, *args: str) -> list[str]:
        return [sys.executable, str(HDCTL), *args]

    # -- actions ------------------------------------------------------------
    def toggle_hd(self) -> None:
        if self.busy or self.hd_starting:
            return
        if self.hd_active:
            current = str((self.hd_state or {}).get("mode") or self.policy)
            if current in camera_controls.HD_POLICIES and current != "off":
                self.last_active_policy = current
            self._start_worker(self._hd_args("deactivate"), "", "hd_deactivate", False, timeout=10.0)
        elif self.session_ready or hd_active_state() is not None:
            self.hd_starting = True
            self._start_worker(self._hd_args("activate"), self.last_active_policy, "hd_activate", False, timeout=25.0)
        else:
            self.start_hd(self.last_active_policy)
        self.update_ui()

    def start_hd(self, policy: str | None = None) -> None:
        if self.busy:
            self.notify("Advan WorkPlus Camera", "Proses sebelumnya masih berjalan.")
            return
        if self.hd_active:
            self.notify("Advan WorkPlus Camera", "Kamera virtual sudah aktif.")
            return
        if policy is None:
            policy = self.policy
        self.policy = policy if policy in camera_controls.HD_POLICIES else "auto"
        self.hd_starting = True
        self._start_worker(
            self._hd_args("start", "--mode", self.policy),
            self.policy, "hd_start", False, timeout=20.0,
        )
        self.update_ui()

    def stop_hd(self) -> None:
        if self.busy:
            self.notify("Advan WorkPlus Camera", "Proses sebelumnya masih berjalan.")
            return
        if not self.hd_active and not self.hd_starting:
            self.notify("Advan WorkPlus Camera", "Kamera virtual sudah nonaktif.")
            return
        self.hd_starting = False
        self._start_worker(
            self._hd_args("stop"),
            "", "hd_shutdown", False, timeout=15.0,
        )
        self.update_ui()

    def select_policy(self, policy: str) -> None:
        if self.busy:
            self.notify("Advan WorkPlus Camera", "Proses sebelumnya masih berjalan.")
            return
        if not self.hd_active and not self.hd_starting:
            self.notify("Advan WorkPlus Camera", "Aktifkan kamera virtual dulu untuk memilih profil.")
            return
        if policy not in camera_controls.HD_POLICIES:
            return
        current = (self.hd_state or {}).get("mode") or self.policy
        if policy != "off":
            self.last_active_policy = policy
        if policy == current and not self.hd_starting:
            self.update_ui()
            return
        self._start_worker(
            self._hd_args("mode", policy),
            policy, "hd_mode", False, timeout=10.0,
        )
        self.update_ui()

    def set_autostart(self, enabled: bool) -> None:
        try:
            if enabled:
                AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
                AUTOSTART_FILE.write_text(
                    "[Desktop Entry]\nType=Application\nName=Advan WorkPlus Camera\n"
                    f'Exec="{Path.home() / ".local/bin/advan-workplus-camera"}"\n'
                    "Icon=camera-web\nTerminal=false\nCategories=AudioVideo;Utility;\n"
                    "StartupNotify=false\nX-GNOME-Autostart-enabled=true\n"
                )
            else:
                AUTOSTART_FILE.unlink(missing_ok=True)
        except OSError as exc:
            self.autostart_action.blockSignals(True)
            self.autostart_action.setChecked(not enabled)
            self.autostart_action.blockSignals(False)
            self.notify("Autostart gagal", str(exc))

    def open_preview(self) -> None:
        st = self.hd_state or {}
        sink = str(st.get("sink") or "")
        if not self.hd_active or not sink.startswith("v4l2:"):
            self.notify("Preview", "Aktifkan kamera virtual dulu.")
            return
        device = sink.split(":", 1)[1]
        if self.preview is None:
            self.preview = Preview(device)
            self.preview.finished.connect(lambda: setattr(self, "preview", None))
        self.preview.show()
        self.preview.raise_()
        self.preview.activateWindow()

    def open_readme(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(README)))

    def quit(self) -> None:
        self.poll_timer.stop()
        self.start_timer.stop()
        if self.preview is not None:
            self.preview.close()
        if hd_active_state():
            _run_capture(self._hd_args("stop"), timeout=12.0)
        self.tray.hide()
        self.app.quit()

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if not self.hd_active and not self.busy:
                self.start_hd(self.policy)

    # -- state updates ------------------------------------------------------
    def refresh_hd_state(self) -> None:
        st = hd_active_state()
        self.hd_state = st
        self.session_ready = st is not None
        self.hd_active = bool(st and st.get("camera_active"))
        self.tray.setIcon(make_icon(self.hd_active))
        if self.hd_starting and st is not None:
            self.hd_starting = False
        self.update_ui()

    def update_ui(self) -> None:
        active = self.hd_active
        st = self.hd_state or {}
        policy = str(st.get("mode") or self.policy)
        lane = st.get("lane")
        if active:
            text = "Tanpa tweak" if policy == "off" else header_policy_label(policy, lane)
            target = st.get("target_fps")
            measured = float(st.get("measured_fps") or 0)
            fps = f" · {measured:.1f} fps" if measured > 0 else " · mengukur fps…"
            self.header.setText(f"Advan WorkPlus Camera — Aktif · {text}{fps}")
            self.tray.setToolTip(
                f"Advan WorkPlus Camera — {text}" if policy == "off"
                else f"Advan WorkPlus Camera — {text} ({target} fps)"
            )
            self.toggle_action.setText("Nonaktifkan webcam")
            self.toggle_action.setVisible(True)
        elif self.hd_starting:
            self.header.setText("Advan WorkPlus Camera — menyalakan…")
            self.tray.setToolTip("Advan WorkPlus Camera — menyalakan kamera virtual…")
            self.toggle_action.setText("Mengaktifkan kamera virtual…")
            self.toggle_action.setVisible(True)
        elif self.session_ready:
            self.header.setText("Advan WorkPlus Camera — Siaga · webcam tertutup")
            self.tray.setToolTip("Advan WorkPlus Camera — slate idle; virtual camera tetap tersedia")
            self.toggle_action.setText("Aktifkan webcam")
            self.toggle_action.setVisible(True)
        else:
            self.header.setText("Advan WorkPlus Camera — Berhenti")
            self.tray.setToolTip("Advan WorkPlus Camera — kamera virtual berhenti")
            self.toggle_action.setText("Aktifkan kamera virtual")
            self.toggle_action.setVisible(True)

        self.mode_actions["auto"].setText(policy_label("auto", lane) if active else "Auto")
        selected = policy if active else self.last_active_policy
        self.off_action.setChecked(active and policy == "off")
        for p, act in self.mode_actions.items():
            act.setChecked(p == selected)
        # Fallback testing is hidden under Pengujian; still mark the forced mode.
        self.test_24.setCheckable(True)
        self.test_16.setCheckable(True)
        self.test_24.setChecked(selected == "24")
        self.test_16.setChecked(selected == "16")

        can_switch = active and not self.hd_starting and not self.busy
        for act in self.mode_actions.values():
            act.setEnabled(can_switch)
        self.test_menu.setEnabled(can_switch)
        self.off_action.setEnabled(can_switch)
        self.preview_action.setEnabled(active and not self.busy)
        self.toggle_action.setEnabled(not self.busy and not self.hd_starting)

    def notify(self, title: str, text: str) -> None:
        try:
            self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 3500)
        except Exception:
            pass

    # -- worker results -----------------------------------------------------
    def _worker_done(self, rc: int, output: str, request: str, kind: str, notify_success: bool) -> None:
        self.busy = False
        if kind == "hd_start":
            self.hd_starting = False
            self.refresh_hd_state()
            if rc == 0:
                self.policy = request
                self.last_error = ""
                self.notify(
                    "Advan WorkPlus Camera",
                    "Kamera virtual siaga. Webcam fisik tetap tertutup sampai diaktifkan.",
                )
            else:
                message = output[-800:] or "Gagal menyalakan kamera virtual."
                if "loopback" in output.lower() or "belum tersedia" in output.lower():
                    QMessageBox.warning(None, "Advan WorkPlus Camera", output)
                elif message != self.last_error:
                    self.notify("Advan WorkPlus Camera", message)
                self.last_error = message
            self.update_ui()
        elif kind in {"hd_activate", "hd_deactivate"}:
            self.hd_starting = False
            self.refresh_hd_state()
            if rc != 0:
                message = output[-800:] or "Perintah kamera gagal."
                if message != self.last_error:
                    self.notify("Advan WorkPlus Camera", message)
                self.last_error = message
            self.update_ui()
        elif kind == "hd_mode":
            if rc == 0:
                self.policy = request
                self.last_error = ""
                # The daemon notices the policy file within ~0.4 s and writes
                # new state; refresh shortly after, plus the normal 1 s poll.
                QTimer.singleShot(900, self.refresh_hd_state)
            else:
                message = output[-800:] or "Gagal mengganti profil."
                if message != self.last_error:
                    self.notify("Advan WorkPlus Camera", message)
                self.last_error = message
            self.update_ui()
        elif kind in {"hd_stop", "hd_shutdown"}:
            self.refresh_hd_state()
            if rc == 0:
                self.notify("Advan WorkPlus Camera", "Kamera virtual dihentikan.")
            else:
                self.notify("Advan WorkPlus Camera", output[-800:] or "Gagal menonaktifkan kamera virtual.")
            self.update_ui()


def acquire_single_instance():
    camera_controls.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(TRAY_LOCK, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Advan WorkPlus Camera tray sudah berjalan.")
        raise SystemExit(0)
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def main() -> int:
    lock = acquire_single_instance()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Advan WorkPlus Camera")
    app.setDesktopFileName("advan-workplus-camera")
    tray = Tray(app)
    # Keep references alive.
    tray._lock = lock
    app._tray = tray
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print(
            "Peringatan: system tray tidak tersedia. Di GNOME pasang ekstensi "
            "AppIndicator/KStatusNotifierItem agar ikon tray tampil.",
            file=sys.stderr,
        )
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
