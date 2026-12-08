# Developing ExtraStudio

## Layout

- `studio/`: the app (PySide6): `engine.py` rendering, `library.py`, `exports.py`,
  `upscale.py`, `camera_tab.py`, `editor.py`, `library_tab.py`, `focusmerge.py`,
  `timelapse.py`, `app.py`
- `extralytro/`: camera protocol + light-field decoding library (synced from the
  [ExtraLytro](https://github.com/ZeddicusZull/ExtraLytro) research repo, which is
  where new experiments start). Includes `superres.py` (DistgSSR, network
  vendored in `third_party/`, MIT), `lffx.py` (all-in-focus, flicker-free
  wiggle), `device.py` (CUDA/DirectML/MPS/CPU + CPU fallback), `darkframe.py`,
  `hdr.py`. Studio-only: `usb.py`, `formats.py` (.lfp/.STK/thumbnails), `camops.py`
- `tools/install_deps.py`: hardware-aware installer used by `setup.bat`
- `tests/`: offline tests with a fake camera, no hardware needed
- `FINDINGS.md`: hardware and protocol notes
- `ROADMAP.md`: status, verification notes and what's next

## Tests

```bash
.venv/Scripts/python tests/test_studio.py
```

Each `tests/test_*.py` runs on its own the same way.

## Platforms

Windows is the main platform. Linux and macOS run from source with `setup.sh` /
`run.sh`; CI runs the tests on all three (`.github/workflows/tests.yml`).
`packaging/extrastudio.spec` builds a packaged app with PyInstaller (core app
only, no torch); `.github/workflows/build.yml` builds it on all three when run
by hand or on a `v*` tag. Locally:

    .venv/Scripts/python -m pip install pyinstaller
    .venv/Scripts/python -m PyInstaller packaging/extrastudio.spec --noconfirm

Set `EXTRASTUDIO_SMOKE=1` to make the app quit half a second after it opens
(the build workflow uses it to check that the bundle starts).
