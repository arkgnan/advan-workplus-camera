#!/usr/bin/env bash
# Install Advan WorkPlus Camera for Linux (per-user, no root required for the app).
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/advan-workplus-camera"
LEGACY_INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/kamera-jernih"
BIN_DIR="$HOME/.local/bin"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
AUTOSTART_FILE="$AUTOSTART_DIR/advan-workplus-camera.desktop"
LEGACY_AUTOSTART_FILE="$AUTOSTART_DIR/kamera-jernih.desktop"
CONFIG_BASE="${XDG_CONFIG_HOME:-$HOME/.config}"
NO_START=0
WITH_LOOPBACK=0

for arg in "$@"; do
  case "$arg" in
    --no-start) NO_START=1 ;;
    --with-loopback) WITH_LOOPBACK=1 ;;
    -h|--help)
      sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
      echo "Options: --no-start  --with-loopback"
      exit 0 ;;
    *) echo "Opsi tidak dikenal: $arg" >&2; exit 2 ;;
  esac
done

for tool in v4l2-ctl ffmpeg python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Dependensi hilang: $tool" >&2
    echo "Arch/CachyOS: sudo pacman -S v4l-utils ffmpeg python" >&2
    exit 1
  fi
done
if ! python3 -c 'import PySide6' >/dev/null 2>&1; then
  echo "Catatan: PySide6 tidak ditemukan; tray tidak akan tampil." >&2
  echo "          Pasang paket PySide6 dari repositori distro Anda." >&2
fi

# Stop daemons first, then stop trays by their PID lock. Trays can launch via
# ~/.local/bin, so matching only INSTALL_DIR misses the running process.
if [ -x "$LEGACY_INSTALL_DIR/kamera-jernih-hd" ]; then
  "$LEGACY_INSTALL_DIR/kamera-jernih-hd" stop >/dev/null 2>&1 || true
fi
if [ -x "$BIN_DIR/advan-workplus-camera" ]; then
  "$BIN_DIR/advan-workplus-camera" stop >/dev/null 2>&1 || true
fi
stop_tray_lock() {
  local lock_file="$1" pid cmdline
  [ -f "$lock_file" ] || return 0
  pid="$(cat "$lock_file" 2>/dev/null || true)"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 0
  [ -r "/proc/$pid/cmdline" ] || return 0
  cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  case "$cmdline" in
    *advan-workplus-camera*|*kamera-jernih*) kill "$pid" 2>/dev/null || true ;;
  esac
}
stop_tray_lock "${XDG_CACHE_HOME:-$HOME/.cache}/advan-workplus-camera/tray.lock"
stop_tray_lock "${XDG_CACHE_HOME:-$HOME/.cache}/kamera-jernih/tray.lock"
sleep 0.3

mkdir -p "$INSTALL_DIR/loopback" "$BIN_DIR"
install -m 644 "$SOURCE_DIR/camera_controls.py" "$INSTALL_DIR/camera_controls.py"
install -m 755 "$SOURCE_DIR/advan-workplus-camera" "$INSTALL_DIR/advan-workplus-camera"
install -m 644 "$SOURCE_DIR/native_engine.py" "$INSTALL_DIR/native_engine.py"
install -m 644 "$SOURCE_DIR/advan_workplus_backend.py" "$INSTALL_DIR/advan_workplus_backend.py"
install -m 644 "$SOURCE_DIR/advan_workplus_tray.py" "$INSTALL_DIR/advan_workplus_tray.py"
install -m 755 "$SOURCE_DIR/setup-loopback.sh" "$INSTALL_DIR/setup-loopback.sh"
install -m 755 "$SOURCE_DIR/uninstall.sh" "$INSTALL_DIR/uninstall.sh"
install -m 644 "$SOURCE_DIR/README.md" "$INSTALL_DIR/README.md"
install -m 644 "$SOURCE_DIR/loopback/advan-workplus-camera.conf" "$INSTALL_DIR/loopback/advan-workplus-camera.conf"
install -m 644 "$SOURCE_DIR/loopback/advan-workplus-camera.modules" "$INSTALL_DIR/loopback/advan-workplus-camera.modules"
install -m 644 "$SOURCE_DIR/loopback/99-advan-workplus-camera.rules" "$INSTALL_DIR/loopback/99-advan-workplus-camera.rules"

# Build the native engine for this CPU. Any failure keeps the FFmpeg path.
build_engine() {
  local out
  rm -f "$INSTALL_DIR/awc-engine"
  if ! command -v cc >/dev/null 2>&1 || ! command -v make >/dev/null 2>&1 \
      || ! pkg-config --exists libturbojpeg 2>/dev/null; then
    echo "Catatan: compiler atau libjpeg-turbo tidak ada; memakai FFmpeg (lebih berat)." >&2
    echo "  Arch/CachyOS : sudo pacman -S --needed base-devel libjpeg-turbo" >&2
    echo "  Debian/Ubuntu: sudo apt install build-essential pkg-config libturbojpeg0-dev" >&2
    echo "  Fedora       : sudo dnf install gcc make pkgconf turbojpeg-devel" >&2
    return 0
  fi
  out="$(mktemp -d)"
  if make -C "$SOURCE_DIR/native" OUT="$out" all test >"$out/build.log" 2>&1; then
    install -m 755 "$out/awc-engine" "$INSTALL_DIR/awc-engine"
    echo "Engine native terpasang: $("$INSTALL_DIR/awc-engine" info)"
  else
    echo "Build engine native gagal; memakai FFmpeg. Log:" >&2
    tail -n 20 "$out/build.log" >&2
  fi
  rm -rf "$out"
}
build_engine

ln -sfn "$INSTALL_DIR/advan-workplus-camera" "$BIN_DIR/advan-workplus-camera"
rm -f "$BIN_DIR/kamera-jernih" "$BIN_DIR/kamera-jernih-hd"
if [ -L "$BIN_DIR/camctl" ]; then
  CAMCTL_TARGET="$(readlink -f "$BIN_DIR/camctl" 2>/dev/null || true)"
  case "$CAMCTL_TARGET" in
    "$LEGACY_INSTALL_DIR/camctl.py"|"$INSTALL_DIR/camctl.py") rm -f "$BIN_DIR/camctl" ;;
  esac
fi

# Preserve legacy config once; fresh installs still start with autostart off.
PROFILE_DIR="$CONFIG_BASE/advan-workplus-camera"
LEGACY_PROFILE_DIR="$CONFIG_BASE/kamera-jernih"
mkdir -p "$PROFILE_DIR"
if [ -d "$LEGACY_PROFILE_DIR" ]; then
  cp -an "$LEGACY_PROFILE_DIR"/. "$PROFILE_DIR"/
fi
if [ -f "$LEGACY_AUTOSTART_FILE" ] && [ ! -f "$AUTOSTART_FILE" ]; then
  mkdir -p "$AUTOSTART_DIR"
  cat > "$AUTOSTART_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Advan WorkPlus Camera
Exec="$BIN_DIR/advan-workplus-camera"
Icon=camera-web
Terminal=false
Categories=AudioVideo;Utility;
StartupNotify=false
X-GNOME-Autostart-enabled=true
EOF
fi
rm -f "$LEGACY_AUTOSTART_FILE"

if [ ! -f "$PROFILE_DIR/profile" ]; then
  printf 'natural\n' > "$PROFILE_DIR/profile"
fi
if [ ! -f "$PROFILE_DIR/hd-policy" ]; then
  printf 'auto\n' > "$PROFILE_DIR/hd-policy"
fi

if [ "$WITH_LOOPBACK" -eq 1 ]; then
  "$INSTALL_DIR/setup-loopback.sh"
fi

if ! "$INSTALL_DIR/advan-workplus-camera" check >/dev/null 2>&1; then
  echo "Kamera virtual HD belum siap. Jalankan sekali:"
  echo "  sudo $INSTALL_DIR/setup-loopback.sh"
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Catatan: $BIN_DIR belum ada di PATH. Tambahkan ke ~/.bashrc/~/.zshrc bila perlu." ;;
esac

if [ "$NO_START" -eq 0 ] && { [ -n "${WAYLAND_DISPLAY:-}" ] || [ -n "${DISPLAY:-}" ]; }; then
  setsid "$BIN_DIR/advan-workplus-camera" >/dev/null 2>&1 &
  echo "Tray Advan WorkPlus Camera dijalankan."
fi

rm -rf "$LEGACY_INSTALL_DIR"
echo "Instalasi selesai: $INSTALL_DIR"
if [ -f "$AUTOSTART_FILE" ]; then
  echo "Tray: advan-workplus-camera (autostart aktif) | Cek status: advan-workplus-camera status"
else
  echo "Tray: advan-workplus-camera (autostart mati; aktifkan dari menu tray) | Cek status: advan-workplus-camera status"
fi
