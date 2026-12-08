# ExtraStudio

<img src="studio/assets/brand/github/extrastudio-banner.png" alt="ExtraStudio: the desktop studio for Lytro cameras">

Part of the ExtraLytro project, alongside [ExtraCompanion](https://github.com/ZeddicusZull/ExtraLytroCompanion) (phone) and the [ExtraLytro](https://github.com/ZeddicusZull/ExtraLytro) research repo.

A desktop app for **first-generation Lytro** light-field cameras (the "stick" camera,
model F01). Lytro is gone and Lytro Desktop no longer works; this replaces it and
does more.

Support for the second Lytro camera, the **Illum**, is planned for when we can get
hold of one to test with. Until then, everything here is for the F01 only.

## Run it

On a new PC, double-click **`setup.bat`** once, then **`run.bat`** from then on.
(`run.bat` runs setup automatically the first time.)

Setup creates `.venv` (Python 3.12 recommended) and installs everything. It picks
the AI back-end that fits the machine:

| Hardware | AI back-end |
|---|---|
| NVIDIA GPU | CUDA |
| Any other Windows GPU (AMD Radeon, Intel Arc/iGPU, NVIDIA without CUDA) | DirectML |
| Apple silicon | MPS |
| No usable GPU | CPU (multi-threaded) |

At run time the app picks the best device automatically. If a GPU can't run a
particular step, it **falls back to the CPU** on its own, so you always get a
result. To override the choice, use **Settings → AI processing device**. The device
in use is shown at the bottom right of the window.

## What it does

**Camera** (Wi-Fi or USB)
- Connects and unlocks any stock F01 automatically. Nothing is installed on or
  written to the camera; the unlock is a per-connection handshake.
- Shows serial, firmware, battery, free space; browses photos using the camera's
  own tiny thumbnails (fast over Wi-Fi); double-click for the camera's 12-slice
  refocus preview.
- **Sets the camera's clock** from the PC on connect. The F01's clock resets to
  2011 when it loses power, which dates new photos 2011.
- **Keeps the camera awake** while connected (pauses its idle power-off, which
  also drops Wi-Fi), and restores it when you disconnect.
- Import selected / import all new, byte-for-byte verified and resumable.
- **Back up everything**: all photos, every log and crash file, and the camera's
  internal system files. Those include this camera's own calibration (white
  image, microlens calibration, hot pixels, device configs), kept under
  `system\A`, `system\B` and `system\C` in the backup folder.
- **Delete from camera** — only photos that are verified in your library.
- Take a picture remotely (tethered, over Wi-Fi or USB), auto-import it. Optional manual
  shutter (1/250–8 s) and ISO (80–3200), EV compensation and ND filter, using the camera's
  own manual mode for that shot only. Exposure bracketing (3 or 5 shots, 1/3–2 EV
  steps, a few seconds apart), labelled as a set in the library; **Merge to HDR**
  turns a bracket into one refocusable high-dynamic-range light field.
- Live view (experimental, Wi-Fi).
- Console tab: camera shell and Lua (dangerous commands always blocked).

**Library**
- One folder per photo with the untouched camera originals plus your settings.
- Imports camera backups, folders of RAW+TXT, and **old Lytro Desktop libraries
  (`.lfp`)** — raw light fields become fully editable; processed `-stk.lfp`
  files come in as focal stacks.
- Favourites, rename, search, batch export.

**Edit** (non-destructive, saved per photo)
- **Click anything to focus on it**, focus slider, aperture (depth of field),
  viewpoint shift (perspective), all-in-focus.
- AI light-field upscaling (x2/x4), with refocus still working afterwards.
- Match the camera's own JPG colours with one checkbox.
- Adjustments: exposure, temperature/tint, contrast, highlights/shadows,
  saturation/vibrance, sharpen, colour-noise reduction, vignette, grain, B&W,
  rotate/flip, presets.
- Depth map from the light field, optionally sharpened with Depth Anything v2.

**Export** — keeping the light-field data wherever a format allows
| Export | Keeps |
|---|---|
| Picture (JPG / PNG / 16-bit TIFF) | chosen focus |
| Living picture (.html) | click-to-refocus, opens in any browser |
| JPEG with depth map | depth (Google depth-photo XMP) |
| Depth maps (16-bit PNG, float TIFF) | depth |
| Focus sweep / 3D wiggle (GIF, MP4) | focus / parallax as motion |
| Stereo pair + anaglyph | parallax |
| Raw `.lfp` | everything (PlenoptiCam, MATLAB LF Toolbox) |
| Light-field package (.zip) | everything: originals, all sub-aperture views, focal stack, depth, settings |

**Upscaling.** The F01 resolves about 330×330 per view. The recommended method is
**AI light-field super-resolution x2** (DistgSSR, from BasicLFSR). It upscales
*every view of the light field* together, so refocus, viewpoint and depth keep
working at 654×654. Turn it on per photo with **Edit → Focus → Upscale the light
field**, or pick it in **Export → Size**. It takes about a minute per photo on a
Radeon RX 9070 XT (DirectML) and several minutes on the CPU, and the result is
cached. x4 adds resolution but also grain.

Other options:
- "x2 + Swin2SR 2x" — an extra image upscale, for big prints (~1300 px).
- "Light field 2x (no AI)" — fast, and needs no AI install.

The weights (14 MB each) live in `~/.extralytro/models` and download on first use.

## Status

| Area | Verified on real hardware? |
|---|---|
| Wi-Fi connect, unlock, list, download, backup | yes (fw 1.0a208) |
| Decode, colour, refocus, exports | yes, on real captures |
| USB | **not yet** — download framing follows lyli; Windows needs admin |
| Delete on camera (`del`) | yes |
| Battery (`rfibat`), free space | yes |
| Clock sync (`rfisettimestamp`), keep-awake (`rfiidle`) | yes |
| Auto-rotate for portrait shots | **not yet** — level and pointing-down shots verified; sideways direction unconfirmed |
| Live view | **not yet** |

## Layout

- `studio/` — the app (PySide6): `engine.py` rendering, `library.py`, `exports.py`,
  `upscale.py`, `camera_tab.py`, `editor.py`, `library_tab.py`, `app.py`
- `extralytro/` — camera protocol + light-field decoding library (synced from the
  ExtraLytro research repo, which is where new experiments start). Includes
  `superres.py` (DistgSSR, network vendored in `third_party/`, MIT), `lffx.py`
  (all-in-focus, flicker-free wiggle), `device.py` (CUDA/DirectML/MPS/CPU + CPU
  fallback). Studio-only: `usb.py`, `formats.py` (.lfp/.STK/thumbnails), `camops.py`
- `tools/install_deps.py` — hardware-aware installer used by `setup.bat`
- `tests/` — offline tests, no camera needed
- `FINDINGS.md` — hardware and protocol notes

```bash
.venv/Scripts/python tests/test_studio.py
```
