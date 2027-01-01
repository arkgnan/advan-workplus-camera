# Advan WorkPlus Camera

Linux-only webcam utility for the built-in Advan WorkPlus camera (`0c45:6366`).
It exposes one command, `advan-workplus-camera`: no arguments open the desktop
tray; subcommands start and control a filtered virtual camera.

This project targets Ubuntu, Debian, Linux Mint, Fedora-family, and Arch-family
systems with GNOME or KDE Plasma. Other distributions and desktop environments
are welcome to test and contribute; support is not yet verified there.

**Windows users:** use [camera-laptop-hd](https://github.com/joelhkbn/camera-laptop-hd).
That is a separate Windows project. This repository contains the Linux app only.

Color-science and camera-profile reference: **Joel Hukubun** (`@joelhkbn`),
[camera-laptop-hd](https://github.com/joelhkbn/camera-laptop-hd). This is an
acknowledgement of the reference project, not a license grant. No source code
from that repository is included here.

## What it does

- Captures the physical camera with a small C engine (AVX2 when available) and
  sends processed frames to a `v4l2loopback` virtual camera. Without a compiler
  the app falls back to a heavier FFmpeg pipeline.
- Reduces noise by combining still areas over several frames, so brightness
  rises without a longer exposure.
- Offers automatic light detection, Good light, Low light, and factory-control
  passthrough profiles.
- Shows a live preview and measured FPS in the tray.
- Stores user settings under XDG config/cache directories.
- Does not upload or save camera frames by default.

The color tuning was measured for one Advan WorkPlus webcam. It is not a
universal webcam preset. Camera exposure, room lighting, and white balance can
change the result.

## Requirements

Required: Python 3, FFmpeg with V4L2 support, `v4l2-ctl` (`v4l-utils`), and the
`v4l2loopback` kernel module. PySide6 is required for the tray and preview.
Recommended: a C compiler, `make`, `pkg-config`, and libjpeg-turbo headers, used
once by `install.sh` to build the light engine for your CPU.
Use distro packages where available so Qt and kernel-module integration match
the running system.

Example package commands (package availability can differ by release):

```bash
# Ubuntu / Debian / Linux Mint
sudo apt install python3 python3-pyside6.qtwidgets ffmpeg v4l-utils v4l2loopback-dkms

# Fedora-family; install v4l2loopback from a repository compatible with your kernel
sudo dnf install python3 python3-pyside6 ffmpeg v4l-utils

# Arch / CachyOS
sudo pacman -S python pyside6 ffmpeg v4l-utils v4l2loopback-dkms
```

GNOME may need the **AppIndicator and KStatusNotifierItem Support** extension
for tray icons. KDE Plasma normally exposes StatusNotifierItem icons directly.

## Install and run

```bash
git clone https://github.com/arkgnan/advan-workplus-camera.git
cd advan-workplus-camera
./install.sh
```

The per-user installer copies the app to
`~/.local/share/advan-workplus-camera` and creates
`~/.local/bin/advan-workplus-camera`. It does not enable login autostart.
Load and label the virtual camera once (root required):

```bash
sudo ~/.local/share/advan-workplus-camera/setup-loopback.sh
```

Log out/in if the desktop does not notice the new camera. Then launch the tray
from the app menu or run:

```bash
advan-workplus-camera
```

Common commands:

```bash
advan-workplus-camera check
advan-workplus-camera start
advan-workplus-camera status
advan-workplus-camera mode auto
advan-workplus-camera mode 25
advan-workplus-camera mode 15
advan-workplus-camera stop
```

Select **Advan WorkPlus Camera** in the video-call app. `start --help` and
`mode --help` show available options. `./uninstall.sh --help` describes removal.

## Development

The tray and mode control are Python. The image pipeline is C in `native/`;
build it with `make -C native all ./fake_v4l2.so`. Set
`ADVPW_CAMERA_ENGINE=ffmpeg` to force the FFmpeg pipeline. Tests use Python's `unittest` and require PySide6
for tray tests.

```bash
git clone https://github.com/arkgnan/advan-workplus-camera.git
cd advan-workplus-camera
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
python -m unittest discover -s tests -p 'test_*.py' -v
```

Run the tray from the checkout with `./advan-workplus-camera`. Backend checks
can run without starting a stream:

```bash
./advan-workplus-camera check
./advan-workplus-camera status --json
```

To test the loopback path, install/load `v4l2loopback`, close other camera
consumers, then start the app. Do not run multiple FFmpeg producers against one
virtual device. Keep hardware-dependent tests separate from unit tests.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md),
and [AGENT.md](AGENT.md) before submitting changes. Contributions that verify
new distro/kernel/desktop combinations are especially useful.

## Third-party notices

Runtime dependencies are installed from the user's Linux distribution and are
not bundled in this repository. See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)
for dependency and reference-project notices.

Project source is released under the [MIT License](LICENSE).
