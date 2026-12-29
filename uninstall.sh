#!/usr/bin/env bash
# Uninstall Advan WorkPlus Camera for Linux. Restores the camera to factory default.
set -euo pipefail

INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/advan-workplus-camera"
LEGACY_INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/kamera-jernih"
BIN_DIR="$HOME/.local/bin"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/advan-workplus-camera.desktop"
LEGACY_AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/kamera-jernih.desktop"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/advan-workplus-camera"
LEGACY_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/kamera-jernih"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/advan-workplus-camera"
LEGACY_CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/kamera-jernih"
KEEP_CONFIG=0
REMOVE_LOOPBACK=0

for arg in "$@"; do
  case "$arg" in
    --keep-config) KEEP_CONFIG=1 ;;
    --remove-loopback) REMOVE_LOOPBACK=1 ;;
    -h|--help)
      echo "Options: --keep-config  --remove-loopback"
      exit 0 ;;
    *) echo "Opsi tidak dikenal: $arg" >&2; exit 2 ;;
  esac
done

if [ -x "$BIN_DIR/advan-workplus-camera" ]; then
  "$BIN_DIR/advan-workplus-camera" stop >/dev/null 2>&1 || true
fi
if [ -x "$LEGACY_INSTALL_DIR/kamera-jernih-hd" ]; then
  "$LEGACY_INSTALL_DIR/kamera-jernih-hd" stop >/dev/null 2>&1 || true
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
rm -f "$AUTOSTART" "$LEGACY_AUTOSTART"
rm -f "$BIN_DIR/advan-workplus-camera" "$BIN_DIR/kamera-jernih" "$BIN_DIR/kamera-jernih-hd"
if [ -L "$BIN_DIR/camctl" ]; then
  CAMCTL_TARGET="$(readlink -f "$BIN_DIR/camctl" 2>/dev/null || true)"
  case "$CAMCTL_TARGET" in
    "$INSTALL_DIR/camctl.py"|"$LEGACY_INSTALL_DIR/camctl.py") rm -f "$BIN_DIR/camctl" ;;
  esac
fi
rm -rf "$INSTALL_DIR" "$LEGACY_INSTALL_DIR" "$CACHE_DIR" "$LEGACY_CACHE_DIR"
if [ "$KEEP_CONFIG" -eq 0 ]; then
  rm -rf "$CONFIG_DIR" "$LEGACY_CONFIG_DIR"
fi

if [ "$REMOVE_LOOPBACK" -eq 1 ]; then
  remove_loopback_files() {
    rm -f /etc/modprobe.d/advan-workplus-camera.conf /etc/modules-load.d/advan-workplus-camera.conf /etc/udev/rules.d/99-advan-workplus-camera.rules
    rm -f /etc/modprobe.d/kamera-jernih.conf /etc/modules-load.d/kamera-jernih.conf /etc/udev/rules.d/99-kamera-jernih.rules
    modprobe -r v4l2loopback 2>/dev/null || true
    udevadm control --reload-rules 2>/dev/null || true
  }
  if [ "$(id -u)" -eq 0 ]; then
    remove_loopback_files
  else
    echo "Melepas modul loopback (butuh sudo)…"
    sudo bash -c "$(declare -f remove_loopback_files); remove_loopback_files"
  fi
fi
echo "Advan WorkPlus Camera sudah dilepas."
