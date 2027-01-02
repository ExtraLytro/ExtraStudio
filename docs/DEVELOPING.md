# Developing ExtraStudio

## Layout

- `studio/`: the app (PySide6): `engine.py` rendering, `live.py` (refocus and viewpoint at 3x; bump
  `VERSION` there when the 3x render changes), `library.py`, `exports.py`,
  `upscale.py` (built-in AI for prints), `ownai.py` (external AI for prints, see below), `camera_tab.py`, `editor.py`, `library_tab.py`, `focusmerge.py`,
  `timelapse.py`, `motion.py` (motion trigger), `events.py` (camera events over Wi-Fi),
  `oncamera.py` (on-camera scripts), `applog.py` (log file), `splash.py` and `launch.py` (splash screen, see below), `app.py`
- `extralytro/`: camera protocol + light-field decoding library (synced from the
  [ExtraLytro](https://github.com/ExtraLytro/ExtraLytro) research repo, which is
  where new experiments start). Includes `lffx.py` (all-in-focus, flicker-free
  wiggle), `device.py` (CUDA/ROCm/XPU/MPS/CPU + CPU fallback), `darkframe.py`,
  `hdr.py`. Studio-only: `usb.py`, `formats.py` (.lfp/.STK/thumbnails), `camops.py`.
  The picture itself: `direct.py` (3x render from the sensor pixels), `refine.py` (two small
  networks in plain numpy, for detail and for dim photos; weights in `refine.npz` and
  `dimlight.npz`), `look.py` (white balance, tone and colour like Lytro Desktop's),
  `linenoise.py` (row and column noise). Depth maps: `depthvote.py` (cleans up the measured depth and
  marks what is unsure). `modelfiles.py` has the checksums of the optional AI models.
  `safety.py` holds the command blocklist and the Console's allowlist; `luatools.py`
  packs and checks the scripts in `lua/`
- `tools/install_deps.py`: hardware-aware installer used by `setup.bat`
- `extralytro/aiparts.py` + `ai_packages.json`: the same choice for the packaged app,
  which downloads the AI packages itself (`studio/ai_dialog.py` is its window)
- `tests/`: offline tests with a fake camera, no hardware needed
- `FINDINGS.md`: hardware and protocol notes
- `ROADMAP.md`: status, verification notes and what's next

## Tests

```bash
.venv/Scripts/python tests/test_studio.py
```

Each `tests/test_*.py` runs on its own the same way. The Lua tests also need
`pip install lupa`. No camera, GPU or AI packages are needed.

CI also runs a linter, set up in `pyproject.toml`. To run it yourself, use
`pip install ruff==0.17.8`, then `ruff check .`.

## Platforms

Windows is the main platform. Linux and macOS run from the packaged build, or from source
with `setup.sh` / `run.sh`; CI runs the tests on Windows and Linux for every push (`tests.yml`), and on macOS
daily and after each push to `main` (`tests-macos.yml`).
`packaging/extrastudio.spec` builds a packaged app with PyInstaller (core app
only, no torch: it adds gigabytes and each GPU type needs its own build); `.github/workflows/build.yml` builds it on all three when run
by hand or on a `v*` tag. A tag also creates a draft pre-release
(see [RELEASING.md](RELEASING.md)). Locally:

    .venv/Scripts/python -m pip install pyinstaller
    .venv/Scripts/python -m PyInstaller packaging/extrastudio.spec --noconfirm

Set `EXTRASTUDIO_SMOKE=1` to make the app quit half a second after it opens
(the build workflow uses it to check that the Windows and Linux bundles start).

The splash screen (`studio/splash.py`) is a second, small process, so that loading can't make it stutter. The app's
side is `studio/launch.py`; it names each loading step, and `app.reveal` fades the window in when the splash leaves.

The build also writes `licenses/` into the bundle (Help → Licences opens it):
`packaging/notices.py` collects the licence text of everything PyInstaller packed, and
stops the build if a Python package has none. Texts that packages leave out are in
`packaging/licenses/`.

## AI parts in the packaged app

The bundle has no torch. `aiparts.py` downloads pinned wheels, checks their SHA-256,
unpacks them to `~/.extralytro/ai` and puts that folder last on `sys.path`. Before they
count as installed, a second process (`ExtraStudio --ai-check`) loads them and runs a
calculation on the GPU. numpy and Pillow always come from the bundle, so the spec packs
all of both, plus the whole standard library.

- **Change a version:** edit the pins in `aiparts.py`, then
  `pip install uv packaging` and `python tools/lock_ai_packages.py` (add target names to
  redo only those). Users with older
  parts keep them and are told a newer set is available.
- **PyTorch versions:** everything uses 2.15.0, the newest that AMD builds for Windows,
  except NVIDIA cards older than the GTX 16 / RTX 20 or with a driver older than 580
  (`win-cuda126`, `linux-cuda126`): 2.14.1 was the last for CUDA 12.6. Don't go below 2.13,
  which fixed the last known vulnerability.
- **AMD:** the packages come from AMD's index, not PyTorch's. `win-rocm` and `linux-rocm`
  hold every chip's files; a target like `win-rocm-gfx1201` picks one chip's. AMD gives no
  checksums, so locking either downloads several GB into uv's cache.
- **MIOpen is off** (`device.py`): AMD's convolution library made the earlier DistgSSR network 17 times slower on an
  RX 9070 XT. Measure again when moving to a newer ROCm.
- **Intel on Linux** only works from source: Intel's libraries need a real Python environment.
- **Build with Python 3.12.** The wheels are made for it.
- **Test a build:** `ExtraStudio --ai-install FOLDER [TARGET]` does the whole install
  without a window and writes `FOLDER/result.json`. Targets are the keys in
  `ai_packages.json`. The build workflow runs it on every system.

## External AI

`studio/ownai.py` hands the finished 3x picture to a program or server, `cloudai.py` to an online service;
`ownai_dialog.py` is the window and `keystore.py` keeps the keys. `tests/test_ownai.py` has a stand-in for each.

- **Add an online service:** write a `Service` class in `cloudai.py` (its host, models, where to get a key, what it
  does with photos, and `run()`), and put it in `SERVICES`. The window picks it up. Add a stand-in to the tests.
- **Consent** is for one host: `OwnAi.online_ok` must equal `OwnAi.place()`, or nothing is sent to the internet. Keep it
  that way, and keep `about` honest: say what the service promises, not that it is true.
- **Keys** go only to addresses we build ourselves, never to one from a reply, and redirects are refused.

## Threads

`studio/__main__.py` gives numpy's OpenBLAS one thread, because the 3x render starts its own. Scripts and tests that
don't start there should set `OPENBLAS_NUM_THREADS=1` before numpy loads when they measure speed.

## Logs

`~/.extralytro/studio.log` has the app and camera log, and `crash.log` beside it has
hard crashes.
