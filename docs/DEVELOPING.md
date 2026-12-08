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

Windows only for now. ROADMAP.md, under "Platforms and license", lists what Mac
and Linux support would need.
