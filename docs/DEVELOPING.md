# Developing ExtraStudio

## Layout

- `studio/`: the app (PySide6): `engine.py` rendering, `library.py`, `exports.py`,
  `upscale.py`, `camera_tab.py`, `editor.py`, `library_tab.py`, `focusmerge.py`,
  `timelapse.py`, `motion.py` (motion trigger), `events.py` (camera events over Wi-Fi),
  `oncamera.py` (on-camera scripts), `applog.py` (log file), `app.py`
- `extralytro/`: camera protocol + light-field decoding library (synced from the
  [ExtraLytro](https://github.com/ExtraLytro/ExtraLytro) research repo, which is
  where new experiments start). Includes `superres.py` (DistgSSR, network
  vendored in `third_party/`, MIT), `lffx.py` (all-in-focus, flicker-free
  wiggle), `device.py` (CUDA/DirectML/MPS/CPU + CPU fallback), `darkframe.py`,
  `hdr.py`. Studio-only: `usb.py`, `formats.py` (.lfp/.STK/thumbnails), `camops.py`.
  `safety.py` holds the command blocklist and the Console's allowlist; `luatools.py`
  packs and checks the scripts in `lua/`
- `tools/install_deps.py`: hardware-aware installer used by `setup.bat`
- `tests/`: offline tests with a fake camera, no hardware needed
- `FINDINGS.md`: hardware and protocol notes
- `ROADMAP.md`: status, verification notes and what's next

## Tests

```bash
.venv/Scripts/python tests/test_studio.py
```

Each `tests/test_*.py` runs on its own the same way. The Lua tests also need
`pip install lupa`. No camera, GPU or AI packages are needed.

## Platforms

Windows is the main platform. Linux and macOS run from source with `setup.sh` /
`run.sh`; CI runs the tests on Windows and Linux for every push (`tests.yml`), and on macOS
daily and after each push to `main` (`tests-macos.yml`).
`packaging/extrastudio.spec` builds a packaged app with PyInstaller (core app
only, no torch: it adds gigabytes and each GPU type needs its own build); `.github/workflows/build.yml` builds it on all three when run
by hand or on a `v*` tag. A tag also creates a draft pre-release
(see [RELEASING.md](RELEASING.md)). Locally:

    .venv/Scripts/python -m pip install pyinstaller
    .venv/Scripts/python -m PyInstaller packaging/extrastudio.spec --noconfirm

Set `EXTRASTUDIO_SMOKE=1` to make the app quit half a second after it opens
(the build workflow uses it to check that the Windows and Linux bundles start).

## Logs

`~/.extralytro/studio.log` has the app and camera log, and `crash.log` beside it has
hard crashes.
