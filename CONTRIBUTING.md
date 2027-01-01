# Contributing

Contributions welcome, especially fixes and verified support for distro,
kernel, camera, and desktop combinations beyond the tested CachyOS/KDE setup.

## Before opening a change

1. Check existing issues and pull requests for duplicate work.
2. Keep changes Linux-specific and small. Do not add Windows source or assets.
3. For new distro/DE support, include exact versions, install commands, and
   observed behavior. Do not claim support from an untested package name.
4. Do not commit camera captures, personal config, logs, or device identifiers
   beyond the documented target VID/PID.
5. Do not introduce source from another project unless its license permits use
   and you add the required notices. Attribution alone is not permission.

By submitting a contribution, you agree that your contribution is licensed
under this repository's MIT License.

## Development checks

```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
make -C native clean all ./fake_v4l2.so test
python3 -m unittest discover -s tests -p 'test_*.py' -v
bash -n install.sh uninstall.sh setup-loopback.sh
git diff --check
```

Hardware or desktop checks should be reported separately from unit-test
results. Do not use `sudo` in automated tests. Changes to loopback module
configuration need a clear manual recovery path.

## Pull requests

Describe the problem, change, supported environment, commands run, and test
results. Include before/after screenshots only when they help verify a UI or
image-quality change; remove unrelated personal content first. Be respectful
and follow the [Code of Conduct](CODE_OF_CONDUCT.md).
