# Third-party licenses and acknowledgements

This project does not bundle FFmpeg, PySide6/Qt, `v4l-utils`, or
`v4l2loopback`; the user installs them from their Linux distribution. Their
versions, build options, and license notices therefore come from that
distribution. Check the installed packages and their corresponding upstream
notices before redistributing a packaged build.

| Component | Use | License notice |
|---|---|---|
| FFmpeg | Camera capture and video filters | Build-dependent; consult `ffmpeg -L` and the distributor's package notice. |
| libjpeg-turbo | MJPEG decoding in the native engine (linked dynamically) | IJG, BSD-3-Clause, and zlib; consult the installed package's license files. |
| PySide6 / Qt | Optional tray and preview UI | Qt for Python licensing and notices: <https://www.qt.io/licensing/> |
| v4l-utils | `v4l2-ctl` camera access | Consult the installed package's copyright/license files. |
| v4l2loopback | Virtual-camera kernel module | Consult the module source/package license and distributor notices. |

## Reference project

Joel Hukubun (`@joelhkbn`), [camera-laptop-hd](https://github.com/joelhkbn/camera-laptop-hd),
is acknowledged as a color-science/profile reference. The reference repository
does not provide a `LICENSE` file. This acknowledgement does not grant rights
to copy or redistribute its source. This Linux project does not include its
Windows source tree or binaries.

If a future release bundles any dependency or incorporates third-party source,
add the exact version, license text, source URL, and required notices here
before publishing that release.
