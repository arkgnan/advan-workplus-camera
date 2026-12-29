#!/usr/bin/env bash
# One-time setup for the v4l2loopback virtual camera used by Advan WorkPlus Camera.
# Requires root (the script re-runs itself through sudo if needed).
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  exec sudo -- "$0" "$@"
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
MODPROBE=/etc/modprobe.d/advan-workplus-camera.conf
MODULES=/etc/modules-load.d/advan-workplus-camera.conf
UDEV=/etc/udev/rules.d/99-advan-workplus-camera.rules
rm -f /etc/modprobe.d/kamera-jernih.conf \
  /etc/modules-load.d/kamera-jernih.conf \
  /etc/udev/rules.d/99-kamera-jernih.rules

if ! command -v modprobe >/dev/null 2>&1; then
  echo "modprobe tidak ditemukan." >&2
  exit 1
fi
if ! modinfo v4l2loopback >/dev/null 2>&1; then
  echo "Modul v4l2loopback tidak terpasang. Di Arch/CachyOS:"
  echo "  sudo pacman -S v4l2loopback-dkms"
  exit 1
fi

install -m 644 "$SCRIPT_DIR/loopback/advan-workplus-camera.conf" "$MODPROBE"
install -m 644 "$SCRIPT_DIR/loopback/advan-workplus-camera.modules" "$MODULES"
install -m 644 "$SCRIPT_DIR/loopback/99-advan-workplus-camera.rules" "$UDEV"

# The loaded module cannot be relabelled while the virtual stream is open.
"$SCRIPT_DIR/advan-workplus-camera" stop >/dev/null 2>&1 || true

# If the module is already loaded without our label, try a clean reload so the
# new card_label/exclusive_caps options take effect.
if lsmod | awk '{print $1}' | grep -qx v4l2loopback; then
  if ! grep -qs "Advan WorkPlus Camera" /sys/class/video4linux/video*/name; then
    modprobe -r v4l2loopback 2>/dev/null || true
  fi
fi
modprobe v4l2loopback
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=video4linux 2>/dev/null || true

found=""
for _ in 1 2 3 4 5; do
  for n in /sys/class/video4linux/video*; do
    [ -e "$n/name" ] || continue
    if grep -q "Advan WorkPlus Camera" "$n/name" 2>/dev/null; then
      found="/dev/$(basename "$n")"
      break 2
    fi
  done
  sleep 0.2
done

if [ -n "$found" ]; then
  echo "OK Advan WorkPlus Camera virtual camera: $found"
  echo "Buka ulang daftar kamera di aplikasi video call setelah memulai HD."
else
  echo "Modul dimuat tetapi perangkat 'Advan WorkPlus Camera' tidak ditemukan." >&2
  echo "Periksa: dmesg | tail -20" >&2
  exit 1
fi
